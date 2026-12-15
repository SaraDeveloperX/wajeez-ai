"""Deterministic call-site context for evidence-backed execution paths.

This module annotates existing relationships; it never creates or validates a
relationship.  Python classifications use AST containment.  JavaScript and
TypeScript classifications use balanced lexical regions over comment/string-
masked source.  Names alone never establish an exceptional or auxiliary path.
"""

from __future__ import annotations

import ast
from collections import Counter
from dataclasses import dataclass, replace
import re

from app.analyzers.evidence import normalize_repo_path
from app.analyzers.evidence_ir_models import (
    ControlFlowContext,
    EvidenceRelationship,
)


_PRIORITY: dict[ControlFlowContext, int] = {
    "normal_execution": 0,
    "setup_bootstrap": 10,
    "background_event": 20,
    "fallback": 30,
    "optional_compatibility": 40,
    "error_exception": 50,
    "cleanup": 60,
}

_SETUP_RELATIONSHIPS = {
    "event_registration",
    "loader_composition",
    "middleware_registration",
    "module_registration",
    "plugin_registration",
    "workflow_registration",
}
_BACKGROUND_RELATIONSHIPS = {"event_consumption", "event_publication"}


@dataclass(frozen=True)
class _Region:
    start_line: int
    end_line: int
    context: ControlFlowContext
    reason: str

    def contains(self, line: int) -> bool:
        return self.start_line <= line <= self.end_line


def _node_region(
    node: ast.AST,
    context: ControlFlowContext,
    reason: str,
) -> _Region | None:
    start = int(getattr(node, "lineno", 0) or 0)
    end = int(getattr(node, "end_lineno", start) or start)
    return _Region(start, max(start, end), context, reason) if start else None


def _exception_names(node: ast.AST | None) -> set[str]:
    if node is None:
        return set()
    return {
        item.id if isinstance(item, ast.Name) else item.attr
        for item in ast.walk(node)
        if isinstance(item, (ast.Name, ast.Attribute))
    }


def _decorator_identity(node: ast.AST) -> tuple[str, tuple[str, ...]]:
    call = node if isinstance(node, ast.Call) else None
    target = call.func if call else node
    parts: list[str] = []
    while isinstance(target, ast.Attribute):
        parts.append(target.attr)
        target = target.value
    if isinstance(target, ast.Name):
        parts.append(target.id)
    values = tuple(
        value.value.lower()
        for value in (call.args if call else [])
        if isinstance(value, ast.Constant) and isinstance(value.value, str)
    )
    return ".".join(reversed(parts)).lower(), values


def _python_regions(content: str) -> list[_Region]:
    try:
        tree = ast.parse(content)
    except (SyntaxError, ValueError):
        return []

    regions: list[_Region] = []
    optional_bindings: set[str] = set()
    exception_classes = {"BaseException", "Exception"}
    class_nodes = [item for item in ast.walk(tree) if isinstance(item, ast.ClassDef)]
    changed = True
    while changed:
        changed = False
        for class_node in class_nodes:
            base_names = {
                (
                    base.id
                    if isinstance(base, ast.Name)
                    else base.attr
                    if isinstance(base, ast.Attribute)
                    else ""
                )
                for base in class_node.bases
            }
            if class_node.name not in exception_classes and base_names & exception_classes:
                exception_classes.add(class_node.name)
                changed = True
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name in exception_classes:
            for statement in node.body:
                region = _node_region(
                    statement,
                    "error_exception",
                    "The call is owned by a class proven to inherit from BaseException.",
                )
                if region:
                    regions.append(region)
        if isinstance(node, ast.Try):
            optional_handlers = [
                handler
                for handler in node.handlers
                if _exception_names(handler.type)
                & {"ImportError", "ModuleNotFoundError"}
            ]
            if optional_handlers:
                for statement in node.body:
                    region = _node_region(
                        statement,
                        "optional_compatibility",
                        "The call is inside a try region guarded by ImportError handling.",
                    )
                    if region:
                        regions.append(region)
                    for imported in ast.walk(statement):
                        if isinstance(imported, (ast.Import, ast.ImportFrom)):
                            optional_bindings.update(
                                alias.asname or alias.name.split(".", 1)[0]
                                for alias in imported.names
                            )
            for handler in node.handlers:
                is_optional = bool(
                    _exception_names(handler.type)
                    & {"ImportError", "ModuleNotFoundError"}
                )
                for statement in handler.body:
                    region = _node_region(
                        statement,
                        "optional_compatibility" if is_optional else "error_exception",
                        (
                            "The call is inside an optional-import compatibility handler."
                            if is_optional
                            else "The call is inside an exception handler."
                        ),
                    )
                    if region:
                        regions.append(region)
            for statement in node.finalbody:
                region = _node_region(
                    statement,
                    "cleanup",
                    "The call is inside a finally cleanup region.",
                )
                if region:
                    regions.append(region)

        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            context: ControlFlowContext | None = None
            reason = ""
            for decorator in node.decorator_list:
                identity, values = _decorator_identity(decorator)
                leaf = identity.rsplit(".", 1)[-1]
                if leaf == "on_event" and "shutdown" in values:
                    context = "cleanup"
                    reason = "The function is registered as a shutdown lifecycle handler."
                    break
                if leaf in {"after_serving", "teardown_appcontext", "teardown_request"}:
                    context = "cleanup"
                    reason = "The function is registered as a teardown lifecycle handler."
                    break
                if leaf == "on_event" and "startup" in values:
                    context = "setup_bootstrap"
                    reason = "The function is registered as a startup lifecycle handler."
                    break
                if leaf in {"before_first_request", "before_serving"}:
                    context = "setup_bootstrap"
                    reason = "The function is registered as a startup lifecycle handler."
                    break
                if leaf in {"job", "receiver", "shared_task", "subscriber", "task"}:
                    context = "background_event"
                    reason = "The function is registered by a task or event-handler decorator."
                    break
            if context:
                for statement in node.body:
                    region = _node_region(statement, context, reason)
                    if region:
                        regions.append(region)

        if isinstance(node, ast.If):
            is_main_guard = bool(
                any(
                    isinstance(item, ast.Name) and item.id == "__name__"
                    for item in ast.walk(node.test)
                )
                and any(
                    isinstance(item, ast.Constant) and item.value == "__main__"
                    for item in ast.walk(node.test)
                )
            )
            if is_main_guard:
                for statement in node.body:
                    region = _node_region(
                        statement,
                        "normal_execution",
                        "The call is inside a structurally verified Python module entry guard.",
                    )
                    if region:
                        regions.append(region)
            test_names = {
                item.id if isinstance(item, ast.Name) else item.attr
                for item in ast.walk(node.test)
                if isinstance(item, (ast.Name, ast.Attribute))
            }
            structural_compatibility = bool(
                optional_bindings & test_names
                or {"platform", "version_info"} & test_names
                or (
                    "name" in test_names
                    and any(
                        isinstance(item, ast.Name) and item.id in {"os", "sys"}
                        for item in ast.walk(node.test)
                    )
                )
            )
            if structural_compatibility:
                for statement in (*node.body, *node.orelse):
                    region = _node_region(
                        statement,
                        "optional_compatibility",
                        "The call is inside an optional-import or platform compatibility branch.",
                    )
                    if region:
                        regions.append(region)
    return regions


def _mask_javascript(content: str) -> str:
    output = list(content)
    state = "code"
    quote = ""
    index = 0
    while index < len(content):
        current = content[index]
        following = content[index + 1] if index + 1 < len(content) else ""
        if state == "code":
            if current == "/" and following == "/":
                output[index] = output[index + 1] = " "
                state = "line_comment"
                index += 2
                continue
            if current == "/" and following == "*":
                output[index] = output[index + 1] = " "
                state = "block_comment"
                index += 2
                continue
            if current in {"'", '"', "`"}:
                quote = current
                output[index] = " "
                state = "string"
        elif state == "line_comment":
            if current == "\n":
                state = "code"
            else:
                output[index] = " "
        elif state == "block_comment":
            if current == "*" and following == "/":
                output[index] = output[index + 1] = " "
                state = "code"
                index += 2
                continue
            if current != "\n":
                output[index] = " "
        else:
            if current == "\\":
                output[index] = " "
                if index + 1 < len(content) and content[index + 1] != "\n":
                    output[index + 1] = " "
                    index += 2
                    continue
            elif current == quote:
                output[index] = " "
                state = "code"
            elif current != "\n":
                output[index] = " "
        index += 1
    return "".join(output)


def _matching(masked: str, opening: int, left: str, right: str) -> int | None:
    depth = 0
    for index in range(opening, len(masked)):
        if masked[index] == left:
            depth += 1
        elif masked[index] == right:
            depth -= 1
            if depth == 0:
                return index
    return None


def _line_at(content: str, offset: int) -> int:
    return content.count("\n", 0, max(0, offset)) + 1


def _js_block_regions(content: str) -> list[_Region]:
    masked = _mask_javascript(content)
    regions: list[_Region] = []
    for match in re.finditer(r"\b(catch|finally)\b(?:\s*\([^)]*\))?\s*\{", masked):
        opening = masked.find("{", match.start())
        closing = _matching(masked, opening, "{", "}")
        if closing is None:
            continue
        keyword = match.group(1)
        context: ControlFlowContext = "cleanup" if keyword == "finally" else "error_exception"
        reason = (
            "The call is inside a finally cleanup region."
            if context == "cleanup"
            else "The call is inside an exception handler."
        )
        regions.append(
            _Region(_line_at(content, opening), _line_at(content, closing), context, reason)
        )
    for match in re.finditer(r"\.catch\s*\(", masked):
        opening = masked.find("(", match.start())
        closing = _matching(masked, opening, "(", ")")
        if closing is not None:
            regions.append(
                _Region(
                    _line_at(content, opening),
                    _line_at(content, closing),
                    "error_exception",
                    "The call is inside a Promise rejection handler.",
                )
            )
    for match in re.finditer(r"\bif\s*\(", masked):
        opening = masked.find("(", match.start())
        closing = _matching(masked, opening, "(", ")")
        if closing is None:
            continue
        header = content[opening + 1 : closing]
        main_guard = bool(
            re.search(r"\brequire\.main\s*={2,3}\s*module\b", header)
            or re.search(r"\bimport\.meta\.main\b", header)
        )
        compatibility_guard = bool(
            re.search(r"\btypeof\b", header)
            or re.search(r"\b(?:process\.platform|navigator\.platform)\b", header)
        )
        if not (main_guard or compatibility_guard):
            continue
        brace = masked.find("{", closing)
        if brace < 0 or masked[closing + 1 : brace].strip():
            continue
        end = _matching(masked, brace, "{", "}")
        if main_guard and end is not None:
            regions.append(
                _Region(
                    _line_at(content, brace),
                    _line_at(content, end),
                    "normal_execution",
                    "The call is inside a structurally verified JavaScript module entry guard.",
                )
            )
        if compatibility_guard and end is not None:
            regions.append(
                _Region(
                    _line_at(content, brace),
                    _line_at(content, end),
                    "optional_compatibility",
                    "The call is inside a structurally guarded environment compatibility branch.",
                )
            )
    return regions


def _fallback_from_evidence(relationship: EvidenceRelationship) -> bool:
    text = relationship.evidence_text
    operators = [position for token in ("??", "||") if (position := text.find(token)) >= 0]
    if not operators:
        return False
    target = relationship.target_symbol or relationship.external_target or ""
    leaf = target.rsplit(".", 1)[-1]
    if not leaf:
        return False
    target_match = re.search(rf"\b{re.escape(leaf)}\s*\(", text)
    return bool(target_match and target_match.start() > min(operators))


def _relationship_contract_context(
    relationship: EvidenceRelationship,
) -> tuple[ControlFlowContext, str, str] | None:
    if relationship.relationship_type in _BACKGROUND_RELATIONSHIPS:
        return (
            "background_event",
            "The verified relationship publishes or consumes an event.",
            "high",
        )
    if relationship.relationship_type in _SETUP_RELATIONSHIPS:
        return (
            "setup_bootstrap",
            "The verified relationship registers or composes runtime infrastructure.",
            "high",
        )
    return None


def _propagate_context_through_internal_calls(
    relationships: list[EvidenceRelationship],
) -> list[EvidenceRelationship]:
    """Carry a proven branch context through helpers reached only by that branch."""
    current = list(relationships)
    for _ in range(6):
        incoming: dict[tuple[str, str], set[ControlFlowContext]] = {}
        for item in current:
            if (
                item.target_file
                and item.target_symbol
                and item.relationship_type not in {"imports", "re_exports", "renders"}
            ):
                incoming.setdefault((item.target_file, item.target_symbol), set()).add(
                    item.control_flow_context
                )
        changed = False
        output: list[EvidenceRelationship] = []
        for item in current:
            contexts = (
                incoming.get((item.source_file, item.source_symbol), set())
                if item.source_symbol
                else set()
            )
            inherited = next(iter(contexts)) if len(contexts) == 1 else None
            if (
                inherited
                and inherited != "normal_execution"
                and item.control_flow_context == "normal_execution"
            ):
                item = replace(
                    item,
                    control_flow_context=inherited,
                    control_flow_reason=(
                        "The source symbol is reachable only through a verified "
                        f"{inherited.replace('_', ' ')} call site in the selected evidence."
                    ),
                    control_flow_confidence="high",
                )
                changed = True
            output.append(item)
        current = output
        if not changed:
            break
    return current


def annotate_relationship_control_flow(
    relationships: list[EvidenceRelationship],
    raw_contents: list[dict],
) -> list[EvidenceRelationship]:
    """Attach control context without changing relationship identity or semantics."""
    content_by_path = {
        normalize_repo_path(item.get("path")): str(
            item.get("content") or item.get("content_preview") or ""
        )
        for item in raw_contents
        if normalize_repo_path(item.get("path"))
    }
    regions_by_path: dict[str, list[_Region]] = {}
    for path, content in content_by_path.items():
        if path.endswith(".py"):
            regions_by_path[path] = _python_regions(content)
        elif path.endswith((".js", ".jsx", ".mjs", ".mts", ".ts", ".tsx")):
            regions_by_path[path] = _js_block_regions(content)

    annotated: list[EvidenceRelationship] = []
    for relationship in relationships:
        candidates: list[tuple[ControlFlowContext, str, str]] = []
        contract = _relationship_contract_context(relationship)
        if contract:
            candidates.append(contract)
        matching_regions = [
            region
            for region in regions_by_path.get(relationship.source_file, [])
            if region.contains(relationship.source_line)
        ]
        for region in matching_regions:
            candidates.append((region.context, region.reason, "high"))
        if _fallback_from_evidence(relationship):
            candidates.append(
                (
                    "fallback",
                    "The call is the right-hand alternative of a nullish or boolean fallback expression.",
                    "high",
                )
            )
        if (
            relationship.source_symbol is None
            and relationship.extraction_method == "python_ast"
            and relationship.source_file.rsplit("/", 1)[-1] != "__main__.py"
            and not any(
                region.context == "normal_execution" for region in matching_regions
            )
            and relationship.relationship_type
            in {
                "auth_usage",
                "authorization",
                "database_query",
                "database_read",
                "database_write",
                "delegates_to_native_runtime",
                "external_api_call",
                "invokes",
            }
        ):
            candidates.append(
                (
                    "setup_bootstrap",
                    "The call executes at module initialization rather than inside a runtime handler.",
                    "high",
                )
            )
        if candidates:
            context, reason, confidence = max(
                candidates, key=lambda item: _PRIORITY[item[0]]
            )
        else:
            context, reason, confidence = (
                "normal_execution",
                "The call site is outside recognized error, cleanup, setup, optional, fallback, and background regions.",
                "medium",
            )
        annotated.append(
            replace(
                relationship,
                control_flow_context=context,
                control_flow_reason=reason,
                control_flow_confidence=confidence,
            )
        )
    return _propagate_context_through_internal_calls(annotated)


def control_flow_context_summary(
    relationships: list[EvidenceRelationship],
) -> dict[str, int]:
    return dict(
        sorted(Counter(item.control_flow_context for item in relationships).items())
    )
