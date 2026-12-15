"""Bounded, deterministic architecture evidence closure for Ask Wajeez.

The saved professional model remains the first and preferred architecture
source.  This module is called only when that model cannot close the requested
path.  It starts at verified primary-runtime anchors, follows source-proven
registration/call edges, and exposes evidence only when the whole requested
chain has been verified.
"""

from __future__ import annotations

import ast
import asyncio
from dataclasses import dataclass
import hashlib
import json
import os
import posixpath
import re
import time
import tomllib

from app.analyzers.evidence import explicit_path_mentions, normalize_repo_path
from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.on_demand_evidence import (
    MAX_ON_DEMAND_FILES,
    MAX_ON_DEMAND_LATENCY_SECONDS,
    MAX_ON_DEMAND_ROUNDS,
    MAX_ON_DEMAND_TOTAL_BYTES,
    OnDemandEvidenceResult,
    _anchor_paths,
    _bounded_tree,
    _primary_surface_roots,
    _read_batch,
    _tree_paths,
    _within,
)
from app.analyzers.retrieval_grounding import requested_paths, requested_symbols


MAX_ARCHITECTURE_DEPTH = 4
ARCHITECTURE_BATCH_SIZE = 4
_MANIFEST_NAMES = {"pyproject.toml", "package.json"}
_EXECUTION_RELATIONSHIPS = {
    "auth_dependency",
    "auth_usage",
    "database_query",
    "database_read",
    "database_write",
    "dependency_injection",
    "delegates_to_native_runtime",
    "event_consumption",
    "event_publication",
    "event_registration",
    "external_api_call",
    "invokes",
    "loader_composition",
    "middleware_registration",
    "module_registration",
    "plugin_registration",
    "route_registration",
    "workflow_registration",
}
_GENERIC_QUERY_TOKENS = {
    "agent", "and", "architecture", "before", "check", "click", "command",
    "component", "does", "end", "execution", "file", "flow", "from", "how",
    "into", "model", "operation", "project", "repository", "request", "root",
    "runtime", "step", "steps", "the", "this", "trace", "view", "what",
}


@dataclass(frozen=True)
class _Candidate:
    source_file: str
    source_symbol: str
    target_file: str
    target_symbol: str
    relationship_type: str
    relationship_semantics: str
    line_start: int
    line_end: int
    evidence_text: str

    @property
    def source_node(self) -> tuple[str, str]:
        return self.source_file, self.source_symbol

    @property
    def target_node(self) -> tuple[str, str]:
        return self.target_file, self.target_symbol


@dataclass(frozen=True)
class _ImportEdge:
    source_file: str
    target_file: str
    imported_symbol: str
    line: int


def _source_line(content: str, line: int) -> str:
    lines = content.splitlines()
    if line <= 0 or line > len(lines):
        return ""
    return lines[line - 1].strip()[:500]


def _module_index(paths: set[str]) -> dict[str, str]:
    output: dict[str, str] = {}
    for path in sorted(paths):
        if not path.endswith((".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx")):
            continue
        module = path.rsplit(".", 1)[0].replace("/", ".")
        output.setdefault(module, path)
        if module.endswith(".__init__"):
            output.setdefault(module[: -len(".__init__")], path)
        if module.endswith(".index"):
            output.setdefault(module[: -len(".index")], path)
    return output


def _resolve_python_module(
    source_path: str,
    module: str | None,
    level: int,
    modules: dict[str, str],
) -> str:
    if not level:
        return modules.get(module or "", "")
    package = source_path.rsplit("/", 1)[0].replace("/", ".")
    parts = package.split(".") if package else []
    if level:
        keep = max(0, len(parts) - level + 1)
        parts = parts[:keep]
    if module:
        parts.extend(module.split("."))
    dotted = ".".join(part for part in parts if part)
    return modules.get(dotted, "")


def _annotation_name(node: ast.AST | None) -> str:
    if node is None:
        return ""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _annotation_name(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    if isinstance(node, ast.Subscript):
        return _annotation_name(node.value)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        left = _annotation_name(node.left)
        right = _annotation_name(node.right)
        return left if left not in {"None", "NoneType"} else right
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return ""


def _python_symbols(tree: ast.AST) -> dict[str, int]:
    output: dict[str, int] = {}

    def walk(body: list[ast.stmt], class_name: str = "") -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                output[node.name] = node.lineno
                walk(node.body, node.name)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = f"{class_name}.{node.name}" if class_name else node.name
                output[name] = node.lineno

    walk(getattr(tree, "body", []))
    return output


def _python_imports(
    path: str,
    tree: ast.AST,
    modules: dict[str, str],
) -> tuple[dict[str, tuple[str, str]], list[_ImportEdge]]:
    bindings: dict[str, tuple[str, str]] = {}
    edges: list[_ImportEdge] = []
    for node in getattr(tree, "body", []):
        if isinstance(node, ast.ImportFrom):
            base_path = _resolve_python_module(path, node.module, node.level, modules)
            base_module = (
                ((node.module or "").split(".")[-1]) if node.module else ""
            )
            for alias in node.names:
                local = alias.asname or alias.name
                child_module = ".".join(
                    part for part in (node.module, alias.name) if part
                )
                child_path = _resolve_python_module(
                    path, child_module, node.level, modules
                )
                target_path = child_path or base_path
                target_symbol = "" if child_path else alias.name
                if target_path:
                    bindings[local] = (target_path, target_symbol)
                    edges.append(_ImportEdge(path, target_path, alias.name, node.lineno))
                elif base_path and base_module:
                    bindings[local] = (base_path, alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                target = modules.get(alias.name, "")
                if target:
                    local = alias.asname or alias.name.split(".")[0]
                    bindings[local] = (target, "")
                    edges.append(_ImportEdge(path, target, alias.name, node.lineno))
    return bindings, edges


class _PythonRelationships(ast.NodeVisitor):
    def __init__(
        self,
        *,
        path: str,
        content: str,
        bindings: dict[str, tuple[str, str]],
        symbols_by_path: dict[str, dict[str, int]],
    ) -> None:
        self.path = path
        self.content = content
        self.bindings = bindings
        self.symbols_by_path = symbols_by_path
        self.class_stack: list[str] = []
        self.function_stack: list[str] = []
        self.type_scopes: list[dict[str, tuple[str, str]]] = [{}]
        self.candidates: list[_Candidate] = []

    @property
    def source_symbol(self) -> str:
        if self.function_stack:
            return self.function_stack[-1]
        return "<module>"

    def _append(
        self,
        node: ast.AST,
        target_file: str,
        target_symbol: str,
        relationship_type: str,
        semantics: str,
        source_symbol: str | None = None,
    ) -> None:
        line = int(getattr(node, "lineno", 0) or 0)
        if not target_file or not target_symbol or line <= 0:
            return
        self.candidates.append(_Candidate(
            source_file=self.path,
            source_symbol=source_symbol or self.source_symbol,
            target_file=target_file,
            target_symbol=target_symbol,
            relationship_type=relationship_type,
            relationship_semantics=semantics,
            line_start=line,
            line_end=line,
            evidence_text=_source_line(self.content, line),
        ))

    def _binding_for_type(self, type_name: str) -> tuple[str, str] | None:
        leaf = type_name.rsplit(".", 1)[-1]
        binding = self.bindings.get(leaf)
        if binding:
            return binding[0], binding[1] or leaf
        if leaf in self.symbols_by_path.get(self.path, {}):
            return self.path, leaf
        return None

    def _resolve_expression(self, node: ast.AST) -> tuple[str, str]:
        if isinstance(node, ast.Name):
            binding = self.bindings.get(node.id)
            if binding:
                return binding[0], binding[1] or node.id
            if node.id in self.symbols_by_path.get(self.path, {}):
                return self.path, node.id
        if isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name):
                root = node.value.id
                if root in self.bindings:
                    target_file, imported = self.bindings[root]
                    prefix = f"{imported}." if imported else ""
                    return target_file, f"{prefix}{node.attr}"
                for scope in reversed(self.type_scopes):
                    if root in scope:
                        target_file, class_name = scope[root]
                        return target_file, f"{class_name}.{node.attr}"
            if isinstance(node.value, ast.Attribute) and isinstance(node.value.value, ast.Name):
                root = node.value.value.id
                for scope in reversed(self.type_scopes):
                    if root in scope:
                        target_file, class_name = scope[root]
                        return target_file, f"{class_name}.{node.attr}"
        return "", ""

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        qualified = f"{self.class_stack[-1]}.{node.name}" if self.class_stack else node.name
        # Click/Typer-style decorators are registrations, not ordinary calls.
        for decorator in node.decorator_list:
            if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute):
                continue
            if decorator.func.attr not in {"command", "callback"}:
                continue
            owner_file, owner_symbol = self._resolve_expression(decorator.func.value)
            if owner_file and owner_symbol:
                self._append(
                    decorator,
                    self.path,
                    qualified,
                    "workflow_registration",
                    "registers command handler",
                    source_symbol=owner_symbol,
                )
        scope: dict[str, tuple[str, str]] = {}
        for argument in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
            binding = self._binding_for_type(_annotation_name(argument.annotation))
            if binding:
                scope[argument.arg] = binding
        self.function_stack.append(qualified)
        self.type_scopes.append(scope)
        for statement in node.body:
            self.visit(statement)
        self.type_scopes.pop()
        self.function_stack.pop()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.class_stack.append(node.name)
        for statement in node.body:
            self.visit(statement)
        self.class_stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_function(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        if isinstance(node.value, ast.Call):
            target_file, target_symbol = self._resolve_expression(node.value.func)
            class_name = target_symbol.rsplit(".", 1)[-1]
            if target_file and class_name[:1].isupper():
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        self.type_scopes[-1][target.id] = (target_file, class_name)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if isinstance(node.target, ast.Name):
            binding = self._binding_for_type(_annotation_name(node.annotation))
            if binding:
                self.type_scopes[-1][node.target.id] = binding
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        name = ""
        if isinstance(node.func, ast.Name):
            name = node.func.id
        elif isinstance(node.func, ast.Attribute):
            name = node.func.attr
        if name in {"path", "re_path", "url"} and len(node.args) >= 2:
            target_file, target_symbol = self._resolve_expression(node.args[1])
            self._append(
                node,
                target_file,
                target_symbol,
                "route_registration",
                "dispatches matching route to handler",
                source_symbol="urlpatterns",
            )
        else:
            target_file, target_symbol = self._resolve_expression(node.func)
            if target_file and target_symbol:
                relationship_type = "invokes"
                semantics = "invokes target"
                if target_symbol.endswith(".save"):
                    relationship_type = "database_write"
                    semantics = "persists target record"
                self._append(
                    node,
                    target_file,
                    target_symbol,
                    relationship_type,
                    semantics,
                )
        self.generic_visit(node)


def _extract_python(
    raw_by_path: dict[str, dict],
    known_paths: set[str],
) -> tuple[list[_Candidate], list[_ImportEdge], dict[str, dict[str, int]]]:
    modules = _module_index(known_paths)
    trees: dict[str, ast.AST] = {}
    symbols_by_path: dict[str, dict[str, int]] = {}
    for path, item in raw_by_path.items():
        if not path.endswith(".py"):
            continue
        try:
            tree = ast.parse(str(item.get("content") or ""))
        except (SyntaxError, ValueError):
            continue
        trees[path] = tree
        symbols_by_path[path] = _python_symbols(tree)

    bindings_by_path: dict[str, dict[str, tuple[str, str]]] = {}
    imports: list[_ImportEdge] = []
    for path, tree in trees.items():
        bindings, edges = _python_imports(path, tree, modules)
        bindings_by_path[path] = bindings
        imports.extend(edges)

    candidates: list[_Candidate] = []
    for path, tree in trees.items():
        visitor = _PythonRelationships(
            path=path,
            content=str(raw_by_path[path].get("content") or ""),
            bindings=bindings_by_path.get(path, {}),
            symbols_by_path=symbols_by_path,
        )
        visitor.visit(tree)
        candidates.extend(visitor.candidates)
    return candidates, imports, symbols_by_path


def _extract_manifest_candidates(
    raw_by_path: dict[str, dict],
    known_paths: set[str],
) -> list[_Candidate]:
    modules = _module_index(known_paths)
    output: list[_Candidate] = []
    for path, item in raw_by_path.items():
        content = str(item.get("content") or "")
        basename = path.rsplit("/", 1)[-1].casefold()
        entries: list[tuple[str, str, int]] = []
        if basename == "pyproject.toml":
            try:
                scripts = tomllib.loads(content).get("project", {}).get("scripts", {})
            except (tomllib.TOMLDecodeError, TypeError, ValueError):
                scripts = {}
            for key, value in scripts.items() if isinstance(scripts, dict) else []:
                line = next((
                    index for index, text in enumerate(content.splitlines(), 1)
                    if re.match(rf"\s*{re.escape(str(key))}\s*=", text)
                ), 0)
                entries.append((str(key), str(value), line))
        elif basename == "package.json":
            try:
                bins = json.loads(content).get("bin", {})
            except (json.JSONDecodeError, TypeError, ValueError):
                bins = {}
            if isinstance(bins, str):
                bins = {"bin": bins}
            for key, value in bins.items() if isinstance(bins, dict) else []:
                line = next((
                    index for index, text in enumerate(content.splitlines(), 1)
                    if f'"{key}"' in text and str(value) in text
                ), 0)
                entries.append((str(key), str(value), line))

        for key, value, line in entries:
            module, separator, symbol = value.partition(":")
            target_file = modules.get(module.replace("/", ".").removesuffix(".py"), "")
            if not target_file and basename == "package.json":
                relative = normalize_repo_path(posixpath.join(
                    path.rsplit("/", 1)[0] if "/" in path else "", module
                ))
                target_file = relative if relative in known_paths else ""
                symbol = symbol or "<module>"
            if target_file and symbol and line:
                output.append(_Candidate(
                    source_file=path,
                    source_symbol=f"project.scripts.{key}" if basename == "pyproject.toml" else f"bin.{key}",
                    target_file=target_file,
                    target_symbol=symbol,
                    relationship_type="module_registration",
                    relationship_semantics="registers installed command entry",
                    line_start=line,
                    line_end=line,
                    evidence_text=_source_line(content, line),
                ))
    return output


def _extract_ir_candidates(
    raw_by_path: dict[str, dict], known_paths: set[str]
) -> tuple[list[_Candidate], list[_ImportEdge]]:
    raw = list(raw_by_path.values())
    ir = build_evidence_ir(raw, known_paths=known_paths)
    candidates: list[_Candidate] = []
    imports: list[_ImportEdge] = []
    content_by_path = {
        path: str(item.get("content") or "") for path, item in raw_by_path.items()
    }
    for relation in ir.relationships:
        target_file = normalize_repo_path(relation.target_file)
        if not target_file:
            continue
        if relation.relationship_type in {"imports", "re_exports"}:
            imports.append(_ImportEdge(
                relation.source_file,
                target_file,
                relation.target_symbol or "",
                relation.source_line,
            ))
            continue
        if (
            relation.relationship_type not in _EXECUTION_RELATIONSHIPS
            or relation.semantic_state != "semantically_verified"
            or not relation.direct
            or not relation.source_symbol
            or not relation.target_symbol
        ):
            continue
        candidates.append(_Candidate(
            source_file=relation.source_file,
            source_symbol=relation.source_symbol,
            target_file=target_file,
            target_symbol=relation.target_symbol,
            relationship_type=relation.relationship_type,
            relationship_semantics=relation.semantic_contract or relation.relationship_type,
            line_start=relation.source_line,
            line_end=relation.source_line,
            evidence_text=_source_line(
                content_by_path.get(relation.source_file, ""), relation.source_line
            ) or relation.evidence_text,
        ))
    return candidates, imports


def _dedupe_candidates(values: list[_Candidate]) -> list[_Candidate]:
    output: list[_Candidate] = []
    seen: set[tuple[object, ...]] = set()
    for item in values:
        key = (
            item.source_file, item.source_symbol, item.target_file,
            item.target_symbol, item.relationship_type, item.line_start,
        )
        if key not in seen:
            output.append(item)
            seen.add(key)
    return output


def _target_exists(
    candidate: _Candidate,
    symbols_by_path: dict[str, dict[str, int]],
) -> bool:
    if not candidate.target_file.endswith(".py"):
        # JS/TS relationships have already passed the Evidence IR's endpoint
        # and semantic validation. Python adds a second symbol-level check
        # because Phase 10I also derives typed receiver calls locally.
        return True
    symbols = symbols_by_path.get(candidate.target_file, {})
    if candidate.target_symbol in symbols:
        return True
    leaf = candidate.target_symbol.rsplit(".", 1)[-1]
    if leaf in symbols:
        return True
    if candidate.relationship_type == "database_write" and candidate.target_symbol.endswith(".save"):
        owner = candidate.target_symbol.rsplit(".", 1)[0]
        return owner in symbols
    if candidate.target_symbol == "<module>":
        return candidate.target_file in symbols_by_path
    return False


def _query_tokens(value: str) -> set[str]:
    expanded = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value)
    return {
        token.casefold()
        for token in re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}", expanded.replace("_", " "))
        if token.casefold() not in _GENERIC_QUERY_TOKENS
    }


def _requested_identifiers(question: str) -> tuple[str, ...]:
    return tuple(
        value for value in requested_symbols(question)
        if "/" not in value and not value.casefold().endswith(
            (".py", ".js", ".ts", ".tsx", ".toml", ".json")
        )
    )


def _identifier_matches(identifier: str, value: str) -> bool:
    left = identifier.casefold()
    right = value.casefold()
    return left == right or right.endswith(f".{left}") or left in right.split(".")


def _reachable_chain(
    candidates: list[_Candidate],
    anchors: set[str],
) -> tuple[list[_Candidate], dict[tuple[str, str], int]]:
    reached_paths = set(anchors)
    reached_nodes: dict[tuple[str, str], int] = {}
    selected: list[_Candidate] = []
    for depth in range(1, MAX_ARCHITECTURE_DEPTH + 1):
        added = False
        for item in candidates:
            if item in selected:
                continue
            source_reached = (
                item.source_file in anchors
                if depth == 1
                else item.source_node in reached_nodes
                or item.source_file in reached_paths
                and item.source_symbol in {"<module>", "urlpatterns"}
            )
            if not source_reached:
                continue
            selected.append(item)
            reached_paths.add(item.target_file)
            previous = reached_nodes.get(item.target_node)
            reached_nodes[item.target_node] = min(previous or depth, depth)
            added = True
        if not added:
            break
    # A verified manifest registration may point into an already anchor-reached
    # command node. It is an explicitly proven entry boundary, not a guessed
    # cross-surface edge.
    for item in candidates:
        if (
            item.relationship_type == "module_registration"
            and item.target_node in reached_nodes
            and item not in selected
        ):
            selected.insert(0, item)
    return selected, reached_nodes


def _complete_chain(
    question: str,
    selected: list[_Candidate],
    explicit_paths: set[str],
    identifiers: tuple[str, ...],
) -> tuple[bool, str]:
    if not selected:
        return False, "verified_architecture_path_missing"
    endpoint_paths = {
        value for item in selected for value in (item.source_file, item.target_file)
    }
    if explicit_paths and not explicit_paths.issubset(endpoint_paths):
        return False, "requested_architecture_file_missing"
    endpoint_symbols = [
        value for item in selected for value in (item.source_symbol, item.target_symbol)
    ]
    if identifiers and not all(
        any(_identifier_matches(identifier, value) for value in endpoint_symbols)
        for identifier in identifiers
    ):
        return False, "requested_architecture_symbol_missing"
    lowered = question.casefold()
    if any(marker in lowered for marker in ("trace ", "end-to-end", "end to end", "تتبّع", "تتبع")) and len(selected) < 2:
        return False, "verified_architecture_path_incomplete"
    if any(marker in lowered for marker in ("record", "persist", "store", "يحفظ", "يسجل")) and not any(
        item.relationship_type == "database_write" for item in selected
    ):
        return False, "verified_persistence_step_missing"
    if any(marker in lowered for marker in ("installed", "command", "أمر", "مثبّت", "مثبت")) and not any(
        item.relationship_type in {"module_registration", "workflow_registration"}
        for item in selected
    ):
        return False, "verified_command_registration_missing"
    query_terms = _query_tokens(question)
    evidence_terms = _query_tokens(" ".join(
        f"{item.source_file} {item.source_symbol} {item.target_file} "
        f"{item.target_symbol} {item.relationship_semantics}"
        for item in selected
    ))
    if query_terms and not query_terms.intersection(evidence_terms):
        return False, "verified_architecture_semantics_missing"
    return True, "verified_architecture_chain_complete"


def _minimal_chain(
    question: str,
    reachable: list[_Candidate],
    anchors: set[str],
    explicit_paths: set[str],
    identifiers: tuple[str, ...],
) -> list[_Candidate]:
    """Retain only the smallest question-relevant, anchor-proven path."""
    if not reachable:
        return []
    query_terms = _query_tokens(question)
    lowered = question.casefold()

    def score(item: _Candidate) -> tuple[int, int, int]:
        values = f"{item.source_symbol} {item.target_symbol} {item.evidence_text}"
        value_terms = _query_tokens(values)
        points = 60 * len(query_terms.intersection(value_terms))
        points += 700 * sum(
            _identifier_matches(identifier, item.target_symbol)
            for identifier in identifiers
        )
        points += 550 * sum(
            "." in identifier and _identifier_matches(identifier, item.source_symbol)
            for identifier in identifiers
        )
        if item.target_file in explicit_paths:
            points += 500
        if item.source_file in explicit_paths and item.relationship_type == "module_registration":
            points += 800
        if "uuid" in lowered and "uuid" in item.evidence_text.casefold():
            points += 500
        if item.relationship_type == "database_write":
            points += 250
            if "ping" in item.target_symbol.casefold() and "ping" in lowered:
                points += 500
        source_leaf = item.source_symbol.rsplit(".", 1)[-1].casefold()
        if source_leaf and re.search(rf"\b{re.escape(source_leaf)}\b", lowered):
            points += 500
        if (
            any(marker in lowered for marker in ("browser session", "جلسة المتصفح"))
            and any(marker in item.target_symbol.casefold() for marker in ("browsersession", "browser_session", "start", "init"))
        ):
            points += 700
        return points, -item.line_start, -len(item.target_symbol)

    goals: list[_Candidate] = []

    def add_best(values: list[_Candidate]) -> None:
        if values:
            item = max(values, key=score)
            if item not in goals:
                goals.append(item)

    for identifier in identifiers:
        target_matches = [
            item for item in reachable
            if _identifier_matches(identifier, item.target_symbol)
        ]
        source_matches = [
            item for item in reachable
            if _identifier_matches(identifier, item.source_symbol)
        ]
        if "." in identifier and source_matches:
            add_best(source_matches)
        else:
            add_best(target_matches or source_matches)
    if any(marker in lowered for marker in ("record", "persist", "store", "يحفظ", "يسجل")):
        add_best([
            item for item in reachable if item.relationship_type == "database_write"
        ])
    if any(marker in lowered for marker in ("browser session", "جلسة المتصفح")):
        add_best([
            item for item in reachable
            if any(marker in item.target_symbol.casefold() for marker in (
                "browsersession", "browser_session", "start", "init",
            ))
        ])

    chosen = list(goals)
    pending = list(goals)
    while pending:
        item = pending.pop()
        if item.source_file in anchors:
            continue
        parents = [
            candidate for candidate in reachable
            if candidate.target_node == item.source_node
            and candidate is not item
        ]
        if not parents:
            continue
        parent = max(parents, key=score)
        if parent not in chosen:
            chosen.append(parent)
            pending.append(parent)

    covered_paths = {
        value for item in chosen for value in (item.source_file, item.target_file)
    }
    for path in explicit_paths - covered_paths - anchors:
        before = len(goals)
        add_best([
            item for item in reachable
            if item.target_file == path
            or item.source_file == path and item.relationship_type == "module_registration"
        ])
        for item in goals[before:]:
            if item not in chosen:
                chosen.append(item)

    # A manifest edge is admissible only because its target was independently
    # reached from an anchor. Preserve that anchor proof in the exposed chain.
    for item in list(chosen):
        if item.relationship_type != "module_registration":
            continue
        proofs = [
            candidate for candidate in reachable
            if candidate.target_node == item.target_node
            and candidate.source_file in anchors
        ]
        if proofs:
            proof = max(proofs, key=score)
            if proof not in chosen:
                chosen.append(proof)

    order = {item: index for index, item in enumerate(reachable)}
    return sorted(set(chosen), key=lambda item: order.get(item, 10_000))[:5]


def _frontier_paths(
    *,
    question: str,
    imports: list[_ImportEdge],
    provisional: list[_Candidate],
    anchors: set[str],
    raw_paths: set[str],
    scoped_paths: set[str],
    explicit_paths: set[str],
) -> list[tuple[str, int, str]]:
    selected, reached_nodes = _reachable_chain(
        [item for item in provisional if item.target_file in raw_paths], anchors
    )
    reached_paths = set(anchors)
    reached_paths.update(item.target_file for item in selected)
    node_depth = {node: depth for node, depth in reached_nodes.items()}
    query_terms = _query_tokens(question)
    identifiers = _requested_identifiers(question)
    candidates: list[tuple[int, str, int, str]] = []

    def add(path: str, depth: int, kind: str, label: str) -> None:
        if path in raw_paths or path not in scoped_paths or depth > MAX_ARCHITECTURE_DEPTH:
            return
        terms = _query_tokens(f"{path} {label}")
        score = 0
        if path in explicit_paths:
            score += 1000
        if any(_identifier_matches(value, label) for value in identifiers):
            score += 700
        score += 70 * len(query_terms.intersection(terms))
        if kind == "verified_relationship_target":
            score += 400
        if path.rsplit("/", 1)[-1].casefold() in _MANIFEST_NAMES:
            score += 120
        if any(segment in path.casefold().split("/") for segment in ("test", "tests", "docs", "examples")):
            score -= 800
        candidates.append((-score, path, depth, kind))

    for item in provisional:
        if item.source_file not in reached_paths and item.source_node not in reached_nodes:
            continue
        depth = node_depth.get(item.source_node, 0) + 1
        add(
            item.target_file,
            depth,
            "verified_relationship_target",
            f"{item.target_symbol} {item.relationship_semantics}",
        )
    for edge in imports:
        if edge.source_file not in reached_paths:
            continue
        depth = min(
            MAX_ARCHITECTURE_DEPTH,
            1 + min(
                [value for (path, _), value in node_depth.items() if path == edge.source_file]
                or [0]
            ),
        )
        add(edge.target_file, depth, "resolved_import_frontier", edge.imported_symbol)
    for path in explicit_paths:
        if path.rsplit("/", 1)[-1].casefold() in _MANIFEST_NAMES:
            add(path, 1, "verified_registration_candidate", path)
    ordered: list[tuple[str, int, str]] = []
    seen: set[str] = set()
    for _score, path, depth, kind in sorted(candidates):
        if path not in seen:
            ordered.append((path, depth, kind))
            seen.add(path)
    return ordered


def _chain_chunks(
    selected: list[_Candidate],
    *,
    anchors: set[str],
    complete: bool,
) -> list[dict]:
    canonical = [
        (
            item.source_file, item.source_symbol, item.target_file,
            item.target_symbol, item.relationship_type, item.line_start,
        )
        for item in selected
    ]
    chain_id = "AC" + hashlib.sha256(
        json.dumps(canonical, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:12]
    output: list[dict] = []
    for index, item in enumerate(selected, 1):
        evidence_id = "ACS" + hashlib.sha256(
            json.dumps(canonical[index - 1], ensure_ascii=True).encode("utf-8")
        ).hexdigest()[:12]
        output.append({
            "file_path": item.source_file,
            "chunk_index": 3_000_000 + index,
            "text": (
                f"Verified architecture step {index}: `{item.source_symbol}` in "
                f"`{item.source_file}` {item.relationship_semantics} "
                f"`{item.target_symbol}` in `{item.target_file}`.\n"
                f"{item.line_start}: {item.evidence_text}"
            ),
            "score": 1.0 - index / 1000,
            "source_type": "architecture_closure_step",
            "line_start": item.line_start,
            "line_end": item.line_end,
            "symbol": item.source_symbol,
            "structured_evidence": True,
            "evidence_direct": True,
            "evidence_confidence": "high",
            "semantic_state": "semantically_verified",
            "relationship_type": item.relationship_type,
            "relationship_semantics": item.relationship_semantics,
            "relationship_target_path": item.target_file,
            "relationship_target": item.target_symbol,
            "on_demand_verified": True,
            "architecture_closure_verified": True,
            "architecture_chain_complete": complete,
            "architecture_chain_id": chain_id,
            "architecture_step": index,
            "architecture_anchor_paths": sorted(anchors),
            "structural_match": True,
            "structural_priority": True,
            "evidence_id": evidence_id,
        })
    return output


async def acquire_architecture_evidence(
    *,
    owner: str,
    repo: str,
    ref: str,
    question: str,
    context: dict,
    verified_boundary_paths: set[str] | None = None,
) -> OnDemandEvidenceResult:
    """Build one complete, anchor-connected architecture chain or fail closed."""
    result = OnDemandEvidenceResult(
        status="not_needed", trigger_reason="saved_architecture_evidence_insufficient"
    )
    if not owner or not repo or not ref:
        result.status = "unavailable"
        result.rejected.append("Repository identity or pinned revision is unavailable.")
        return result
    anchors = set(_anchor_paths(context))
    if not anchors:
        result.status = "no_verified_evidence"
        result.rejected.append("verified_primary_surface_anchor_missing")
        return result

    started = time.perf_counter()
    gap = "verified_architecture_path_missing"
    try:
        async with asyncio.timeout(MAX_ON_DEMAND_LATENCY_SECONDS):
            tree = await _bounded_tree(owner, repo, ref)
            all_paths, sizes = _tree_paths(tree)
            roots = _primary_surface_roots(context)
            selection = context.get("surface_selection") or {}
            selected_surface = str(selection.get("selected_surface_id") or "")
            if str(selection.get("analysis_mode") or "") == "surface_selection_required" and not selected_surface:
                result.status = "scope_required"
                result.rejected.append("Architecture closure requires a selected product surface.")
                return result
            scoped_paths = {
                path for path in all_paths if any(_within(path, root) for root in roots)
            }
            scoped_paths.update(set(verified_boundary_paths or set()).intersection(all_paths))
            anchors.intersection_update(scoped_paths)
            result.known_paths = set(scoped_paths)
            if not anchors:
                result.status = "no_verified_evidence"
                result.rejected.append("verified_primary_surface_anchor_out_of_scope")
                return result

            explicit = set(requested_paths(question, all_paths))
            explicit.update(
                path for value in explicit_path_mentions(question)
                if (path := normalize_repo_path(value)) in all_paths
            )
            if any(path not in scoped_paths for path in explicit):
                result.status = "scope_required"
                result.rejected.append("requested_architecture_path_outside_selected_surface")
                return result
            identifiers = _requested_identifiers(question)
            if not explicit and not identifiers:
                result.status = "no_verified_evidence"
                result.rejected.append("deterministic_architecture_endpoint_missing")
                return result

            raw_by_path: dict[str, dict] = {}
            depths: dict[str, int] = {path: 0 for path in anchors}
            explicit_anchors = anchors.intersection(explicit)
            lowered_question = question.casefold()
            command_anchors = {
                path for path in anchors
                if path.rsplit("/", 1)[-1].casefold() in {
                    "__main__.py", "cli.py", "main.py", "main.ts", "main.js",
                }
                and any(marker in lowered_question for marker in (
                    "command", "click", "installed", "أمر", "مثبّت", "مثبت",
                ))
            }
            initial_anchors = explicit_anchors or command_anchors or anchors
            frontier = [
                (path, 0, "verified_primary_surface_anchor")
                for path in sorted(
                    initial_anchors,
                    key=lambda value: (
                        0 if value in explicit else 1,
                        -len(_query_tokens(question).intersection(_query_tokens(value))),
                        value,
                    ),
                )
            ]

            for round_index in range(1, MAX_ON_DEMAND_ROUNDS + 1):
                remaining_files = MAX_ON_DEMAND_FILES - len(raw_by_path)
                remaining_bytes = MAX_ON_DEMAND_TOTAL_BYTES - result.bytes_read
                chosen: list[tuple[str, int, str]] = []
                reserved = 0
                for path, depth, kind in frontier:
                    if path in raw_by_path or path not in scoped_paths:
                        continue
                    size = int(sizes.get(path, 0) or 0)
                    budget = size or min(64_000, remaining_bytes)
                    if (
                        depth > MAX_ARCHITECTURE_DEPTH
                        or budget <= 0
                        or budget > remaining_bytes - reserved
                    ):
                        continue
                    chosen.append((path, depth, kind))
                    reserved += budget
                    if len(chosen) >= min(ARCHITECTURE_BATCH_SIZE, remaining_files):
                        break
                if not chosen:
                    break

                refreshed = await _read_batch(
                    owner,
                    repo,
                    ref,
                    [path for path, _, _ in chosen],
                    sizes=sizes,
                    symbol_aware=True,
                )
                refreshed_by_path = {
                    normalize_repo_path(item.get("path")): item for item in refreshed
                }
                admitted: list[str] = []
                bytes_this_round = 0
                for path, depth, _kind in chosen:
                    item = refreshed_by_path.get(path)
                    if not item:
                        continue
                    size = len(str(item.get("content") or "").encode("utf-8"))
                    if not size or result.bytes_read + size > MAX_ON_DEMAND_TOTAL_BYTES:
                        continue
                    raw_by_path[path] = {**item, "path": path, "size": size}
                    depths[path] = depth
                    admitted.append(path)
                    result.bytes_read += size
                    bytes_this_round += size

                python_candidates, imports, symbols_by_path = _extract_python(
                    raw_by_path, scoped_paths
                )
                ir_candidates, ir_imports = _extract_ir_candidates(
                    raw_by_path, scoped_paths
                )
                provisional = _dedupe_candidates([
                    *_extract_manifest_candidates(raw_by_path, scoped_paths),
                    *python_candidates,
                    *ir_candidates,
                ])
                verified = [
                    item for item in provisional
                    if item.source_file in raw_by_path
                    and item.target_file in raw_by_path
                    and _target_exists(item, symbols_by_path)
                ]
                reachable, reached_nodes = _reachable_chain(verified, anchors)
                selected = _minimal_chain(
                    question, reachable, anchors, explicit, identifiers
                )
                complete, gap = _complete_chain(
                    question, selected, explicit, identifiers
                )
                result.rounds.append({
                    "round": round_index,
                    "frontier_type": sorted({kind for _, _, kind in chosen}),
                    "frontier": [path for path, _, _ in chosen],
                    "files_read": admitted,
                    "bytes_read": bytes_this_round,
                    "evidence_added": len(selected),
                    "gap_before": (
                        "saved_architecture_evidence_insufficient"
                        if round_index == 1 else result.rounds[-1]["gap_after"]
                    ),
                    "gap_after": gap,
                    "sufficient": complete,
                })
                if admitted:
                    result.depth_reached = min(
                        MAX_ARCHITECTURE_DEPTH,
                        max(result.depth_reached, max(depths[path] for path in admitted)),
                    )
                if complete:
                    result.chunks = _chain_chunks(
                        selected, anchors=anchors, complete=True
                    )
                    result.status = "completed"
                    break
                if not admitted:
                    break
                frontier = _frontier_paths(
                    question=question,
                    imports=[*imports, *ir_imports],
                    provisional=provisional,
                    anchors=anchors,
                    raw_paths=set(raw_by_path),
                    scoped_paths=scoped_paths,
                    explicit_paths=explicit,
                )
                # Keep only a smallest query-relevant frontier. A zero/negative
                # semantic match is never expanded merely because it is nearby.
                missing_explicit = explicit.difference(raw_by_path)
                required_explicit = [
                    item for item in frontier if item[0] in missing_explicit
                ]
                if required_explicit:
                    manifest_required = any(
                        item[0].rsplit("/", 1)[-1].casefold() in _MANIFEST_NAMES
                        for item in required_explicit
                    )
                    extras = [item for item in frontier if item not in required_explicit]
                    frontier = [
                        *required_explicit,
                        *(extras[:1] if manifest_required else []),
                    ]
                else:
                    frontier = frontier[:1]

            result.files_read = list(raw_by_path)
            if result.status != "completed":
                python_candidates, _, symbols_by_path = _extract_python(
                    raw_by_path, scoped_paths
                )
                ir_candidates, _ = _extract_ir_candidates(raw_by_path, scoped_paths)
                provisional = _dedupe_candidates([
                    *_extract_manifest_candidates(raw_by_path, scoped_paths),
                    *python_candidates,
                    *ir_candidates,
                ])
                verified = [
                    item for item in provisional
                    if item.source_file in raw_by_path
                    and item.target_file in raw_by_path
                    and _target_exists(item, symbols_by_path)
                ]
                reachable, _ = _reachable_chain(verified, anchors)
                selected = _minimal_chain(
                    question, reachable, anchors, explicit, identifiers
                )
                if selected:
                    result.chunks = _chain_chunks(
                        selected, anchors=anchors, complete=False
                    )
                    result.status = "partial"
                else:
                    result.status = (
                        "bounds_exhausted"
                        if len(result.rounds) >= MAX_ON_DEMAND_ROUNDS
                        or len(result.files_read) >= MAX_ON_DEMAND_FILES
                        or result.bytes_read >= MAX_ON_DEMAND_TOTAL_BYTES
                        else "no_verified_evidence"
                    )
                result.rejected.append(gap)
    except TimeoutError:
        result.status = "timed_out"
        result.rejected.append("The bounded architecture-closure latency limit was reached.")
    except Exception as exc:
        result.status = "unavailable"
        result.rejected.append(type(exc).__name__)
    result.elapsed_ms = round((time.perf_counter() - started) * 1000)
    return result
