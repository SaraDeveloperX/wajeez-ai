"""Conservative Python AST extraction for the internal Evidence IR."""

from __future__ import annotations

import ast
from dataclasses import dataclass
import posixpath
import re
import sys
from app.services.analysis_cache import memoize

from app.analyzers.python_packages import PythonPackageModel, build_python_package_model
from app.analyzers.evidence import normalize_repo_path
from app.analyzers.evidence_ir_models import (
    EvidenceRelationship,
    EvidenceSymbol,
    make_relationship,
    make_symbol,
)
from app.analyzers.evidence_semantics import (
    is_auth_candidate,
    is_auth_semantic,
    is_recognized_config_binding,
    is_recognized_database_call,
)


ROUTE_METHODS = {"delete", "get", "head", "options", "patch", "post", "put"}
DB_READ_METHODS = {
    "all",
    "exec",
    "execute",
    "fetchall",
    "fetchone",
    "first",
    "get",
    "query",
    "scalar",
    "scalars",
    "select",
}
DB_WRITE_METHODS = {
    "add",
    "commit",
    "create",
    "delete",
    "flush",
    "insert",
    "merge",
    "refresh",
    "remove",
    "save",
    "update",
}
HTTP_PACKAGES = {
    "aiohttp",
    "boto3",
    "google",
    "httpx",
    "openai",
    "requests",
    "stripe",
    "urllib3",
}
CONFIG_PATTERN = re.compile(r"(?:config|environment|settings)", re.IGNORECASE)
@dataclass(frozen=True)
class PythonBinding:
    local_name: str
    target_file: str | None
    target_symbol: str | None
    external_target: str | None
    imported_module: str
    binding_kind: str = "symbol"


@dataclass
class PythonExtraction:
    symbols: list[EvidenceSymbol]
    relationships: list[EvidenceRelationship]


def _known_candidate(candidates: list[str], known_paths: set[str]) -> str | None:
    for candidate in candidates:
        normalized = normalize_repo_path(posixpath.normpath(candidate))
        if normalized in known_paths:
            return normalized
    return None


def _resolve_module(source: str, module: str, level: int, known_paths: set[str], package_model: PythonPackageModel | None = None) -> str | None:
    return (package_model or build_python_package_model(known_paths)).resolve(source, module, level)


def _is_native_python_module(
    *,
    source: str,
    module: str,
    level: int,
    native_runtime_modules: dict[str, set[str]],
) -> bool:
    """Recognize an unresolved private module inside a proven PyO3 cdylib package."""
    if level or not module or not module.rsplit(".", 1)[-1].startswith("_"):
        return False
    normalized = re.sub(r"[^A-Za-z0-9]+", "_", module).strip("_").lower()
    normalized = re.sub(r"_+", "_", normalized)
    leaf = module.rsplit(".", 1)[-1].lstrip("_").lower()
    for root, declared_names in native_runtime_modules.items():
        if root and not (source == root or source.startswith(f"{root}/")):
            continue
        if normalized in declared_names or leaf in declared_names:
            return True
    return False


def _attribute_name(node: ast.AST | None) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _attribute_name(node.value)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    return ""


def _line_text(lines: list[str], line: int) -> str:
    if 1 <= line <= len(lines):
        return lines[line - 1].strip()
    return ""


def _environment_subscript_key(node: ast.AST) -> str | None:
    if not isinstance(node, ast.Subscript) or _attribute_name(node.value) != "os.environ":
        return None
    value = node.slice
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return value.value
    return None


def _is_route_function(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for decorator in node.decorator_list:
        if isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute):
            if decorator.func.attr.lower() in ROUTE_METHODS:
                return True
    return False


def _depends_calls(node: ast.AST | None) -> list[ast.Call]:
    if node is None:
        return []
    return [
        child
        for child in ast.walk(node)
        if isinstance(child, ast.Call)
        and _attribute_name(child.func).rsplit(".", 1)[-1] == "Depends"
        and child.args
    ]


def _symbol_kind(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    class_name: str | None,
) -> str:
    if _is_route_function(node):
        return "route_handler"
    if class_name:
        return "method"
    return "function"


def _collect_symbols(tree: ast.Module, path: str) -> tuple[list[EvidenceSymbol], dict[int, str]]:
    symbols: list[EvidenceSymbol] = []
    function_names: dict[int, str] = {}

    def visit_body(body: list[ast.stmt], class_name: str | None = None) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qualified = f"{class_name}.{node.name}" if class_name else node.name
                function_names[id(node)] = qualified
                symbols.append(
                    make_symbol(
                        name=qualified,
                        kind=_symbol_kind(node, class_name),
                        file=path,
                        start_line=node.lineno,
                        end_line=getattr(node, "end_lineno", node.lineno),
                        extraction_method="python_ast",
                    )
                )
            elif isinstance(node, ast.ClassDef):
                symbols.append(
                    make_symbol(
                        name=node.name,
                        kind="class",
                        file=path,
                        start_line=node.lineno,
                        end_line=getattr(node, "end_lineno", node.lineno),
                        extraction_method="python_ast",
                    )
                )
                visit_body(node.body, node.name)
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                value = node.value
                for target in targets:
                    if not isinstance(target, ast.Name):
                        continue
                    name = target.id
                    if _depends_calls(value):
                        kind = "dependency_alias"
                    elif name.isupper() or name.lower() in {
                        "app",
                        "client",
                        "config",
                        "db",
                        "engine",
                        "router",
                        "settings",
                    }:
                        kind = "config_object" if CONFIG_PATTERN.search(name) else "constant"
                    else:
                        continue
                    symbols.append(
                        make_symbol(
                            name=name,
                            kind=kind,
                            file=path,
                            start_line=node.lineno,
                            end_line=getattr(node, "end_lineno", node.lineno),
                            extraction_method="python_ast",
                        )
                    )

    visit_body(tree.body)
    return symbols, function_names


def extract_python_symbols(*, path: str, content: str) -> list[EvidenceSymbol]:
    """Parse only declaration records for the persistent code-intelligence catalog."""
    try:
        tree = ast.parse(content)
    except (SyntaxError, ValueError):
        return []
    return _collect_symbols(tree, path)[0]


def _import_bindings(
    tree: ast.Module,
    path: str,
    known_paths: set[str],
    external_modules: set[str],
    native_runtime_modules: dict[str, set[str]],
    lines: list[str],
    package_model: PythonPackageModel | None = None,
) -> tuple[dict[str, PythonBinding], list[EvidenceRelationship]]:
    bindings: dict[str, PythonBinding] = {}
    relationships: list[EvidenceRelationship] = []

    def verified_external(module: str) -> str | None:
        root = module.lstrip(".").split(".", 1)[0]
        if root in sys.stdlib_module_names or root in external_modules:
            return module.lstrip(".")
        return None

    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name.split(".", 1)[0]
                target_file = _resolve_module(path, alias.name, 0, known_paths, package_model)
                native = (
                    not target_file
                    and _is_native_python_module(
                        source=path,
                        module=alias.name,
                        level=0,
                        native_runtime_modules=native_runtime_modules,
                    )
                )
                external = (
                    None
                    if target_file
                    else f"native:{alias.name}"
                    if native
                    else verified_external(alias.name)
                )
                if not target_file and not external:
                    continue
                binding_external = external
                binding_module = alias.name
                if not alias.asname:
                    binding_module = alias.name.split(".", 1)[0]
                    binding_external = (
                        verified_external(binding_module) if external else None
                    )
                binding = PythonBinding(
                    local,
                    target_file,
                    None,
                    binding_external,
                    binding_module,
                    "module",
                )
                if alias.asname:
                    bindings[local] = binding
                else:
                    # ``import requests.exceptions`` binds ``requests``.  It
                    # must not rewrite that root to ``requests.exceptions``.
                    bindings.setdefault(local, binding)
                relationships.append(
                    make_relationship(
                        source_file=path,
                        source_symbol=None,
                        source_line=node.lineno,
                        target_file=target_file,
                        external_target=external,
                        relationship_type="imports",
                        evidence_type="import_statement",
                        extraction_method="python_ast",
                        evidence_text=_line_text(lines, node.lineno),
                    )
                )
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            module_file = _resolve_module(path, module, node.level, known_paths, package_model)
            module_label = f"{'.' * node.level}{module}"
            for alias in node.names:
                if alias.name == "*":
                    continue
                local = alias.asname or alias.name
                combined = f"{module}.{alias.name}" if module else alias.name
                submodule_file = _resolve_module(path, combined, node.level, known_paths, package_model)
                target_file = submodule_file or module_file
                native = (
                    not target_file
                    and _is_native_python_module(
                        source=path,
                        module=module,
                        level=node.level,
                        native_runtime_modules=native_runtime_modules,
                    )
                )
                target_symbol = None if submodule_file else alias.name
                external = (
                    None
                    if target_file
                    else f"native:{module}"
                    if native
                    else verified_external(f"{module_label}.{alias.name}".strip("."))
                )
                if not target_file and not external:
                    continue
                bindings[local] = PythonBinding(
                    local,
                    target_file,
                    target_symbol,
                    external,
                    module_label,
                    "module" if submodule_file else "symbol",
                )
                relationships.append(
                    make_relationship(
                        source_file=path,
                        source_symbol=None,
                        source_line=node.lineno,
                        target_file=target_file,
                        target_symbol=target_symbol,
                        external_target=external,
                        relationship_type="imports",
                        evidence_type="from_import_statement",
                        extraction_method="python_ast",
                        evidence_text=_line_text(lines, node.lineno),
                    )
                )
    return bindings, relationships


class _RelationshipVisitor(ast.NodeVisitor):
    def __init__(
        self,
        *,
        path: str,
        lines: list[str],
        bindings: dict[str, PythonBinding],
        local_symbols: set[str],
        function_names: dict[int, str],
    ) -> None:
        self.path = path
        self.lines = lines
        self.bindings = bindings
        self.local_symbols = local_symbols
        self.function_names = function_names
        self.relationships: list[EvidenceRelationship] = []
        self.function_stack: list[str] = []
        self.class_stack: list[str] = []
        self.instance_scopes: list[dict[str, tuple[str, str, str | None]]] = [{}]

    @property
    def source_symbol(self) -> str | None:
        return self.function_stack[-1] if self.function_stack else None

    def _resolve_expression(
        self,
        node: ast.AST | None,
    ) -> tuple[str | None, str | None, str | None, str]:
        dotted = _attribute_name(node)
        if not dotted:
            return None, None, None, ""
        parts = dotted.split(".")
        root = parts[0]
        instance = self.instance_scopes[-1].get(root)
        if instance:
            target_file, class_symbol, external_root = instance
            suffix = ".".join(parts[1:])
            target_symbol = f"{class_symbol}.{suffix}" if suffix else class_symbol
            external = (
                f"{external_root}.{suffix}" if external_root and suffix else external_root
            )
            return target_file or None, target_symbol, external, dotted
        binding = self.bindings.get(root)
        if binding:
            suffix = ".".join(parts[1:])
            target_symbol = suffix or binding.target_symbol
            if binding.target_symbol and suffix:
                target_symbol = f"{binding.target_symbol}.{suffix}"
            external = None
            if binding.external_target:
                external = ".".join(
                    part for part in (binding.external_target, suffix) if part
                )
            return binding.target_file, target_symbol, external, dotted
        if root == "self" and len(parts) == 2 and self.class_stack:
            return self.path, f"{self.class_stack[-1]}.{parts[-1]}", None, dotted
        if root in self.local_symbols:
            return self.path, dotted, None, dotted
        return None, None, None, dotted

    def _append(
        self,
        *,
        node: ast.AST,
        relationship_type: str,
        evidence_type: str,
        target_file: str | None = None,
        target_symbol: str | None = None,
        external_target: str | None = None,
        source_symbol: str | None = None,
        confidence: str = "high",
        receiver_identity: str | None = None,
        receiver_kind: str | None = None,
        target_kind: str | None = None,
    ) -> None:
        line = int(getattr(node, "lineno", 1) or 1)
        if not target_file and not target_symbol and not external_target:
            return
        self.relationships.append(
            make_relationship(
                source_file=self.path,
                source_symbol=source_symbol if source_symbol is not None else self.source_symbol,
                source_line=line,
                target_file=target_file,
                target_symbol=target_symbol,
                external_target=external_target,
                relationship_type=relationship_type,
                evidence_type=evidence_type,
                extraction_method="python_ast",
                evidence_text=_line_text(self.lines, line),
                confidence=confidence,
                receiver_identity=receiver_identity,
                receiver_kind=receiver_kind,
                target_kind=target_kind,
            )
        )

    def _call_metadata(
        self,
        node: ast.AST,
    ) -> tuple[str | None, str | None, str | None]:
        dotted = _attribute_name(node)
        if not dotted:
            return None, None, None
        parts = dotted.split(".")
        root = parts[0]
        leaf = parts[-1]
        instance = self.instance_scopes[-1].get(root)
        if instance:
            _, class_symbol, external_root = instance
            return (
                external_root or class_symbol,
                "instance",
                "method" if len(parts) > 1 else "instance",
            )
        binding = self.bindings.get(root)
        if binding:
            if leaf[:1].isupper():
                target_kind = "constructor"
                receiver_kind = "class"
            elif len(parts) == 1:
                target_kind = "constructor" if leaf[:1].isupper() else "function"
                receiver_kind = "class" if target_kind == "constructor" else "module"
            else:
                target_kind = "method" if binding.binding_kind == "symbol" else "function"
                receiver_kind = "class" if (
                    binding.target_symbol or ""
                )[:1].isupper() else "module"
            return (
                binding.external_target
                or binding.target_symbol
                or binding.target_file
                or binding.imported_module,
                receiver_kind,
                target_kind,
            )
        if root == "self" and len(parts) > 1:
            return (
                self.class_stack[-1] if self.class_stack else "self",
                "instance",
                "method",
            )
        if root in self.local_symbols:
            return None, None, "constructor" if leaf[:1].isupper() else "function"
        return None, "unknown", "unknown"

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        qualified = self.function_names.get(id(node), node.name)
        self.function_stack.append(qualified)
        self.instance_scopes.append(dict(self.instance_scopes[-1]))
        self._decorator_relationships(node)
        self._dependency_relationships(node)
        for statement in node.body:
            self.visit(statement)
        self.instance_scopes.pop()
        self.function_stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_function(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.class_stack.append(node.name)
        for statement in node.body:
            self.visit(statement)
        self.class_stack.pop()

    def _constructor_binding(
        self,
        value: ast.AST,
    ) -> tuple[str, str, str | None] | None:
        if not isinstance(value, ast.Call):
            return None
        target_file, target_symbol, external, _ = self._resolve_expression(value.func)
        class_symbol = (target_symbol or external or "").rsplit(".", 1)[-1]
        if not class_symbol[:1].isupper():
            return None
        return target_file or "", target_symbol or class_symbol, external

    def visit_Assign(self, node: ast.Assign) -> None:
        self.visit(node.value)
        for target in node.targets:
            if isinstance(target, ast.Name):
                self._dependency_alias_relationships(target.id, node.value)
        constructor = self._constructor_binding(node.value)
        if constructor:
            for target in node.targets:
                if isinstance(target, ast.Name):
                    self.instance_scopes[-1][target.id] = constructor

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self.visit(node.value)
            if isinstance(node.target, ast.Name):
                self._dependency_alias_relationships(node.target.id, node.value)
            constructor = self._constructor_binding(node.value)
            if constructor and isinstance(node.target, ast.Name):
                self.instance_scopes[-1][node.target.id] = constructor

    def _dependency_alias_relationships(self, alias: str, value: ast.AST) -> None:
        for depends in _depends_calls(value):
            target_file, target_symbol, external, dotted = self._resolve_expression(
                depends.args[0]
            )
            self._append(
                node=depends,
                source_symbol=alias,
                target_file=target_file,
                target_symbol=target_symbol,
                external_target=external,
                relationship_type=(
                    "auth_dependency"
                    if is_auth_semantic(
                        alias, dotted, target_symbol, target_file, external
                    )
                    else "dependency_injection"
                ),
                evidence_type="dependency_alias_definition",
            )

    def _visit_with(self, node: ast.With | ast.AsyncWith) -> None:
        saved = dict(self.instance_scopes[-1])
        for item in node.items:
            self.visit(item.context_expr)
            constructor = self._constructor_binding(item.context_expr)
            if constructor and isinstance(item.optional_vars, ast.Name):
                self.instance_scopes[-1][item.optional_vars.id] = constructor
        for statement in node.body:
            self.visit(statement)
        self.instance_scopes[-1] = saved

    def visit_With(self, node: ast.With) -> None:
        self._visit_with(node)

    def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
        self._visit_with(node)

    def _decorator_relationships(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
    ) -> None:
        for decorator in node.decorator_list:
            if not isinstance(decorator, ast.Call):
                continue
            dotted = _attribute_name(decorator.func)
            method = dotted.rsplit(".", 1)[-1].lower()
            if method in ROUTE_METHODS:
                receiver_identity, receiver_kind, _ = self._call_metadata(
                    decorator.func
                )
                self._append(
                    node=decorator,
                    source_symbol=dotted,
                    target_file=self.path,
                    target_symbol=self.source_symbol,
                    relationship_type="route_registration",
                    evidence_type="route_decorator",
                    receiver_identity=receiver_identity,
                    receiver_kind=receiver_kind,
                    target_kind="method",
                )
            elif method in {"on_event", "task"} or dotted.endswith(".listener"):
                self._append(
                    node=decorator,
                    source_symbol=dotted,
                    target_file=self.path,
                    target_symbol=self.source_symbol,
                    relationship_type="event_registration",
                    evidence_type="event_decorator",
                )

    def _dependency_relationships(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
    ) -> None:
        argument_nodes: list[ast.AST] = []
        argument_nodes.extend(node.args.defaults)
        argument_nodes.extend(default for default in node.args.kw_defaults if default is not None)
        for argument in (*node.args.args, *node.args.kwonlyargs):
            if argument.annotation is not None:
                argument_nodes.append(argument.annotation)
        for argument_node in argument_nodes:
            for child in _depends_calls(argument_node):
                target_file, target_symbol, external, dotted = self._resolve_expression(child.args[0])
                relationship_type = (
                    "auth_dependency"
                    if is_auth_semantic(
                        dotted, target_symbol, target_file, external
                    )
                    else "dependency_injection"
                )
                self._append(
                    node=child,
                    target_file=target_file,
                    target_symbol=target_symbol,
                    external_target=external,
                    relationship_type=relationship_type,
                    evidence_type="fastapi_depends",
                )
        for argument in (*node.args.args, *node.args.kwonlyargs):
            annotation_name = _attribute_name(argument.annotation)
            if not annotation_name or _depends_calls(argument.annotation):
                continue
            target_file, target_symbol, external, dotted = self._resolve_expression(
                argument.annotation
            )
            is_dependency_alias = (
                annotation_name.lower().endswith("dep")
                or (
                    target_file
                    and target_file.rsplit("/", 1)[-1]
                    in {"dependencies.py", "deps.py"}
                )
            )
            if not is_dependency_alias or not (target_file or external):
                continue
            self._append(
                node=argument.annotation,
                target_file=target_file,
                target_symbol=target_symbol,
                external_target=external,
                relationship_type=(
                    "auth_dependency"
                    if is_auth_semantic(
                        annotation_name, dotted, target_symbol, target_file, external
                    )
                    else "dependency_injection"
                ),
                evidence_type="dependency_annotation_alias",
            )

    def visit_Call(self, node: ast.Call) -> None:
        dotted = _attribute_name(node.func)
        method = dotted.rsplit(".", 1)[-1].lower()
        resolved_target_file, resolved_target_symbol, resolved_external, resolved_name = (
            self._resolve_expression(node.func)
        )
        receiver_identity, receiver_kind, target_kind = self._call_metadata(node.func)

        if method == "include_router" and node.args:
            target_file, target_symbol, external, _ = self._resolve_expression(node.args[0])
            self._append(
                node=node,
                source_symbol=dotted or self.source_symbol,
                target_file=target_file,
                target_symbol=target_symbol,
                external_target=external,
                relationship_type="route_registration",
                evidence_type="include_router_call",
                receiver_identity=receiver_identity,
                receiver_kind=receiver_kind,
                target_kind="method",
            )
        elif method in {"add_event_handler", "add_listener", "connect", "subscribe"}:
            handler = node.args[-1] if node.args else None
            target_file, target_symbol, external, _ = self._resolve_expression(handler)
            self._append(
                node=node,
                source_symbol=dotted or self.source_symbol,
                target_file=target_file,
                target_symbol=target_symbol,
                external_target=external,
                relationship_type="event_registration",
                evidence_type="event_registration_call",
            )
        elif dotted in {"os.getenv", "os.environ.get"}:
            key = "environment"
            if node.args and isinstance(node.args[0], ast.Constant):
                key = str(node.args[0].value)
            self._append(
                node=node,
                external_target=f"environment:{key}",
                relationship_type="config_read",
                evidence_type="environment_read",
            )
        elif method in DB_READ_METHODS | DB_WRITE_METHODS and is_recognized_database_call(
            receiver=dotted,
            method=method,
            target_file=resolved_target_file,
            external_target=resolved_external,
        ):
            relation = "database_write" if method in DB_WRITE_METHODS else "database_read"
            self._append(
                node=node,
                target_file=resolved_target_file,
                target_symbol=resolved_target_symbol,
                external_target=resolved_external or (
                    None if resolved_target_file else dotted
                ),
                relationship_type=relation,
                evidence_type="database_method_call",
                confidence="high",
                receiver_identity=receiver_identity,
                receiver_kind=receiver_kind,
                target_kind=target_kind,
            )
        else:
            if resolved_external and resolved_external.startswith("native:"):
                relationship_type = "delegates_to_native_runtime"
                evidence_type = "compiled_extension_call"
            elif resolved_external and resolved_external.split(".", 1)[0] in HTTP_PACKAGES:
                relationship_type = "external_api_call"
                evidence_type = "imported_external_call"
            elif is_auth_candidate(
                resolved_name,
                resolved_target_symbol,
                resolved_target_file,
                resolved_external,
            ) and (resolved_target_file or resolved_external):
                relationship_type = "auth_usage"
                evidence_type = "auth_call"
            elif resolved_target_file:
                relationship_type = "invokes"
                evidence_type = "resolved_call"
            else:
                relationship_type = ""
                evidence_type = ""
            if relationship_type:
                self._append(
                    node=node,
                    target_file=resolved_target_file,
                    target_symbol=resolved_target_symbol,
                    external_target=resolved_external,
                    relationship_type=relationship_type,
                    evidence_type=evidence_type,
                    receiver_identity=receiver_identity,
                    receiver_kind=receiver_kind,
                    target_kind=(
                        "external_boundary"
                        if relationship_type == "delegates_to_native_runtime"
                        else target_kind
                    ),
                )
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        dotted = _attribute_name(node)
        parts = dotted.split(".") if dotted else []
        if len(parts) >= 2:
            binding = self.bindings.get(parts[0])
            if binding and is_recognized_config_binding(
                local_name=parts[0],
                imported_module=binding.imported_module,
                target_file=binding.target_file,
                external_target=binding.external_target,
            ):
                target_symbol = ".".join(parts[1:])
                self._append(
                    node=node,
                    target_file=binding.target_file,
                    target_symbol=target_symbol,
                    external_target=binding.external_target,
                    relationship_type="config_read",
                    evidence_type="imported_config_attribute",
                )
        self.generic_visit(node)

    def visit_Subscript(self, node: ast.Subscript) -> None:
        key = _environment_subscript_key(node)
        if key is not None:
            is_write = isinstance(node.ctx, (ast.Store, ast.Del))
            self._append(
                node=node,
                external_target=f"environment:{key}",
                relationship_type="config_write" if is_write else "config_read",
                evidence_type="environment_write" if is_write else "environment_read",
            )
        self.generic_visit(node)


@memoize('python_extraction')
def extract_python_evidence(
    *,
    path: str,
    content: str,
    known_paths: set[str],
    external_modules: set[str] | None = None,
    native_runtime_modules: dict[str, set[str]] | None = None,
    package_model: PythonPackageModel | None = None,
) -> PythonExtraction:
    try:
        tree = ast.parse(content)
    except (SyntaxError, ValueError):
        return PythonExtraction(symbols=[], relationships=[])

    lines = content.splitlines()
    symbols, function_names = _collect_symbols(tree, path)
    bindings, import_relationships = _import_bindings(
        tree,
        path,
        known_paths,
        external_modules or set(),
        native_runtime_modules or {},
        lines,
        package_model,
    )
    local_symbols = {symbol.name for symbol in symbols if "." not in symbol.name}
    visitor = _RelationshipVisitor(
        path=path,
        lines=lines,
        bindings=bindings,
        local_symbols=local_symbols,
        function_names=function_names,
    )
    visitor.visit(tree)
    return PythonExtraction(
        symbols=symbols,
        relationships=import_relationships + visitor.relationships,
    )
