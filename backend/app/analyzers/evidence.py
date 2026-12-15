"""Shared repository-evidence normalization and validation helpers."""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Iterable

FILE_LIKE_EXTENSIONS = {
    ".c", ".cjs", ".conf", ".cpp", ".cs", ".css", ".go", ".gradle",
    ".h", ".html", ".java", ".js", ".json", ".jsx", ".kt", ".md",
    ".mdx", ".mjs", ".mts", ".php", ".properties", ".py", ".rb",
    ".rs", ".rst", ".scss", ".sh", ".sql", ".toml", ".ts", ".tsx",
    ".txt", ".xml", ".yaml", ".yml",
}
FILE_LIKE_BASENAMES = {
    "dockerfile", "makefile", "pipfile", "procfile", "readme", "license",
    "cargo.lock", "cargo.toml", "go.mod", "go.sum", "package.json",
    "pyproject.toml", "requirements.txt", "pnpm-workspace.yaml",
}
SECRET_BASENAMES = {
    ".env", ".env.local", ".env.production", ".env.development",
    "credentials", "credentials.json", "secrets.json", "id_rsa", "id_dsa",
}
SECRET_SUFFIXES = {".pem", ".key", ".p12", ".pfx"}
SECRET_ASSIGNMENT = re.compile(
    r"(?im)((?:[\"']?)(?:api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret|password|private[_-]?key)(?:[\"']?)\s*[:=]\s*)([\"'])([^\"'\r\n]{8,})(\2)"
)
PATH_TOKEN = re.compile(
    r"(?<![\w@.-])(?:[A-Za-z0-9_.()@+-]+/)+(?:[A-Za-z0-9_.()@+-]+)"
)
SYMBOL_PATTERNS = (
    re.compile(r"^\s*(?:async\s+)?def\s+([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE),
    re.compile(r"^\s*class\s+([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE),
    re.compile(
        r"^\s*(?:export\s+)?(?:async\s+)?(?:function|class|interface|type|const)\s+([A-Za-z_$][A-Za-z0-9_$]*)",
        re.MULTILINE,
    ),
)
SYMBOL_RECORD_PATTERNS = (
    ("function", re.compile(r"^\s*(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)", re.MULTILINE)),
    ("class", re.compile(r"^\s*(?:export\s+)?class\s+([A-Za-z_$][A-Za-z0-9_$]*)", re.MULTILINE)),
    ("component", re.compile(r"^\s*export\s+(?:default\s+)?(?:function|const)\s+([A-Z][A-Za-z0-9_$]*)", re.MULTILINE)),
    ("export", re.compile(r"^\s*export\s+(?:default\s+)?(?:const|let|var|interface|type)\s+([A-Za-z_$][A-Za-z0-9_$]*)", re.MULTILINE)),
    ("python_function", re.compile(r"^\s*(?:async\s+)?def\s+([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE)),
    ("python_class", re.compile(r"^\s*class\s+([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE)),
    ("route_handler", re.compile(r"^\s*@(?:app|router)\.(?:get|post|put|patch|delete|options|head)\([^\n]*\)\s*\n\s*(?:async\s+)?def\s+([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE)),
    ("nestjs_controller", re.compile(r"@Controller\([^\n]*\)\s*(?:export\s+)?class\s+([A-Za-z_$][A-Za-z0-9_$]*)", re.MULTILINE)),
    ("nestjs_service", re.compile(r"@Injectable\([^\n]*\)?\s*(?:export\s+)?class\s+([A-Za-z_$][A-Za-z0-9_$]*)", re.MULTILINE)),
)


def normalize_repo_path(value: object) -> str:
    """Return one safe, relative POSIX repository path or an empty string."""
    path = str(value or "").replace("\\", "/").strip().strip("/")
    if not path or "\x00" in path:
        return ""
    parts = [part for part in path.split("/") if part not in {"", "."}]
    if not parts or any(part == ".." for part in parts):
        return ""
    return "/".join(parts)


def tree_path_sets(tree_items: Iterable[dict]) -> tuple[set[str], set[str]]:
    files: set[str] = set()
    directories: set[str] = set()
    for item in tree_items:
        path = normalize_repo_path(item.get("path"))
        if not path:
            continue
        if item.get("type") == "blob":
            files.add(path)
            parts = path.split("/")[:-1]
            for index in range(1, len(parts) + 1):
                directories.add("/".join(parts[:index]))
        elif item.get("type") == "tree":
            directories.add(path)
    return files, directories


def valid_paths(values: Iterable[object], known_files: set[str]) -> list[str]:
    seen: set[str] = set()
    output: list[str] = []
    for value in values:
        path = normalize_repo_path(value)
        if path and path in known_files and path not in seen:
            seen.add(path)
            output.append(path)
    return output


def looks_like_file_path(value: str) -> bool:
    path = normalize_repo_path(value.rstrip(".,:;)]}`\"'"))
    if not path:
        return False
    basename = path.rsplit("/", 1)[-1].lower()
    _, extension = os.path.splitext(basename)
    return (
        extension in FILE_LIKE_EXTENSIONS
        or basename in FILE_LIKE_BASENAMES
        or basename.startswith("readme.")
        or basename.startswith("dockerfile.")
    )


def explicit_path_mentions(text: str) -> list[str]:
    paths: list[str] = []
    seen: set[str] = set()
    for match in PATH_TOKEN.finditer(text or ""):
        path = normalize_repo_path(match.group(0).rstrip(".,:;)]}`\"'"))
        if path and looks_like_file_path(path) and path not in seen:
            seen.add(path)
            paths.append(path)
    return paths


def invalid_path_mentions(
    text: str,
    known_files: set[str],
    known_directories: set[str] | None = None,
) -> list[str]:
    known = known_files | (known_directories or set())
    return [path for path in explicit_path_mentions(text) if path not in known]


def is_secret_path(value: object) -> bool:
    path = normalize_repo_path(value).lower()
    if not path:
        return True
    basename = path.rsplit("/", 1)[-1]
    return (
        basename in SECRET_BASENAMES
        or basename.startswith(".env")
        or any(basename.endswith(suffix) for suffix in SECRET_SUFFIXES)
        or any(part in {".git", ".ssh"} for part in path.split("/"))
    )


def contains_private_key(text: str) -> bool:
    return "-----BEGIN PRIVATE KEY-----" in text or "-----BEGIN RSA PRIVATE KEY-----" in text


def redact_secret_values(text: str) -> str:
    return SECRET_ASSIGNMENT.sub(
        lambda match: f'{match.group(1)}{match.group(2)}[REDACTED]{match.group(4)}',
        text,
    )


def source_type(path: str) -> str:
    normalized = normalize_repo_path(path).lower()
    basename = normalized.rsplit("/", 1)[-1]
    parts = set(normalized.split("/"))
    if basename.startswith("readme") or "docs" in parts:
        return "documentation"
    if any(part in {"test", "tests", "__tests__", "spec"} for part in parts):
        return "test"
    if basename in {"package.json", "pyproject.toml", "requirements.txt", "cargo.toml", "go.mod"}:
        return "manifest"
    if "config" in basename or basename in {"dockerfile", "tsconfig.json", "pnpm-workspace.yaml"}:
        return "configuration"
    return "implementation"


def content_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()


def extract_symbols(text: str, limit: int = 12) -> list[str]:
    symbols: list[str] = []
    seen: set[str] = set()
    for pattern in SYMBOL_PATTERNS:
        for match in pattern.finditer(text or ""):
            symbol = match.group(1)
            if symbol not in seen:
                seen.add(symbol)
                symbols.append(symbol)
            if len(symbols) >= limit:
                return symbols
    return symbols


def extract_symbol_records(text: str, limit: int = 24) -> list[dict[str, str]]:
    """Extract bounded, lightweight symbol evidence without a compiler pipeline."""
    records: list[dict[str, str]] = []
    seen: set[str] = set()
    for kind, pattern in SYMBOL_RECORD_PATTERNS:
        for match in pattern.finditer(text or ""):
            name = match.group(1)
            if name in seen:
                continue
            seen.add(name)
            records.append(
                {
                    "name": name,
                    "kind": kind,
                    "line": (text or "").count("\n", 0, match.start()) + 1,
                }
            )
            if len(records) >= limit:
                return records
    return records
