"""Extract import relationships from important file contents."""

from __future__ import annotations

import ast
import os
import posixpath
import re

from app.analyzers.python_packages import PythonPackageModel, build_python_package_model

MAX_RELATIONSHIPS = 200

# ── Supported extensions ──────────────────────────────────────────────
_JS_EXTENSIONS = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".mts"}
_PY_EXTENSIONS = {".py"}

# ── JS/TS import patterns ────────────────────────────────────────────
# import X from "..."  /  import { X } from "..."  /  import "..."
_RE_JS_IMPORT = re.compile(
    r"""import\s+(?:.*?\s+from\s+)?["']([^"']+)["']""",
    re.MULTILINE,
)

# const X = require("...")  /  require("...")
_RE_JS_REQUIRE = re.compile(
    r"""require\s*\(\s*["']([^"']+)["']\s*\)""",
    re.MULTILINE,
)

# export { name } from "..." / export * from "..."
_RE_JS_EXPORT_FROM = re.compile(
    r"""export\s+(?:\*|\{[^}]*\})\s+from\s+["']([^"']+)["']""",
    re.MULTILINE,
)

# ── Python import patterns ───────────────────────────────────────────
# from module import ...
_PY_MODULE_RE = re.compile(r"^\.*[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$|^\.+$")
_RE_PY_FROM = re.compile(
    r"""^\s*from\s+(\.*[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*|\.+)\s+import\s+""",
)

# import module  (possibly comma-separated)
_RE_PY_IMPORT = re.compile(
    r"""^\s*import\s+(.+?)\s*(?:#.*)?$""",
)


def _extract_js_imports(content: str) -> list[str]:
    """Return deduplicated import targets from JS/TS content."""
    targets: list[str] = []
    seen: set[str] = set()

    for match in _RE_JS_IMPORT.finditer(content):
        target = match.group(1)
        if target not in seen:
            targets.append(target)
            seen.add(target)

    for match in _RE_JS_REQUIRE.finditer(content):
        target = match.group(1)
        if target not in seen:
            targets.append(target)
            seen.add(target)

    for match in _RE_JS_EXPORT_FROM.finditer(content):
        target = match.group(1)
        if target not in seen:
            targets.append(target)
            seen.add(target)

    return targets


def _extract_py_imports(content: str) -> list[str]:
    """Return deduplicated import targets from Python content."""
    targets: list[str] = []
    seen: set[str] = set()

    def add(module: str) -> None:
        module = _clean_py_module(module)
        if module and module not in seen:
            targets.append(module)
            seen.add(module)

    try:
        parsed = ast.parse(content)
    except SyntaxError:
        return _extract_py_imports_line_fallback(content)

    for node in ast.walk(parsed):
        if isinstance(node, ast.Import):
            for alias in node.names:
                add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            prefix = "." * int(node.level or 0)
            if node.module:
                add(f"{prefix}{node.module}")
            elif prefix:
                add(prefix)

    return targets


def _clean_py_module(module: str) -> str:
    module = module.strip()
    if " as " in module:
        module = module.split(" as ", 1)[0].strip()
    if not module or "\n" in module or "\r" in module or " " in module or "\t" in module:
        return ""
    return module if _PY_MODULE_RE.match(module) else ""


def _extract_py_imports_line_fallback(content: str) -> list[str]:
    """Best-effort line parser for syntactically invalid Python snippets."""
    targets: list[str] = []
    seen: set[str] = set()

    def add(module: str) -> None:
        module = _clean_py_module(module)
        if module and module not in seen:
            targets.append(module)
            seen.add(module)

    for line in content.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        from_match = _RE_PY_FROM.match(line)
        if from_match:
            add(from_match.group(1))
            continue

        import_match = _RE_PY_IMPORT.match(line)
        if import_match:
            for part in import_match.group(1).split(","):
                add(part)

    return targets


# ── Public API ────────────────────────────────────────────────────────

def analyze_imports(
    files_content: list[dict],
    known_paths: set[str] | None = None,
) -> list[dict]:
    return analyze_imports_with_tree(files_content, known_paths)


_JS_RESOLUTION_EXTENSIONS = ("", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".mts", ".json")
_PY_RESOLUTION_SUFFIXES = (".py", "/__init__.py")


def _first_known(candidates: list[str], known_paths: set[str]) -> str | None:
    for candidate in candidates:
        normalized = posixpath.normpath(candidate).lstrip("./")
        if normalized in known_paths:
            return normalized
    return None


def _resolve_js_target(source: str, target: str, known_paths: set[str]) -> str | None:
    if target.startswith(("@/", "~/")):
        base = target[2:]
    elif target.startswith("/"):
        base = target.lstrip("/")
    elif target.startswith("."):
        base = posixpath.normpath(posixpath.join(posixpath.dirname(source), target))
    else:
        return None
    candidates: list[str] = []
    for extension in _JS_RESOLUTION_EXTENSIONS:
        candidates.append(base + extension)
    for extension in _JS_RESOLUTION_EXTENSIONS[1:]:
        candidates.append(posixpath.join(base, "index" + extension))
    return _first_known(candidates, known_paths)


def _resolve_python_target(source: str, target: str, known_paths: set[str], package_model: PythonPackageModel | None = None) -> str | None:
    dots = len(target) - len(target.lstrip('.'))
    return (package_model or build_python_package_model(known_paths)).resolve(source, target[dots:], dots)


def _resolve_internal_target(
    source: str,
    target: str,
    extension: str,
    known_paths: set[str],
) -> str | None:
    if extension in _JS_EXTENSIONS:
        return _resolve_js_target(source, target, known_paths)
    if extension in _PY_EXTENSIONS:
        return _resolve_python_target(source, target, known_paths)
    return None


def analyze_imports_with_tree(
    files_content: list[dict],
    known_paths: set[str] | None = None,
) -> list[dict]:
    """Extract imports and resolve internal targets against the repository tree."""
    relationships: list[dict] = []
    seen: set[tuple[str, str]] = set()
    known = {path.replace("\\", "/").strip("/") for path in (known_paths or set())}

    package_model = build_python_package_model(known, files_content)

    for item in files_content:
        path = str(item.get("path", "")).replace("\\", "/").strip("/")
        content: str = item.get("content") or item.get("content_preview", "")
        if not path or not content:
            continue

        _, ext = os.path.splitext(path)
        ext = ext.lower()

        try:
            if ext in _JS_EXTENSIONS:
                targets = _extract_js_imports(content)
            elif ext in _PY_EXTENSIONS:
                targets = _extract_py_imports(content)
                # Namespace packages can lack an __init__.py for the base
                # module; resolve each explicit child before classifying it.
                for node in ast.walk(ast.parse(content)):
                    if isinstance(node, ast.ImportFrom):
                        base = '.' * node.level + (node.module or '')
                        for alias in node.names:
                            if alias.name == '*':
                                continue
                            module = '.'.join(filter(None, [node.module, alias.name]))
                            if package_model.resolve(path, module, node.level):
                                if base in targets:
                                    targets.remove(base)
                                targets.append('.' * node.level + module)
            else:
                continue
        except Exception:
            # Never break the whole analysis for one bad file
            continue

        for target in targets:
            resolved = (_resolve_python_target(path, target, known, package_model) if ext == ".py"
                        else _resolve_internal_target(path, target, ext, known)) if known else None
            relationship_target = resolved or target
            key = (path, relationship_target)
            if key in seen:
                continue
            seen.add(key)

            relationships.append({
                "source": path,
                "target": relationship_target,
                "type": "internal_import" if resolved else "external_import",
                "raw_import": target,
                "resolved": bool(resolved),
            })

            if len(relationships) >= MAX_RELATIONSHIPS:
                return relationships

    return relationships
