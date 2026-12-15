"""Small parser-backed declaration and module extractor.

This module intentionally extracts only durable syntax facts.  Python uses the
standard-library AST and JavaScript/TypeScript use tree-sitter.  Execution
relationships are resolved later from the concrete source selected by a
question; this catalog never guesses dynamic targets.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
import os
from typing import Iterable

from tree_sitter import Node
from tree_sitter_language_pack import get_parser

from app.analyzers.evidence_ir_models import (
    EvidenceRelationship,
    EvidenceSymbol,
    make_relationship,
    make_symbol,
)
from app.analyzers.javascript_evidence_extractor import (
    JS_EXTENSIONS,
    _resolve_js_module,
)
from app.analyzers.python_evidence_extractor import _resolve_module
from app.analyzers.python_packages import PythonPackageModel


@dataclass(frozen=True)
class ParsedSource:
    symbols: tuple[EvidenceSymbol, ...]
    module_relationships: tuple[EvidenceRelationship, ...]
    parser: str
    has_errors: bool = False


def _python_overload(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for decorator in node.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        if isinstance(target, ast.Name) and target.id == "overload":
            return True
        if isinstance(target, ast.Attribute) and target.attr == "overload":
            return True
    return False


def _python_symbols(tree: ast.Module, path: str) -> list[EvidenceSymbol]:
    output: list[EvidenceSymbol] = []

    def visit(body: Iterable[ast.stmt], owners: tuple[str, ...] = ()) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = ".".join((*owners, node.name))
                base = "method" if owners else "function"
                kind = f"{base}_overload" if _python_overload(node) else base
                output.append(make_symbol(
                    name=name,
                    kind=kind,
                    file=path,
                    start_line=node.lineno,
                    end_line=int(getattr(node, "end_lineno", node.lineno) or node.lineno),
                    extraction_method="python_ast",
                ))
                # Nested functions are real qualified definitions, but local
                # assignments are intentionally excluded from the catalog.
                visit(node.body, (*owners, node.name))
            elif isinstance(node, ast.ClassDef):
                name = ".".join((*owners, node.name))
                output.append(make_symbol(
                    name=name,
                    kind="class",
                    file=path,
                    start_line=node.lineno,
                    end_line=int(getattr(node, "end_lineno", node.lineno) or node.lineno),
                    extraction_method="python_ast",
                ))
                visit(node.body, (*owners, node.name))
            elif not owners and isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if isinstance(target, ast.Name):
                        output.append(make_symbol(
                            name=target.id,
                            kind="variable",
                            file=path,
                            start_line=node.lineno,
                            end_line=int(getattr(node, "end_lineno", node.lineno) or node.lineno),
                            extraction_method="python_ast",
                        ))

    visit(tree.body)
    return output


def _python_modules(
    tree: ast.Module,
    path: str,
    content: str,
    known_paths: set[str],
    package_model: PythonPackageModel | None = None,
) -> list[EvidenceRelationship]:
    output: list[EvidenceRelationship] = []
    lines = content.splitlines()

    def evidence_line(number: int) -> str:
        return lines[number - 1].strip() if 1 <= number <= len(lines) else ""

    package_export = path.endswith("/__init__.py") or path == "__init__.py"
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                target = _resolve_module(path, alias.name, 0, known_paths, package_model)
                if target:
                    output.append(make_relationship(
                        source_file=path,
                        source_symbol=alias.asname or alias.name.split(".", 1)[0],
                        source_line=node.lineno,
                        target_file=target,
                        relationship_type="imports",
                        evidence_type="import_statement",
                        extraction_method="python_ast",
                        evidence_text=evidence_line(node.lineno),
                    ))
        elif isinstance(node, ast.ImportFrom):
            target = _resolve_module(path, node.module or "", node.level, known_paths, package_model)
            for alias in node.names:
                if alias.name == '*':
                    continue
                module = '.'.join(filter(None, [node.module, alias.name]))
                child = _resolve_module(path, module, node.level, known_paths, package_model)
                resolved = child or target
                if not resolved:
                    continue
                local = alias.asname or alias.name
                output.append(make_relationship(
                    source_file=path,
                    source_symbol=local,
                    source_line=node.lineno,
                    target_file=resolved,
                    target_symbol=None if child else alias.name,
                    relationship_type="re_exports" if package_export and not local.startswith("_") else "imports",
                    evidence_type="python_package_reexport" if package_export and not local.startswith("_") else "from_import_statement",
                    extraction_method="python_ast",
                    evidence_text=evidence_line(node.lineno),
                ))
    return output


def _text(source: bytes, node: Node | None) -> str:
    if node is None:
        return ""
    return source[node.start_byte:node.end_byte].decode("utf-8", errors="strict")


def _js_kind(node: Node, name: str, owner: str | None, path: str) -> str:
    if node.type in {"function_signature", "method_signature", "abstract_method_signature"}:
        return "method_overload" if owner else "function_overload"
    if node.type in {"class_declaration", "abstract_class_declaration"}:
        return "class"
    if node.type == "interface_declaration":
        return "interface"
    if node.type == "type_alias_declaration":
        return "type_alias"
    if node.type == "enum_declaration":
        return "enum"
    if node.type in {"internal_module", "module"}:
        return "namespace"
    if owner:
        return "method"
    if path.lower().endswith((".jsx", ".tsx")) and name[:1].isupper():
        return "react_component"
    return "function"


_JS_DECLARATIONS = {
    "function_declaration", "generator_function_declaration", "function_signature",
    "class_declaration", "abstract_class_declaration", "interface_declaration",
    "type_alias_declaration", "enum_declaration", "internal_module", "module",
}
_JS_CALLABLE_VALUES = {"arrow_function", "function_expression", "generator_function"}


def _js_symbols(root: Node, source: bytes, path: str) -> list[EvidenceSymbol]:
    output: list[EvidenceSymbol] = []

    def add(name: str, kind: str, node: Node, owner: str | None = None) -> None:
        if not name:
            return
        qualified = f"{owner}.{name}" if owner else name
        output.append(make_symbol(
            name=qualified,
            kind=kind,
            file=path,
            start_line=node.start_point.row + 1,
            end_line=max(node.start_point.row + 1, node.end_point.row + 1),
            extraction_method="tree_sitter",
        ))

    def walk(node: Node, owner: str | None = None) -> None:
        current = node
        if node.type == "export_statement":
            declaration = next((child for child in node.named_children if child.type != "export_clause" and child.type != "string"), None)
            if declaration is not None:
                current = declaration
        if current.type in _JS_DECLARATIONS:
            name = _text(source, current.child_by_field_name("name")).strip("'\"")
            add(name, _js_kind(current, name, owner, path), current, owner)
            if current.type in {
                "function_declaration", "generator_function_declaration",
                "function_signature", "type_alias_declaration", "enum_declaration",
            }:
                return
            nested_owner = f"{owner}.{name}" if owner and name else name or owner
            for child in current.named_children:
                if child != current.child_by_field_name("name"):
                    walk(child, nested_owner)
            return
        if current.type in {"method_definition", "method_signature", "abstract_method_signature"}:
            name = _text(source, current.child_by_field_name("name"))
            add(name, _js_kind(current, name, owner, path), current, owner)
            return
        if current.type in {"lexical_declaration", "variable_declaration"}:
            for declarator in (child for child in current.named_children if child.type == "variable_declarator"):
                name_node = declarator.child_by_field_name("name")
                value = declarator.child_by_field_name("value")
                name = _text(source, name_node)
                if not name or not name_node or name_node.type not in {"identifier", "property_identifier"}:
                    continue
                kind = _js_kind(value or declarator, name, owner, path) if value and value.type in _JS_CALLABLE_VALUES else "variable"
                add(name, kind, declarator, owner)
            return
        if current.type in {"public_field_definition", "field_definition"}:
            name = _text(source, current.child_by_field_name("name"))
            value = current.child_by_field_name("value")
            add(name, "method" if value and value.type in _JS_CALLABLE_VALUES else "property", current, owner)
            return
        if current.type in {
            "program", "statement_block", "class_body", "interface_body",
            "declaration_list", "ambient_declaration",
        }:
            for child in current.named_children:
                walk(child, owner)

    walk(root)
    return output


def _string_value(source: bytes, node: Node | None) -> str:
    value = _text(source, node)
    return value[1:-1] if len(value) >= 2 and value[0] in "'\"`" else value


def _js_modules(
    root: Node,
    source: bytes,
    path: str,
    known_paths: set[str],
) -> list[EvidenceRelationship]:
    output: list[EvidenceRelationship] = []
    for node in root.named_children:
        if node.type not in {"import_statement", "export_statement"}:
            continue
        target_node = next((child for child in node.named_children if child.type == "string"), None)
        if target_node is None:
            continue
        target_file = _resolve_js_module(path, _string_value(source, target_node), known_paths)
        if not target_file:
            continue
        line = node.start_point.row + 1
        statement = _text(source, node).splitlines()[0][:240]
        if node.type == "import_statement":
            output.append(make_relationship(
                source_file=path,
                source_symbol=None,
                source_line=line,
                target_file=target_file,
                relationship_type="imports",
                evidence_type="import_statement",
                extraction_method="tree_sitter",
                evidence_text=statement,
            ))
            continue
        clause = next((child for child in node.named_children if child.type == "export_clause"), None)
        if clause is None:
            output.append(make_relationship(
                source_file=path,
                source_symbol="export *",
                source_line=line,
                target_file=target_file,
                target_symbol="*",
                relationship_type="re_exports",
                evidence_type="wildcard_reexport",
                extraction_method="tree_sitter",
                evidence_text=statement,
            ))
            continue
        for specifier in (child for child in clause.named_children if child.type == "export_specifier"):
            identifiers = [child for child in specifier.named_children if child.type in {"identifier", "type_identifier"}]
            if not identifiers:
                continue
            imported = _text(source, identifiers[0])
            exported = _text(source, identifiers[-1])
            output.append(make_relationship(
                source_file=path,
                source_symbol=f"export {exported}",
                source_line=line,
                target_file=target_file,
                target_symbol=imported,
                relationship_type="re_exports",
                evidence_type="named_reexport",
                extraction_method="tree_sitter",
                evidence_text=statement,
            ))
    return output


def parse_source(
    *,
    path: str,
    content: str,
    known_paths: set[str],
    package_model: PythonPackageModel | None = None,
) -> ParsedSource:
    """Parse one complete source body into declarations and static modules."""
    extension = os.path.splitext(path)[1].lower()
    if extension == ".py":
        try:
            tree = ast.parse(content, filename=path, type_comments=True)
        except (SyntaxError, ValueError, TypeError):
            return ParsedSource((), (), "python_ast", True)
        return ParsedSource(
            tuple(_python_symbols(tree, path)),
            tuple(_python_modules(tree, path, content, known_paths, package_model)),
            "python_ast",
            False,
        )
    if extension in JS_EXTENSIONS:
        language = "tsx" if extension == ".tsx" else "typescript" if extension in {".ts", ".mts"} else "javascript"
        source = content.encode("utf-8")
        tree = get_parser(language).parse(source)
        return ParsedSource(
            tuple(_js_symbols(tree.root_node, source, path)),
            tuple(_js_modules(tree.root_node, source, path, known_paths)),
            f"tree_sitter_{language}",
            bool(tree.root_node.has_error),
        )
    return ParsedSource((), (), "unsupported", False)
