"""Deterministic repository-wide structural index for Python and JS/TS.

The index records syntax and explicitly resolved structural relationships.  It
does not assign architectural roles, and it is exposed to Ask Wajeez only for
factual lookup and code-behavior evidence acquisition.
"""

from __future__ import annotations

import ast
import asyncio
from dataclasses import asdict, replace
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import tempfile
import time
import tomllib
from typing import Awaitable, Callable

from app.services.analysis_cache import BoundedCache, enabled, immutable_ref, pipeline_version
from app.services import index_cache_storage
from app.analyzers.evidence import normalize_repo_path
from app.analyzers.evidence_ir import (
    _declared_external_modules,
    _native_python_runtime_modules,
    _qualify_internal_call_endpoint,
)
from app.analyzers.evidence_ir_models import (
    EvidenceRelationship,
    EvidenceSymbol,
    make_relationship,
    stable_record_id,
)
from app.analyzers.evidence_semantics import validate_relationship_contract
from app.analyzers.javascript_evidence_extractor import (
    JS_EXTENSIONS,
    extract_javascript_evidence,
    extract_javascript_symbols,
)
from app.analyzers.python_evidence_extractor import (
    extract_python_evidence,
    extract_python_symbols,
)
from app.analyzers.parser_code_intelligence import parse_source
from app.analyzers.python_packages import build_python_package_model
from app.analyzers.python_relationships import extract_python_relationships, TYPED_KINDS, source_digest
from app.analyzers.query_modes import QueryContract, route_query
from app.analyzers.retrieval_grounding import requested_paths, requested_symbols
from app.services.github_service import (
    fetch_code_index_source_content,
    fetch_query_source_content,
    shared_file_content_client,
)


CODE_EXTENSIONS = frozenset({".py", *JS_EXTENSIONS})
ORIENTATION_NAMES = frozenset({
    "package.json", "pyproject.toml", "setup.cfg", "setup.py",
})
MAX_INDEX_FILE_BYTES = 16 * 1024 * 1024
MAX_INDEX_FETCH_CONCURRENCY = 32
MAX_INDEX_CACHE_ENTRIES = 12
MAX_QUERY_SLICE_CHARS = 16_000
INDEX_FORMAT_VERSION = "12A.2"

IndexFetcher = Callable[..., Awaitable[dict | None]]

_INDEX_CACHE = BoundedCache(max_bytes=64 * 1024 * 1024, max_entries=MAX_INDEX_CACHE_ENTRIES)


def _inventory_fingerprint(tree_files: list[dict]) -> str:
    digest = hashlib.sha256()
    for item in sorted(tree_files, key=lambda value: str(value.get("path") or "")):
        path = normalize_repo_path(item.get("path"))
        if not path or item.get("type") != "blob":
            continue
        digest.update(path.encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(item.get("sha") or item.get("size") or "").encode("ascii", "ignore"))
        digest.update(b"\n")
    return digest.hexdigest()


def _storage_key(repository: str, ref: str) -> str:
    return hashlib.sha256(f"{repository.casefold()}\0{ref}\0{pipeline_version()}".encode("utf-8")).hexdigest()


def _index_directory() -> Path:
    configured = os.getenv("WAJEEZ_CODE_INDEX_DIR", "").strip()
    return Path(configured) if configured else Path(tempfile.gettempdir()) / "wajeez-code-index-v16b"


def _index_path(repository: str, ref: str) -> Path:
    return _index_directory() / f"{_storage_key(repository, ref)}.json.gz"


def _persist_repository_code_index(index: dict) -> int:
    """Atomically persist compatible immutable structural metadata only."""
    repository = str(index.get("repository") or "")
    ref = str(index.get("ref") or "")
    if not enabled() or not repository or not immutable_ref(ref) or not index.get("complete"):
        return 0
    return index_cache_storage.save(_index_path(repository, ref), index)


def _load_persisted_repository_code_index(repository: str, ref: str) -> dict | None:
    if not enabled() or not immutable_ref(ref):
        return None
    try:
        loaded = index_cache_storage.load(_index_path(repository, ref))
    except Exception:
        return None
    if loaded is None:
        return None
    index, size = loaded
    if (
        index.get("version") != INDEX_FORMAT_VERSION
        or str(index.get("repository") or "").casefold() != repository.casefold()
        or str(index.get("ref") or "") != ref
        or not all(isinstance(index.get(name), list) for name in ("files", "symbols", "relationships"))
        or not isinstance(index.get("metrics"), dict)
        or not isinstance(index.get("lookups"), dict)
    ):
        return None
    index["metrics"]["persistent_size_bytes"] = size
    return index


def repository_code_index_descriptor(index: dict) -> dict:
    """Return the small client-safe handle used to reopen the server index."""
    return {
        "descriptor": True,
        "version": index.get("version"),
        "repository": index.get("repository"),
        "ref": index.get("ref"),
        "status": index.get("status"),
        "complete": index.get("complete"),
        "incomplete_reasons": list(index.get("incomplete_reasons") or []),
        "inventory_fingerprint": index.get("inventory_fingerprint"),
        "metrics": dict(index.get("metrics") or {}),
    }


def _content_sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _language(path: str) -> str:
    extension = os.path.splitext(path)[1].lower()
    if extension == ".py":
        return "python"
    if extension in {".ts", ".mts"}:
        return "typescript"
    if extension == ".tsx":
        return "tsx"
    if extension == ".jsx":
        return "jsx"
    if extension in {".js", ".mjs"}:
        return "javascript"
    return "text"


def _module_name(path: str) -> str:
    extension = os.path.splitext(path)[1].lower()
    stem = path[: -len(extension)] if extension else path
    if extension == ".py":
        if stem.endswith("/__init__"):
            stem = stem[: -len("/__init__")]
        return stem.replace("/", ".") or "__root__"
    return stem


def _leaf_symbol(value: str) -> str:
    return value.removeprefix("export ").rsplit(".", 1)[-1]


def _line_text(content: str, line: int) -> str:
    lines = content.splitlines()
    return lines[line - 1].strip() if 1 <= line <= len(lines) else ""


def _line_for_offset(content: str, offset: int) -> int:
    return content.count("\n", 0, max(0, offset)) + 1


def _record_symbol(
    symbol: EvidenceSymbol,
    content: str,
    lines: list[str] | None = None,
) -> dict:
    module = _module_name(symbol.file)
    leaf = _leaf_symbol(symbol.name)
    start_text = (
        lines[symbol.start_line - 1].strip()
        if lines is not None and 1 <= symbol.start_line <= len(lines)
        else _line_text(content, symbol.start_line)
    )
    exported = bool(
        re.match(r"\s*export\b", start_text)
        or symbol.file.endswith("/__init__.py") and not leaf.startswith("_")
    )
    return {
        "id": symbol.symbol_id,
        "name": leaf,
        "local_qualified_name": symbol.name,
        "qualified_name": f"{module}::{symbol.name}",
        "module": module,
        "kind": symbol.kind,
        "file_path": symbol.file,
        "line_start": symbol.start_line,
        "line_end": symbol.end_line,
        "exported": exported,
        "extraction_method": symbol.extraction_method,
    }


def _symbol_endpoint(
    symbols: dict[tuple[str, str], dict],
    file_path: str | None,
    symbol_name: str | None,
) -> dict | None:
    if not file_path or not symbol_name:
        return None
    clean = symbol_name.removeprefix("export ")
    direct = symbols.get((file_path, clean))
    if direct:
        return direct
    candidates = [
        record for (path, name), record in symbols.items()
        if path == file_path and (
            name.rsplit(".", 1)[-1] == clean.rsplit(".", 1)[-1]
            or record["name"] == clean.rsplit(".", 1)[-1]
        )
    ]
    return candidates[0] if len(candidates) == 1 else None


def _record_relationship(
    relationship: EvidenceRelationship,
    symbols: dict[tuple[str, str], dict],
) -> dict:
    validation = validate_relationship_contract(relationship)
    if (
        relationship.relationship_type == "re_exports"
        and relationship.evidence_type == "python_package_reexport"
        and relationship.target_file
        and relationship.target_symbol
    ):
        validation = type(validation)(
            state="semantically_verified",
            contract="module_reexport",
            reason="Python package initializer statically re-exports the resolved symbol.",
            high_confidence_allowed=True,
        )
    target = _symbol_endpoint(
        symbols, relationship.target_file, relationship.target_symbol
    )
    execution = bool(
        validation.state == "semantically_verified"
        and relationship.relationship_type not in {"imports", "re_exports", "exports", "inherits", "returns", "configures", "callback_boundary", "output", "writes_state", "dispatches", "inheritance_boundary"}
        and relationship.evidence_type not in {
            "import_statement", "from_import_statement", "es_import",
            "commonjs_require", "named_reexport", "wildcard_reexport",
            "bound_named_reexport",
        }
    )
    return {
        "id": relationship.evidence_id,
        "source_file": relationship.source_file,
        "source_symbol": relationship.source_symbol,
        "source_line_start": relationship.source_line,
        "source_line_end": relationship.source_line,
        "target_file": relationship.target_file,
        "target_symbol": relationship.target_symbol,
        "target_line_start": target.get("line_start") if target else None,
        "target_line_end": target.get("line_end") if target else None,
        "external_target": relationship.external_target,
        "relationship_type": relationship.relationship_type,
        "relationship_semantics": validation.contract,
        "semantic_state": validation.state,
        "semantic_reason": validation.reason,
        "evidence_type": relationship.evidence_type,
        "evidence_text": relationship.evidence_text,
        "extraction_method": relationship.extraction_method,
        "resolved": bool(
            validation.state == "semantically_verified"
            and (relationship.target_file or relationship.external_target)
        ),
        "execution": execution,
        "provenance": relationship.provenance,
        "source_digest": relationship.source_digest,
        "conditional": relationship.conditional,
        "condition": relationship.condition,
        "receiver_identity": relationship.receiver_identity,
    }


def _unresolved_python_relationships(path: str, content: str) -> list[dict]:
    """Retain dynamic/unresolved constructs instead of guessing endpoints."""
    try:
        tree = ast.parse(content)
    except (SyntaxError, ValueError):
        return []
    lines = content.splitlines()
    output: list[dict] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(
            node.func, (ast.Call, ast.Subscript, ast.Lambda)
        ):
            line = int(getattr(node, "lineno", 1) or 1)
            output.append({
                "id": stable_record_id(
                    "U", file=path, line=line, syntax=type(node.func).__name__
                ),
                "source_file": path,
                "source_symbol": None,
                "source_line_start": line,
                "source_line_end": line,
                "target_file": None,
                "target_symbol": None,
                "target_line_start": None,
                "target_line_end": None,
                "external_target": None,
                "relationship_type": "dynamic_call",
                "relationship_semantics": None,
                "semantic_state": "unresolved",
                "semantic_reason": "The callable expression is dynamic and has no statically proven endpoint.",
                "evidence_type": "dynamic_call_expression",
                "evidence_text": lines[line - 1].strip()[:240] if line <= len(lines) else "",
                "extraction_method": "python_ast",
                "resolved": False,
                "execution": False,
            })
    return output


def _unresolved_javascript_relationships(path: str, content: str) -> list[dict]:
    output: list[dict] = []
    patterns = (
        (re.compile(r"\b[A-Za-z_$][\w$]*\s*\[[^\]\n]+\]\s*\("), "computed_call"),
        (re.compile(r"\bimport\s*\((?!\s*['\"])[^)\n]+\)"), "dynamic_import"),
    )
    for pattern, evidence_type in patterns:
        for match in pattern.finditer(content):
            line = _line_for_offset(content, match.start())
            output.append({
                "id": stable_record_id(
                    "U", file=path, line=line, syntax=evidence_type
                ),
                "source_file": path,
                "source_symbol": None,
                "source_line_start": line,
                "source_line_end": line,
                "target_file": None,
                "target_symbol": None,
                "target_line_start": None,
                "target_line_end": None,
                "external_target": None,
                "relationship_type": "dynamic_call",
                "relationship_semantics": None,
                "semantic_state": "unresolved",
                "semantic_reason": "The computed JavaScript target is not statically provable.",
                "evidence_type": evidence_type,
                "evidence_text": _line_text(content, line)[:240],
                "extraction_method": "javascript_static",
                "resolved": False,
                "execution": False,
            })
    return output


def _python_reexports(path: str, content: str, known_paths: set[str], package_model=None) -> list[EvidenceRelationship]:
    if not path.endswith("/__init__.py"):
        return []
    try:
        tree = ast.parse(content)
    except (SyntaxError, ValueError):
        return []
    exported: set[str] = set()
    for node in tree.body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if not any(isinstance(target, ast.Name) and target.id == "__all__" for target in targets):
            continue
        value = node.value
        if isinstance(value, (ast.List, ast.Tuple, ast.Set)):
            exported.update(
                str(item.value) for item in value.elts
                if isinstance(item, ast.Constant) and isinstance(item.value, str)
            )
    extracted = extract_python_evidence(
        path=path, content=content, known_paths=known_paths, package_model=package_model
    )
    imports = [
        item for item in extracted.relationships
        if item.relationship_type == "imports" and item.target_file and item.target_symbol
    ]
    output: list[EvidenceRelationship] = []
    for item in imports:
        target = str(item.target_symbol or "")
        same_name_import = bool(re.search(
            rf"\bimport\s+{re.escape(target)}(?:\s+as\s+{re.escape(target)})?\b",
            item.evidence_text,
        ))
        if target not in exported and not same_name_import:
            continue
        output.append(make_relationship(
            source_file=path,
            source_symbol=f"export {target}",
            source_line=item.source_line,
            target_file=item.target_file,
            target_symbol=target,
            relationship_type="re_exports",
            evidence_type="python_package_reexport",
            extraction_method="python_ast",
            evidence_text=item.evidence_text,
        ))
    return output


def _manifest_records(path: str, content: str, known_paths: set[str]) -> tuple[list[dict], list[dict]]:
    """Return manifest-proven public/entry records with exact manifest lines."""
    entities: list[dict] = []
    relationships: list[dict] = []
    basename = path.rsplit("/", 1)[-1].lower()
    root = path.rsplit("/", 1)[0] if "/" in path else ""

    def manifest_line(needle: str) -> int:
        for number, line in enumerate(content.splitlines(), 1):
            if needle and needle in line:
                return number
        return 1

    def resolve(value: str) -> str | None:
        candidate = normalize_repo_path(posixpath.normpath(
            f"{root}/{value}" if root else value
        ))
        return candidate if candidate in known_paths else None

    try:
        if basename == "package.json":
            data = json.loads(content)
            for field in ("main", "module"):
                value = data.get(field)
                if not isinstance(value, str):
                    continue
                target = resolve(value)
                line = manifest_line(f'"{field}"')
                relationships.append(_manifest_relationship(
                    path, line, field, target, None, "runtime_entry",
                    "package_manifest_entry", _line_text(content, line),
                ))
            bin_value = data.get("bin")
            bins = ({data.get("name", "cli"): bin_value}
                    if isinstance(bin_value, str)
                    else bin_value if isinstance(bin_value, dict) else {})
            for command, value in bins.items():
                if not isinstance(value, str):
                    continue
                line = manifest_line(str(command))
                relationships.append(_manifest_relationship(
                    path, line, str(command), resolve(value), None, "cli_entry",
                    "package_manifest_bin", _line_text(content, line),
                ))
            exports = data.get("exports")
            if isinstance(exports, str):
                exports = {".": exports}
            if isinstance(exports, dict):
                for public_name, raw_target in exports.items():
                    values = [raw_target] if isinstance(raw_target, str) else (
                        [value for value in raw_target.values() if isinstance(value, str)]
                        if isinstance(raw_target, dict) else []
                    )
                    for value in values[:1]:
                        line = manifest_line(str(public_name))
                        relationships.append(_manifest_relationship(
                            path, line, str(public_name), resolve(value), None,
                            "public_export", "package_manifest_export",
                            _line_text(content, line),
                        ))
        elif basename == "pyproject.toml":
            data = tomllib.loads(content)
            project = data.get("project", {}) if isinstance(data, dict) else {}
            scripts = project.get("scripts", {}) if isinstance(project, dict) else {}
            for command, target in scripts.items():
                if not isinstance(target, str):
                    continue
                module, _, symbol = target.partition(":")
                candidates = (
                    f"{root}/{module.replace('.', '/')}.py" if root else f"{module.replace('.', '/')}.py",
                    f"{root}/{module.replace('.', '/')}/__init__.py" if root else f"{module.replace('.', '/')}/__init__.py",
                    f"src/{module.replace('.', '/')}.py",
                    f"src/{module.replace('.', '/')}/__init__.py",
                )
                target_file = next((normalize_repo_path(value) for value in candidates
                                    if normalize_repo_path(value) in known_paths), None)
                line = manifest_line(str(command))
                relationships.append(_manifest_relationship(
                    path, line, str(command), target_file, symbol or None,
                    "cli_entry", "pyproject_script", _line_text(content, line),
                ))
    except (json.JSONDecodeError, tomllib.TOMLDecodeError, TypeError, ValueError):
        pass
    return entities, relationships


def _manifest_relationship(
    source_file: str,
    line: int,
    source_symbol: str,
    target_file: str | None,
    target_symbol: str | None,
    relationship_type: str,
    evidence_type: str,
    evidence_text: str,
) -> dict:
    return {
        "id": stable_record_id(
            "M", source_file=source_file, line=line,
            source_symbol=source_symbol, target_file=target_file,
            target_symbol=target_symbol, relationship_type=relationship_type,
        ),
        "source_file": source_file,
        "source_symbol": source_symbol,
        "source_line_start": line,
        "source_line_end": line,
        "target_file": target_file,
        "target_symbol": target_symbol,
        "target_line_start": None,
        "target_line_end": None,
        "external_target": None,
        "relationship_type": relationship_type,
        "relationship_semantics": evidence_type,
        "semantic_state": "semantically_verified" if target_file else "unresolved",
        "semantic_reason": (
            "The manifest explicitly maps this entry to the resolved repository file."
            if target_file else "The manifest target did not resolve to an indexed repository file."
        ),
        "evidence_type": evidence_type,
        "evidence_text": evidence_text[:240],
        "extraction_method": "manifest_parse",
        "resolved": bool(target_file),
        "execution": relationship_type in {"cli_entry", "runtime_entry"} and bool(target_file),
    }


def _identity_record(path: str, content: str) -> dict | None:
    basename = path.rsplit("/", 1)[-1].lower()
    if not basename.startswith("readme") and basename not in ORIENTATION_NAMES:
        return None
    if basename == "package.json":
        try:
            description = str(json.loads(content).get("description") or "").strip()
        except (json.JSONDecodeError, TypeError, ValueError):
            description = ""
        if description:
            line = next((number for number, text in enumerate(content.splitlines(), 1)
                         if '"description"' in text), 1)
            return _identity_dict(path, line, description)
    if basename == "pyproject.toml":
        try:
            description = str(tomllib.loads(content).get("project", {}).get("description") or "").strip()
        except (tomllib.TOMLDecodeError, TypeError, ValueError):
            description = ""
        if description:
            line = next((number for number, text in enumerate(content.splitlines(), 1)
                         if re.match(r"\s*description\s*=", text)), 1)
            return _identity_dict(path, line, description)
    if basename.startswith("readme"):
        lines = content.splitlines()
        for line_number, raw in enumerate(lines[:120], 1):
            value = raw.strip().strip("#*=` ")
            if not value or value.startswith((".. ", "<", "[!", "http")):
                continue
            if set(value) <= {"-", "=", "~", "^"}:
                continue
            if len(value) >= 24 and any(marker in value.casefold() for marker in (
                " is ", " for ", "framework", "application", "tool", "library",
                "client", "server", "tracker", "platform", "package",
            )):
                return _identity_dict(path, line_number, value[:520])
    return None


def _identity_dict(path: str, line: int, excerpt: str) -> dict:
    return {
        "id": stable_record_id("I", path=path, line=line, excerpt=excerpt),
        "file_path": path,
        "line_start": line,
        "line_end": line,
        "excerpt": excerpt,
        "extraction_method": "manifest_parse" if not path.lower().startswith("readme") else "readme_content",
    }


def _is_candidate(path: str) -> bool:
    basename = path.rsplit("/", 1)[-1].lower()
    return os.path.splitext(path)[1].lower() in CODE_EXTENSIONS or (
        basename in ORIENTATION_NAMES or basename.startswith("readme")
    )


def build_repository_code_index_from_contents(
    raw_contents: list[dict],
    *,
    known_paths: set[str] | None = None,
    repository: str = "",
    ref: str = "",
    tree_files: list[dict] | None = None,
    build_started: float | None = None,
    incomplete_reasons: list[str] | None = None,
    lazy_relationships: bool = False,
) -> dict:
    """Build the deterministic index from complete, untruncated file bodies."""
    started = build_started if build_started is not None else time.perf_counter()
    reasons = list(incomplete_reasons or [])
    partial_paths = {normalize_repo_path(item.get("path")) for item in raw_contents
                     if item.get("structural_only") or item.get("source_complete") is False}
    if partial_paths:
        reasons.append("partial_source")
    content_by_path = {
        normalize_repo_path(item.get("path")): str(item.get("content") or "")
        for item in raw_contents
        if normalize_repo_path(item.get("path")) and item.get("content") is not None
        and normalize_repo_path(item.get("path")) not in partial_paths
    }
    normalized_known = {
        normalize_repo_path(path) for path in (known_paths or set())
        if normalize_repo_path(path)
    } | set(content_by_path) | (partial_paths - {""})
    package_model = build_python_package_model(normalized_known, raw_contents)
    external_modules = _declared_external_modules(raw_contents)
    native_modules = _native_python_runtime_modules(raw_contents)
    file_records: list[dict] = []
    raw_symbols: list[EvidenceSymbol] = []
    raw_relationships: list[EvidenceRelationship] = []
    unresolved: list[dict] = []
    identities: list[dict] = []
    manifest_relationships: list[dict] = []
    parser_by_path: dict[str, tuple[str, bool]] = {}

    tree_map = {
        normalize_repo_path(item.get("path")): item for item in (tree_files or [])
        if normalize_repo_path(item.get("path"))
    }
    for path in sorted(normalized_known):
        content = content_by_path.get(path)
        candidate = _is_candidate(path)
        indexed = content is not None and candidate
        reason = "indexed" if indexed else "not_acquired" if candidate else "unsupported_language"
        if path in partial_paths:
            reason = "partial_source"
        file_records.append({
            "id": stable_record_id("F", path=path),
            "path": path,
            "module": _module_name(path),
            "language": _language(path),
            "size_bytes": int((tree_map.get(path) or {}).get("size") or (
                len(content.encode("utf-8")) if content is not None else 0
            )),
            "line_start": 1 if content is not None else None,
            "line_end": max(1, len(content.splitlines())) if content is not None else None,
            "indexed": indexed,
            "status": reason,
        })
        if not indexed or content is None:
            continue
        identity = _identity_record(path, content)
        if identity:
            identities.append(identity)
        _, manifest = _manifest_records(path, content, normalized_known)
        manifest_relationships.extend(manifest)
        extension = os.path.splitext(path)[1].lower()
        if lazy_relationships and extension in CODE_EXTENSIONS:
            parsed = parse_source(
                path=path,
                content=content,
                known_paths=normalized_known,
                package_model=package_model,
            )
            raw_symbols.extend(parsed.symbols)
            raw_relationships.extend(parsed.module_relationships)
            parser_by_path[path] = (parsed.parser, parsed.has_errors)
        elif extension == ".py":
            extraction = (
                None
                if lazy_relationships
                else extract_python_evidence(
                    path=path,
                    content=content,
                    known_paths=normalized_known,
                    external_modules=external_modules,
                    native_runtime_modules=native_modules,
                    package_model=package_model,
                )
            )
            raw_symbols.extend(
                extract_python_symbols(path=path, content=content)
                if lazy_relationships else extraction.symbols
            )
            raw_relationships.extend(_python_reexports(path, content, normalized_known, package_model))
            if not lazy_relationships:
                unresolved.extend(_unresolved_python_relationships(path, content))
        elif extension in JS_EXTENSIONS:
            if lazy_relationships:
                raw_symbols.extend(extract_javascript_symbols(path=path, content=content))
                if re.search(r"(?m)^\s*export\s+(?:\*|\{)", content):
                    export_extraction = extract_javascript_evidence(
                        path=path,
                        content=content,
                        known_paths=normalized_known,
                        external_modules=external_modules,
                    )
                    raw_relationships.extend(
                        item for item in export_extraction.relationships
                        if item.relationship_type == "re_exports"
                    )
            else:
                extraction = extract_javascript_evidence(
                    path=path,
                    content=content,
                    known_paths=normalized_known,
                    external_modules=external_modules,
                )
                raw_symbols.extend(extraction.symbols)
                raw_relationships.extend(extraction.relationships)
                unresolved.extend(_unresolved_javascript_relationships(path, content))
        else:
            continue
        if extension == ".py" and not lazy_relationships:
            raw_relationships.extend(extraction.relationships)

    raw_relationships.extend(extract_python_relationships(raw_contents, normalized_known))
    unique_symbols = {
        (item.file, item.name, item.kind, item.start_line): item
        for item in raw_symbols
    }
    ordered_symbols = sorted(
        unique_symbols.values(),
        key=lambda item: (item.file, item.start_line, item.end_line, item.name),
    )
    symbol_records: list[dict] = []
    current_symbol_path = ""
    current_symbol_content = ""
    current_symbol_lines: list[str] = []
    for item in ordered_symbols:
        if item.file != current_symbol_path:
            current_symbol_path = item.file
            current_symbol_content = content_by_path.get(item.file, "")
            current_symbol_lines = current_symbol_content.splitlines()
        symbol_records.append(
            _record_symbol(item, current_symbol_content, current_symbol_lines)
        )
    endpoint_map = {
        (item["file_path"], item["local_qualified_name"]): item
        for item in symbol_records
    }
    endpoints = {
        (item.file, item.name.removeprefix("export ")) for item in ordered_symbols
    }
    relationship_records: list[dict] = []
    for relationship in raw_relationships:
        qualified = _qualify_internal_call_endpoint(relationship, endpoints)
        relationship_records.append(_record_relationship(qualified, endpoint_map))
    relationship_records.extend(manifest_relationships)
    relationship_records.extend(unresolved)
    unique_relationships = {
        str(item["id"]): item for item in relationship_records
    }
    relationship_records = sorted(
        unique_relationships.values(),
        key=lambda item: (
            item["source_file"], item["source_line_start"],
            item["relationship_type"], item.get("target_file") or "",
            item.get("target_symbol") or "",
        ),
    )

    by_name: dict[str, list[str]] = {}
    by_qualified: dict[str, str] = {}
    for item in symbol_records:
        by_name.setdefault(item["name"].casefold(), []).append(item["id"])
        by_name.setdefault(item["local_qualified_name"].casefold(), []).append(item["id"])
        by_qualified[item["qualified_name"].casefold()] = item["id"]
    for item in file_records:
        parser = parser_by_path.get(item["path"])
        if parser:
            item["parser"] = parser[0]
            item["parse_status"] = "parsed_with_errors" if parser[1] else "parsed"

    inventory_fingerprint = _inventory_fingerprint(tree_files or [
        {"path": path, "type": "blob", "size": len(content.encode("utf-8"))}
        for path, content in content_by_path.items()
    ])
    index = {
        "version": INDEX_FORMAT_VERSION if lazy_relationships else "11A.1",
        "relationship_resolution": "question_time" if lazy_relationships else "eager",
        "repository": repository,
        "ref": ref,
        "inventory_fingerprint": inventory_fingerprint,
        "status": "partial" if reasons else "complete",
        "complete": not reasons,
        "incomplete_reasons": sorted(set(reasons)),
        "files": file_records,
        "symbols": symbol_records,
        "relationships": relationship_records,
        "source_provenance": {path: {"sha256": source_digest(content), "line_count": len(content.splitlines())}
                              for path, content in content_by_path.items()},
        "repository_identity": sorted(
            identities,
            key=lambda item: (
                0 if item["file_path"].lower().startswith("readme") else 1,
                item["file_path"], item["line_start"],
            ),
        ),
        "lookups": {
            "by_name": {key: sorted(set(value)) for key, value in sorted(by_name.items())},
            "by_qualified_name": dict(sorted(by_qualified.items())),
        },
        "metrics": {
            "tree_files": len(normalized_known),
            "candidate_files": sum(1 for path in normalized_known if _is_candidate(path)),
            "indexed_files": sum(1 for item in file_records if item["indexed"]),
            "relevant_source_coverage": (
                sum(1 for item in file_records if item["indexed"])
                / max(1, sum(1 for path in normalized_known if _is_candidate(path)))
            ),
            "parser_error_files": sum(1 for _, failed in parser_by_path.values() if failed),
            "indexed_source_bytes": sum(
                len(content.encode("utf-8")) for path, content in content_by_path.items()
                if os.path.splitext(path)[1].lower() in CODE_EXTENSIONS
            ),
            "symbols": len(symbol_records),
            "relationships": len(relationship_records),
            "resolved_relationships": sum(1 for item in relationship_records if item["resolved"]),
            "unresolved_relationships": sum(1 for item in relationship_records if not item["resolved"]),
            "build_time_ms": int((time.perf_counter() - started) * 1000),
        },
    }
    index["metrics"]["index_size_bytes"] = len(
        json.dumps(index, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    return index


async def build_repository_code_index(
    *,
    owner: str,
    repo: str,
    ref: str,
    raw_tree: list[dict],
    preloaded_contents: list[dict] | None = None,
    fetcher: IndexFetcher | None = None,
    tree_truncated: bool = False,
) -> dict:
    """Parse every supported source file into a compact declaration catalog."""
    started = time.perf_counter()
    fetcher = fetcher or fetch_code_index_source_content
    repository = f"{owner}/{repo}" if owner and repo else ""
    tree_files = [item for item in raw_tree if item.get("type") == "blob"]
    fingerprint = _inventory_fingerprint(tree_files)
    persisted = _load_persisted_repository_code_index(repository, ref)
    if (
        persisted is not None
        and persisted.get("inventory_fingerprint") == fingerprint
        and persisted.get("complete") is True
        and not persisted.get("incomplete_reasons")
        and not tree_truncated
    ):
        metrics = persisted.setdefault("metrics", {})
        metrics["cache_hit"] = True
        metrics["load_time_ms"] = round((time.perf_counter() - started) * 1000, 3)
        metrics["build_time_ms"] = 0
        register_repository_code_index(persisted)
        return persisted
    known_paths = {
        normalize_repo_path(item.get("path")) for item in tree_files
        if normalize_repo_path(item.get("path"))
    }
    candidates = [
        item for item in tree_files
        if _is_candidate(normalize_repo_path(item.get("path")))
    ]
    reasons: list[str] = ["repository_tree_truncated"] if tree_truncated else []
    preloaded = {
        normalize_repo_path(item.get("path")): item
        for item in (preloaded_contents or [])
        if normalize_repo_path(item.get("path")) and item.get("content") is not None and not item.get("structural_only")
    }
    acquired: list[dict] = [
        {"path": path, "content": str(item.get("content") or "")}
        for path, item in preloaded.items() if _is_candidate(path)
    ]
    acquired_paths = {item["path"] for item in acquired}
    semaphore = asyncio.Semaphore(MAX_INDEX_FETCH_CONCURRENCY)

    async def fetch_one(item: dict) -> None:
        path = normalize_repo_path(item.get("path"))
        size = int(item.get("size") or 0)
        if not path or path in acquired_paths:
            return
        if size > MAX_INDEX_FILE_BYTES:
            reasons.append(f"oversized:{path}")
            return
        async with semaphore:
            result = await fetcher(
                owner, repo, ref, path,
                max_size=min(MAX_INDEX_FILE_BYTES, size + 1 if size else MAX_INDEX_FILE_BYTES),
            )
        if not result or result.get("ok") is False:
            reasons.append(f"unreadable:{path}")
            return
        content = str(result.get("content") or "")
        acquired.append({"path": path, "content": content})
        acquired_paths.add(path)

    async with shared_file_content_client():
        await asyncio.gather(*(fetch_one(item) for item in candidates))
    index = build_repository_code_index_from_contents(
        acquired,
        known_paths=known_paths,
        repository=repository,
        ref=ref,
        tree_files=tree_files,
        build_started=started,
        incomplete_reasons=reasons,
        lazy_relationships=True,
    )
    index["metrics"]["cache_hit"] = False
    try:
        index["metrics"]["persistent_size_bytes"] = _persist_repository_code_index(index)
    except Exception:
        index["metrics"]["persistent_size_bytes"] = 0
        index["metrics"]["persistence_status"] = "unavailable"
    register_repository_code_index(index)
    return index


def register_repository_code_index(index: dict) -> None:
    if index.get("descriptor") is True or not isinstance(index.get("files"), list):
        return
    repository = str(index.get("repository") or "").casefold()
    ref = str(index.get("ref") or "")
    if not repository or not immutable_ref(ref):
        return
    # Handles remain usable during this process even with optimization disabled.
    # Complete-only disk reuse is separately enforced during analysis builds.
    try:
        _INDEX_CACHE.put(('code_index', repository, ref, pipeline_version()), index)
    except Exception:
        pass


def cached_repository_code_index(repository: str, ref: str = "") -> dict | None:
    # Never guess the latest repository entry for a missing/mutable revision.
    if not immutable_ref(ref):
        return None
    try:
        index = _INDEX_CACHE.get(('code_index', repository.casefold(), ref, pipeline_version()))
    except Exception:
        index = None
    if index is None:
        index = _load_persisted_repository_code_index(repository, ref)
        if index is not None:
            register_repository_code_index(index)
    return index


def repository_code_index_paths(index: dict) -> set[str]:
    return {
        normalize_repo_path(item.get("path")) for item in index.get("files") or []
        if isinstance(item, dict) and normalize_repo_path(item.get("path"))
    }


def permitted_repository_code_index_paths(
    index: dict,
    context: dict,
    *,
    verified_boundary_paths: set[str] | None = None,
) -> set[str]:
    """Apply selected-surface isolation without professional-model narrowing."""
    paths = repository_code_index_paths(index)
    selection = context.get("surface_selection") or {}
    if not isinstance(selection, dict):
        return paths
    mode = str(selection.get("analysis_mode") or "automatic")
    selected_id = str(selection.get("selected_surface_id") or "")
    if mode == "surface_selection_required" and not selected_id:
        return {
            path for path in paths
            if "/" not in path and (
                path.lower().startswith("readme")
                or path.rsplit("/", 1)[-1].lower() in ORIENTATION_NAMES
            )
        }
    if not selected_id:
        return paths
    selected_root = ""
    competing_roots: set[str] = set()
    for candidate in selection.get("candidate_surfaces") or []:
        if not isinstance(candidate, dict):
            continue
        root = normalize_repo_path(candidate.get("root"))
        if str(candidate.get("surface_id") or "") == selected_id:
            selected_root = root
        elif root:
            competing_roots.add(root)
    if selected_root:
        allowed = {
            path for path in paths
            if path == selected_root or path.startswith(f"{selected_root}/")
        }
    else:
        allowed = {
            path for path in paths
            if not any(path == root or path.startswith(f"{root}/") for root in competing_roots)
        }
    allowed.update(path for path in (verified_boundary_paths or set()) if path in paths)
    return allowed


def _select_symbol_records(
    index: dict,
    question: str,
    permitted_paths: set[str],
    query_mode: str,
    query_contract: QueryContract | None = None,
) -> tuple[list[dict], str]:
    contract = query_contract or route_query(question, permitted_paths)
    symbols = (
        [contract.requested_symbol]
        if contract.requested_symbol else requested_symbols(question)
    )
    if not symbols:
        return [], "no_symbol_requested"
    mentioned_paths = (
        [contract.explicit_owner_file]
        if contract.explicit_owner_file in permitted_paths else []
    ) or requested_paths(question, permitted_paths)
    lowered_question = question.casefold()

    def path_is_excluded(path: str) -> bool:
        positions = [
            match.start()
            for match in re.finditer(re.escape(path.casefold()), lowered_question)
        ]
        if not positions:
            return False
        negative_markers = (
            "excluding", "exclude", "do not select", "don't select", "not the",
            "rather than", "instead of", "away from", "بعيداً عن", "بعيدا عن",
            "لا تختار", "ليس في", "بدلاً من", "بدلا من",
        )
        return all(
            any(
                marker in lowered_question[max(0, position - 96):position]
                for marker in negative_markers
            )
            for position in positions
        )

    excluded_paths = {
        normalize_repo_path(path)
        for path in contract.excluded_paths
        if normalize_repo_path(path) in permitted_paths
    }
    excluded_paths.update(
        path for path in mentioned_paths if path_is_excluded(path)
    )
    paths = [path for path in mentioned_paths if path not in excluded_paths]
    requested = [value.casefold().replace("::", ".") for value in symbols]
    prefer_implementation = (
        contract.resolution_target == "concrete_implementation"
        or query_mode == "code_behavior"
        or any(
        marker in lowered_question
        for marker in (
            "concrete implementation", "actual implementation",
            "excluding its overload", "excluding overload", "implementation body",
            "implementation file", "التنفيذ الفعلي", "التنفيذ الحقيقي",
            "بعيداً عن تعريفات overload", "بعيدا عن تعريفات overload",
        )
        )
    )
    records = [
        item for item in index.get("symbols") or []
        if isinstance(item, dict) and item.get("file_path") in permitted_paths
    ]
    if excluded_paths:
        records = [item for item in records if item.get("file_path") not in excluded_paths]
    if contract.excluded_symbols:
        excluded_symbols = {
            value.casefold().replace("/", ".").replace("::", ".")
            for value in contract.excluded_symbols
        }
        records = [
            item for item in records
            if not any(
                name in excluded_symbols
                or any(name.endswith(f".{value}") for value in excluded_symbols)
                for name in {
                    str(item.get("name") or "").casefold(),
                    str(item.get("local_qualified_name") or "").casefold().replace("::", "."),
                    str(item.get("qualified_name") or "").casefold().replace("/", ".").replace("::", "."),
                }
            )
        ]
    if paths:
        records = [item for item in records if item.get("file_path") in paths]
    elif contract.explicit_owner_module:
        owner_aliases = {
            contract.explicit_owner_module.casefold(),
            contract.explicit_owner_module.casefold().replace("/", "."),
        }
        owned = [
            item for item in records
            if str(item.get("module") or "").casefold().replace("/", ".")
            in owner_aliases
        ]
        records = owned
    elif contract.explicit_owner_package:
        package = contract.explicit_owner_package.casefold().rstrip("/.")
        owned = [
            item for item in records
            if str(item.get("file_path") or "").casefold() == package
            or str(item.get("file_path") or "").casefold().startswith(f"{package}/")
            or str(item.get("module") or "").casefold() == package
            or str(item.get("module") or "").casefold().startswith(f"{package}.")
        ]
        records = owned

    ranked: list[tuple[tuple[int, int, int, int, int, str, int], dict, str]] = []
    for item in records:
        raw_leaf = str(item.get("name") or "")
        raw_local = str(item.get("local_qualified_name") or "")
        raw_qualified = str(item.get("qualified_name") or "").replace("/", ".").replace("::", ".")
        leaf = str(item.get("name") or "").casefold()
        local = str(item.get("local_qualified_name") or "").casefold()
        qualified = (
            str(item.get("qualified_name") or "").casefold()
            .replace("/", ".").replace("::", ".")
        )
        qualities: list[tuple[int, str]] = []
        for original, value in zip(symbols, requested):
            if original in {raw_local, raw_qualified}:
                qualities.append((0, value))
            elif raw_qualified.endswith(f".{original}") or raw_local.endswith(f".{original}"):
                qualities.append((1, value))
            elif value in {local, qualified}:
                qualities.append((2, value))
            elif qualified.endswith(f".{value}") or local.endswith(f".{value}"):
                qualities.append((3, value))
            elif "." not in value and raw_leaf == original:
                qualities.append((4, value))
            elif "." not in value and leaf == value:
                qualities.append((5, value))
        if not qualities:
            continue
        quality, matched_request = min(qualities)
        overload = str(item.get("kind") or "").endswith("_overload")
        module = str(item.get("module") or "").casefold()
        owner_rank = 0 if module and (
            f"`{module}`" in lowered_question
            or re.search(rf"(?<![\w.]){re.escape(module)}(?![\w.])", lowered_question)
        ) else 1
        implementation_rank = (
            1 if prefer_implementation and overload
            else 0 if prefer_implementation
            else 0 if overload
            else 1
        )
        rank = (
            quality,
            0 if paths else 1,
            owner_rank,
            implementation_rank,
            0 if local == requested[0] else 1,
            str(item.get("file_path") or ""),
            int(item.get("line_start") or 0),
        )
        ranked.append((rank, item, matched_request))
    if not ranked:
        return [], "exact_symbol_missing"
    ranked.sort(key=lambda value: value[0])
    best_rank = ranked[0][0][:5]
    best = [(item, matched) for rank, item, matched in ranked if rank[:5] == best_rank]
    # An unqualified duplicate without a requested path/owner is deliberately
    # ambiguous. Exact lookup never guesses by path ordering.
    distinct = {(item["file_path"], item["local_qualified_name"]) for item, _ in best}
    if len(distinct) > 1:
        return [], "ambiguous_symbol"
    selected, matched = best[0]
    return [{**selected, "_requested_symbol": next(
        (value for value in symbols if value.casefold().replace("::", ".") == matched),
        symbols[0],
    )}], "matched"


def _select_reexport_records(
    index: dict,
    question: str,
    permitted_paths: set[str],
    query_contract: QueryContract | None = None,
) -> tuple[list[dict], str]:
    """Resolve a uniquely owned named/wildcard re-export chain."""
    contract = query_contract or route_query(question, permitted_paths)
    if contract.export_intent != "reexport_endpoint":
        return [], "no_reexport_requested"
    symbols = (
        [contract.requested_symbol]
        if contract.requested_symbol else requested_symbols(question)
    )
    if len(symbols) != 1:
        return [], "no_reexport_requested"
    requested = symbols[0].casefold().rsplit(".", 1)[-1]
    requested_path_list = (
        [contract.explicit_owner_file]
        if contract.explicit_owner_file in permitted_paths else []
    ) or requested_paths(question, permitted_paths)
    excluded_paths = {
        normalize_repo_path(path) for path in contract.excluded_paths if path
    }
    requested_path_list = [
        path for path in requested_path_list if path not in excluded_paths
    ]
    relations = [
        item for item in index.get("relationships") or []
        if isinstance(item, dict)
        and item.get("relationship_type") == "re_exports"
        and item.get("semantic_state") == "semantically_verified"
        and item.get("source_file") in permitted_paths
        and item.get("target_file") in permitted_paths
        and item.get("source_file") not in excluded_paths
        and item.get("target_file") not in excluded_paths
    ]

    def exported_name(item: dict) -> str:
        return str(item.get("source_symbol") or "").removeprefix("export ").casefold()

    starts = requested_path_list or sorted({str(item["source_file"]) for item in relations})
    chains: list[list[dict]] = []
    for start in starts:
        frontier: list[tuple[str, str, list[dict]]] = [(start, requested, [])]
        seen: set[tuple[str, str]] = set()
        while frontier:
            source, wanted, chain = frontier.pop(0)
            if (source, wanted) in seen or len(chain) >= 8:
                continue
            seen.add((source, wanted))
            named_outgoing = [
                item for item in relations
                if item.get("source_file") == source
                and (
                    exported_name(item) == wanted
                    or str(item.get("target_symbol") or "").casefold() == wanted
                )
            ]
            outgoing = named_outgoing or [
                item for item in relations
                if item.get("source_file") == source
                and (
                    exported_name(item) == "*"
                    or str(item.get("target_symbol") or "").casefold() == "*"
                )
            ]
            for item in outgoing:
                next_chain = [*chain, item]
                chains.append(next_chain)
                target = str(item.get("target_file") or "")
                target_symbol = str(item.get("target_symbol") or wanted).casefold()
                if target:
                    frontier.append((target, wanted if target_symbol == "*" else target_symbol, next_chain))
    if not chains:
        return [], "reexport_missing"
    symbol_records = [
        item for item in index.get("symbols") or []
        if isinstance(item, dict) and item.get("file_path") in permitted_paths
    ]

    def reaches_definition(chain: list[dict]) -> bool:
        last = chain[-1]
        target_file = str(last.get("target_file") or "")
        target_symbol = str(last.get("target_symbol") or requested).casefold()
        if target_symbol == "*":
            target_symbol = requested
        return any(
            item.get("file_path") == target_file
            and (
                str(item.get("name") or "").casefold() == target_symbol
                or str(item.get("local_qualified_name") or "").casefold() == target_symbol
            )
            for item in symbol_records
        )

    completed = [chain for chain in chains if reaches_definition(chain)]
    pool = completed or chains
    pool.sort(key=lambda chain: (
        -len(chain),
        chain[0]["source_file"],
        chain[0]["source_line_start"],
        chain[-1].get("target_file") or "",
    ))
    selected_length = len(pool[0])
    candidates = [chain for chain in pool if len(chain) == selected_length]
    ownership = {
        (chain[0]["source_file"], chain[0]["source_line_start"], chain[-1].get("target_file"))
        for chain in candidates
    }
    if len(ownership) != 1:
        return [], "ambiguous_reexport"
    return candidates[0], "matched_reexport"


def _numbered_slice(content: str, line_start: int, line_end: int) -> str:
    lines = content.splitlines()
    start = max(1, line_start)
    end = min(len(lines), max(start, line_end))
    numbered = "\n".join(f"{number}: {lines[number - 1]}" for number in range(start, end + 1))
    return numbered[:MAX_QUERY_SLICE_CHARS]


def _question_time_relationships(
    *,
    path: str,
    content: str,
    index: dict,
) -> list[dict]:
    """Resolve relationships only for the concrete implementation being read."""
    known_paths = repository_code_index_paths(index)
    extension = os.path.splitext(path)[1].lower()
    if extension == ".py":
        extraction = extract_python_evidence(
            path=path,
            content=content,
            known_paths=known_paths,
            external_modules=set(),
            native_runtime_modules={},
        )
    elif extension in JS_EXTENSIONS:
        extraction = extract_javascript_evidence(
            path=path,
            content=content,
            known_paths=known_paths,
            external_modules=set(),
        )
    else:
        return []
    endpoint_map = {
        (item["file_path"], item["local_qualified_name"]): item
        for item in index.get("symbols") or []
        if isinstance(item, dict)
    }
    endpoints = set(endpoint_map)
    return [
        _record_relationship(
            _qualify_internal_call_endpoint(relationship, endpoints), endpoint_map
        )
        for relationship in extraction.relationships
    ]


async def acquire_repository_code_index_evidence(
    *,
    owner: str,
    repo: str,
    ref: str,
    question: str,
    query_mode: str,
    index: dict,
    permitted_paths: set[str],
    fetcher: IndexFetcher | None = None,
    query_contract: QueryContract | None = None,
) -> dict:
    """Project exact index records into licensed question-time evidence."""
    started = time.perf_counter()
    fetcher = fetcher or fetch_query_source_content
    contract = query_contract or route_query(question, permitted_paths)
    requested_symbol = contract.requested_symbol
    if query_mode not in {"factual_lookup", "code_behavior"}:
        return {"status": "mode_not_allowed", "chunks": [], "known_paths": [], "metrics": {}}
    chunks: list[dict] = []
    files_read: dict[str, int] = {}
    if query_mode == "factual_lookup" and not requested_symbol:
        lowered = question.casefold()
        if any(marker in lowered for marker in (
            "repository", "project", "product", "purpose", "tool",
            "المستودع", "المشروع", "الغرض",
        )):
            identities = [
                item for item in index.get("repository_identity") or []
                if item.get("file_path") in permitted_paths
            ]
            if identities:
                item = identities[0]
                chunks.append({
                    "file_path": item["file_path"],
                    "chunk_index": int(item["line_start"]),
                    "score": 0.995,
                    "original_score": 0.995,
                    "text": item["excerpt"],
                    "evidence_excerpt": item["excerpt"],
                    "line_start": item["line_start"],
                    "line_end": item["line_end"],
                    "source_type": "repository_identity",
                    "structured_evidence": True,
                    "semantic_state": "semantically_verified",
                    "evidence_direct": True,
                    "repository_code_index": True,
                    "content_sha256": _content_sha(item["excerpt"]),
                })

    symbol_records, match_status = _select_symbol_records(
        index, question, permitted_paths, query_mode, contract
    )
    reexport_records: list[dict] = []
    if query_mode == "factual_lookup":
        reexport_records, reexport_status = _select_reexport_records(
            index, question, permitted_paths, contract
        )
        if not symbol_records and reexport_records:
            match_status = reexport_status
    path_matches = requested_paths(question, permitted_paths)
    if (
        query_mode == "factual_lookup"
        and not requested_symbol
        and not symbol_records
        and path_matches
    ):
        path = path_matches[0]
        chunks.append({
            "file_path": path,
            "chunk_index": 1,
            "score": 0.995,
            "original_score": 0.995,
            "text": f"Verified repository file: {path}",
            "line_start": 1,
            "line_end": 1,
            "source_type": "verified_file",
            "structured_evidence": True,
            "semantic_state": "semantically_verified",
            "evidence_direct": True,
            "exact_path_match": True,
            "repository_code_index": True,
            "content_sha256": _content_sha(f"file:{path}"),
        })

    if reexport_records and requested_symbol:
        endpoint_path = str(reexport_records[-1].get("target_file") or "")
        endpoint_name = str(
            reexport_records[-1].get("target_symbol") or requested_symbol
        )
        if endpoint_name == "*":
            endpoint_name = requested_symbol
        endpoint_leaf = endpoint_name.rsplit(".", 1)[-1]
        endpoint_candidates = [
            item for item in index.get("symbols") or []
            if isinstance(item, dict)
            and item.get("file_path") == endpoint_path
            and (
                str(item.get("local_qualified_name") or "") == endpoint_name
                or str(item.get("name") or "") == endpoint_leaf
            )
        ]
        concrete = [
            item for item in endpoint_candidates
            if not str(item.get("kind") or "").endswith("_overload")
        ]
        endpoint_pool = concrete or endpoint_candidates
        endpoint_pool.sort(key=lambda item: (
            0 if str(item.get("local_qualified_name") or "") == endpoint_name else 1,
            int(item.get("line_start") or 0),
            str(item.get("id") or ""),
        ))
        if endpoint_pool:
            endpoint = {
                **endpoint_pool[0],
                "_requested_symbol": requested_symbol,
            }
            if endpoint.get("id") not in {item.get("id") for item in symbol_records}:
                symbol_records.append(endpoint)

    for record in symbol_records:
        path = str(record["file_path"])
        requested_symbol = str(record.get("_requested_symbol") or record["local_qualified_name"])
        behavior_binding = {
            "behavior_binding_id": str(record["id"]),
            "behavior_owner_path": path,
            "behavior_owner_symbol": str(record["local_qualified_name"]),
        } if query_mode == "code_behavior" else {}
        definition_text = (
            f"Verified {record['kind']} definition {record['local_qualified_name']} "
            f"in {path} at lines {record['line_start']}-{record['line_end']}."
        )
        if query_mode == "factual_lookup":
            chunks.append({
                "file_path": path,
                "chunk_index": int(record["line_start"]),
                "score": 0.999,
                "original_score": 0.999,
                "text": definition_text,
                "evidence_excerpt": definition_text,
                "symbol": record["local_qualified_name"],
                "matched_symbol": requested_symbol,
                "qualified_symbol": record["qualified_name"],
                "symbols": [record["name"], record["local_qualified_name"]],
                "symbol_lines": {record["name"]: record["line_start"], record["local_qualified_name"]: record["line_start"]},
                "line_start": record["line_start"],
                "line_end": record["line_end"],
                "source_type": "verified_symbol",
                "structured_evidence": True,
                "semantic_state": "semantically_verified",
                "evidence_direct": True,
                "exact_symbol_match": True,
                "on_demand_verified": True,
                "repository_code_index": True,
                "content_sha256": _content_sha(f"{record['id']}:{definition_text}"),
            })
            continue
        result = await fetcher(
            owner, repo, ref, path, max_size=MAX_INDEX_FILE_BYTES
        )
        if not result or result.get("ok") is False:
            match_status = "source_fetch_failed"
            continue
        content = str(result.get("content") or "")
        files_read[path] = len(content.encode("utf-8"))
        relationship_pool = list(index.get("relationships") or [])
        if index.get("relationship_resolution") == "question_time":
            relationship_pool.extend(_question_time_relationships(
                path=path, content=content, index=index
            ))
        slice_text = _numbered_slice(
            content, int(record["line_start"]), int(record["line_end"])
        )
        if not slice_text:
            match_status = "source_slice_missing"
            continue
        chunks.append({
            **behavior_binding,
            "behavior_primary": True,
            "file_path": path,
            "chunk_index": int(record["line_start"]),
            "score": 0.999,
            "original_score": 0.999,
            "text": slice_text,
            "evidence_excerpt": slice_text,
            "symbol": record["local_qualified_name"],
            "matched_symbol": requested_symbol,
            "qualified_symbol": record["qualified_name"],
            "symbols": [record["name"], record["local_qualified_name"]],
            "symbol_lines": {record["name"]: record["line_start"], record["local_qualified_name"]: record["line_start"]},
            "line_start": record["line_start"],
            "line_end": record["line_end"],
            "source_type": "licensed_source_slice",
            "structured_evidence": True,
            "semantic_state": "semantically_verified",
            "evidence_direct": True,
            "exact_symbol_match": True,
            "on_demand_verified": True,
            "repository_code_index": True,
            "content_sha256": _content_sha(f"{record['id']}:{slice_text}"),
        })
        owner_name = str(record.get("local_qualified_name") or "").split(".", 1)[0]
        if owner_name and owner_name != record.get("local_qualified_name"):
            owner_record = next((
                item for item in index.get("symbols") or []
                if isinstance(item, dict)
                and item.get("file_path") == path
                and item.get("local_qualified_name") == owner_name
                and item.get("kind") == "class"
            ), None)
            if owner_record:
                owner_text = (
                    f"Verified class definition {owner_name} in {path} "
                    f"at line {owner_record['line_start']}."
                )
                chunks.append({
                    **behavior_binding,
                    "file_path": path,
                    "chunk_index": int(owner_record["line_start"]),
                    "score": 0.997,
                    "original_score": 0.997,
                    "text": owner_text,
                    "evidence_excerpt": owner_text,
                    "symbol": owner_name,
                    "matched_symbol": owner_name,
                    "qualified_symbol": owner_record["qualified_name"],
                    "symbols": [owner_name],
                    "symbol_lines": {owner_name: owner_record["line_start"]},
                    "line_start": owner_record["line_start"],
                    "line_end": owner_record["line_start"],
                    "source_type": "verified_symbol",
                    "structured_evidence": True,
                    "semantic_state": "semantically_verified",
                    "evidence_direct": True,
                    "exact_symbol_match": True,
                    "on_demand_verified": True,
                    "repository_code_index": True,
                    "content_sha256": _content_sha(f"{owner_record['id']}:{owner_text}"),
                })
        neighbor_records = [
            item for item in relationship_pool
            if isinstance(item, dict)
            and item.get("semantic_state") == "semantically_verified"
            and item.get("relationship_type") not in {"imports", "re_exports"}
            and item.get("source_file") in permitted_paths
            and item.get("target_file") in permitted_paths | {None}
            and (
                item.get("source_file") == path
                and item.get("source_symbol") in {
                    record["name"], record["local_qualified_name"]
                }
                or item.get("target_file") == path
                and item.get("target_symbol") in {
                    record["name"], record["local_qualified_name"]
                }
            )
        ]
        neighbor_records.sort(key=lambda item: (
            0 if item.get("source_file") == path and item.get("source_symbol") in {
                record["name"], record["local_qualified_name"]
            } else 1,
            int(item.get("source_line_start") or 0),
            str(item.get("target_file") or ""),
        ))
        neighbor_symbols: list[dict] = []
        for relation in neighbor_records:
            if (
                relation.get("source_file") != path
                or relation.get("target_file") != path
                or not relation.get("target_symbol")
            ):
                continue
            target_name = str(relation["target_symbol"])
            candidates = [
                item for item in index.get("symbols") or []
                if isinstance(item, dict)
                and item.get("file_path") == path
                and (
                    item.get("local_qualified_name") == target_name
                    or item.get("name") == target_name.rsplit(".", 1)[-1]
                )
            ]
            implementations = [
                item for item in candidates
                if not str(item.get("kind") or "").endswith("_overload")
            ]
            # A leaf target with multiple concrete bodies in the same module
            # is not enough to identify a neighbor. Overload declarations are
            # ignored when one concrete implementation owns the behavior.
            if len({item["id"] for item in implementations}) > 1:
                continue
            selected_neighbor = min(
                implementations or candidates,
                key=lambda item: (int(item.get("line_start") or 0), str(item.get("id") or "")),
                default=None,
            )
            if selected_neighbor and selected_neighbor["id"] not in {
                item["id"] for item in neighbor_symbols
            }:
                neighbor_symbols.append(selected_neighbor)
            if len(neighbor_symbols) >= 2:
                break
        for neighbor in neighbor_symbols:
            neighbor_slice = _numbered_slice(
                content, int(neighbor["line_start"]), int(neighbor["line_end"])
            )
            if not neighbor_slice:
                continue
            chunks.append({
                **behavior_binding,
                "file_path": path,
                "chunk_index": int(neighbor["line_start"]),
                "score": 0.99,
                "original_score": 0.99,
                "text": neighbor_slice,
                "evidence_excerpt": neighbor_slice,
                "symbol": neighbor["local_qualified_name"],
                "matched_symbol": neighbor["local_qualified_name"],
                "qualified_symbol": neighbor["qualified_name"],
                "symbols": [neighbor["name"], neighbor["local_qualified_name"]],
                "symbol_lines": {
                    neighbor["name"]: neighbor["line_start"],
                    neighbor["local_qualified_name"]: neighbor["line_start"],
                },
                "line_start": neighbor["line_start"],
                "line_end": neighbor["line_end"],
                "source_type": "licensed_source_slice",
                "structured_evidence": True,
                "semantic_state": "semantically_verified",
                "evidence_direct": True,
                "exact_symbol_match": False,
                "verified_neighbor_of": record["local_qualified_name"],
                "on_demand_verified": True,
                "repository_code_index": True,
                "content_sha256": _content_sha(f"{neighbor['id']}:{neighbor_slice}"),
            })
        for relation in neighbor_records[:4]:
            source_path = str(relation["source_file"])
            chunks.append({
                **behavior_binding,
                "file_path": source_path,
                "chunk_index": int(relation["source_line_start"]),
                "score": 0.98,
                "original_score": 0.98,
                "text": (
                    f"Verified relationship at {source_path}:{relation['source_line_start']}: "
                    f"{relation.get('source_symbol') or source_path} "
                    f"{relation['relationship_type']} "
                    f"{relation.get('target_symbol') or relation.get('target_file') or relation.get('external_target')}.\n"
                    f"{relation.get('evidence_text') or ''}"
                ),
                "evidence_excerpt": relation.get("evidence_text") or "",
                "symbol": relation.get("source_symbol") or "",
                "line_start": relation["source_line_start"],
                "line_end": relation["source_line_end"],
                "source_type": "verified_relationship",
                "structured_evidence": True,
                "semantic_state": "semantically_verified",
                "evidence_direct": True,
                "relationship_type": relation["relationship_type"],
                "relationship_target_path": relation.get("target_file") or "",
                "relationship_target": relation.get("target_symbol") or relation.get("external_target") or "",
                "repository_code_index": True,
                "content_sha256": _content_sha(str(relation["id"])),
            })

    if query_mode == "factual_lookup":
        resolved_reexport_target = (
            str(reexport_records[-1].get("target_file") or "")
            if reexport_records else ""
        )
        for relation in reexport_records:
            source_path = str(relation["source_file"])
            target_symbol = str(relation.get("target_symbol") or requested_symbol)
            chunks.append({
                "file_path": source_path,
                "chunk_index": int(relation["source_line_start"]),
                "score": 0.998,
                "original_score": 0.998,
                "text": (
                    f"Verified re-export at {source_path}:{relation['source_line_start']}: "
                    f"{relation.get('source_symbol') or target_symbol} re-exports "
                    f"{target_symbol} from {relation.get('target_file')}.\n"
                    f"{relation.get('evidence_text') or ''}"
                ),
                "evidence_excerpt": relation.get("evidence_text") or "",
                "symbol": str(relation.get("source_symbol") or "").removeprefix("export ") or target_symbol,
                "matched_symbol": requested_symbol,
                "qualified_symbol": requested_symbol,
                "symbols": [requested_symbol, target_symbol],
                "symbol_lines": {requested_symbol: relation["source_line_start"]},
                "line_start": relation["source_line_start"],
                "line_end": relation["source_line_end"],
                "source_type": "verified_relationship",
                "structured_evidence": True,
                "semantic_state": "semantically_verified",
                "evidence_direct": True,
                "exact_symbol_match": True,
                "on_demand_verified": True,
                "relationship_type": "re_exports",
                "relationship_target_path": relation.get("target_file") or "",
                "resolved_reexport_target_path": resolved_reexport_target,
                "reexport_chain_length": len(reexport_records),
                "relationship_target": target_symbol,
                "repository_code_index": True,
                "content_sha256": _content_sha(str(relation["id"])),
            })

    ambiguity_state = (
        "resolved" if chunks and match_status in {"matched", "matched_reexport"}
        else "ambiguous" if match_status in {"ambiguous_symbol", "ambiguous_reexport"}
        else contract.ambiguity_state
    )
    resolved_contract = replace(contract, ambiguity_state=ambiguity_state)
    return {
        "status": "completed" if chunks else match_status,
        "chunks": chunks,
        "known_paths": sorted({item["file_path"] for item in chunks}),
        "metrics": {
            "files_read": len(files_read),
            "bytes_read": sum(files_read.values()),
            "lookup_time_ms": int((time.perf_counter() - started) * 1000),
            "symbol_match_status": match_status,
            "candidate_records": len(symbol_records),
        },
        "query_contract": resolved_contract.as_dict(),
    }
