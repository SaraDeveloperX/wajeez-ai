"""Bounded, revision-bound evidence handoff between Analyze and Ask.

The client receives only a random context ID. The record contains structural
metadata and short, line-numbered excerpts from complete public source reads;
it never contains whole source files or a raw analysis response.
"""

from __future__ import annotations

import base64
from dataclasses import asdict, is_dataclass
from collections import Counter
from datetime import datetime, timezone
import gzip
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import secrets
import tempfile
import time
from typing import Any
from uuid import UUID

import httpx
from fastapi import Request

from app.analyzers.evidence import contains_private_key, is_secret_path, redact_secret_values
from app.analyzers.chunker import build_chunks
from app.services.analysis_cache import immutable_ref
from app.services import index_cache_storage


logger = logging.getLogger(__name__)

BUNDLE_VERSION = "ask-evidence-v2"
EVIDENCE_TTL_SECONDS = 24 * 60 * 60
MAX_BUNDLE_BYTES = 16 * 1024 * 1024
MAX_COMPRESSED_BYTES = 4 * 1024 * 1024
MAX_SYMBOLS = 16_000
MAX_INDEX_RELATIONSHIPS = 6_000
MAX_TYPED_RELATIONSHIPS = 4_000
MAX_SOURCE_SLICES = 128
MAX_SOURCE_SLICE_CHARS = 1_200
MAX_SOURCE_TOTAL_CHARS = 120_000
MAX_PROFESSIONAL_BYTES = 512_000
CONTEXT_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{43}$")
REPOSITORY_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
_PROFESSIONAL_KEYS = (
    "repository", "project_brief", "capabilities", "important_files",
    "reading_plan", "architecture_summary", "architecture_graph",
    "technology_roles", "limitations", "suggested_questions",
)
_STRUCTURAL_KINDS = frozenset({
    "imports", "exports", "re_exports", "inherits", "inheritance_boundary",
    "owns_method", "implements", "declares",
})


class AskPersistenceError(RuntimeError):
    """Recoverable shared-storage failure; never a usable local-only handle."""


def shared_ask_storage_required() -> bool:
    return (any(os.environ.get(name, "").strip().lower() in {"production", "prod"}
                for name in ("ENVIRONMENT", "APP_ENV")) or bool(_remote_configuration()))


def _plain(value: Any) -> Any:
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if is_dataclass(value):
        return asdict(value)
    return {}


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")


def _valid_repository_and_ref(repository: str, ref: str) -> bool:
    return bool(REPOSITORY_PATTERN.fullmatch(repository) and immutable_ref(ref))


def ask_evidence_principal(request: Request | None, user_id: str | None) -> str | None:
    """Access identity is independent of the existing IP-based abuse quotas."""
    if user_id:
        return f"user:{user_id}"
    if request is None:
        return None
    from app.services.ask_guest_session import get_guest_principal
    return get_guest_principal(request)


def _selected_paths(raw_contents: list[dict]) -> set[str]:
    return {
        str(item.get("path") or "") for item in raw_contents
        if isinstance(item, dict) and item.get("path")
    }


def _priority_paths(product: dict) -> list[str]:
    paths: list[str] = []
    for row in product.get("important_files") or []:
        path = str(row.get("path") or "") if isinstance(row, dict) else ""
        if path and path not in paths:
            paths.append(path)
    for step in (product.get("flow") or {}).get("steps") or []:
        for proof in step.get("evidence") or []:
            path = str(proof.get("path") or "") if isinstance(proof, dict) else ""
            if path and path not in paths:
                paths.append(path)
    return paths


def _flow_evidence_ids(semantic: dict, product: dict) -> set[str]:
    ids: set[str] = set()
    for flow in semantic.get("principal_flows") or []:
        ids.update(str(item) for item in flow.get("evidence_ids") or [])
        for row in flow.get("transitions") or []:
            ids.update(str(item) for item in row.get("evidence_ids") or [])
    for row in (product.get("flow") or {}).get("transitions") or []:
        ids.update(str(item) for item in row.get("evidence_ids") or [])
    for row in (product.get("flow") or {}).get("steps") or []:
        ids.update(str(item) for item in row.get("evidence_ids") or [])
    return ids


def _transition_modes(semantic: dict) -> dict[str, str]:
    modes: dict[str, str] = {}
    for flow in semantic.get("principal_flows") or []:
        for transition in flow.get("transitions") or []:
            mode = str(transition.get("mode") or "")
            if mode not in {"direct", "structural", "caller_mediated"}:
                continue
            for evidence_id in transition.get("evidence_ids") or []:
                modes[str(evidence_id)] = mode
    return modes


def _verified_relationship(row: dict) -> bool:
    return bool(
        row.get("evidence_id")
        and row.get("source_file")
        and int(row.get("source_line") or 0) > 0
        and row.get("provenance")
        and row.get("semantic_state") in {"verified", "semantically_verified"}
    )


def _typed_relationships(ir: dict, semantic: dict, product: dict, selected: set[str]) -> list[dict]:
    preferred = _priority_paths(product)
    preferred_order = {path: index for index, path in enumerate(preferred)}
    flow_ids = _flow_evidence_ids(semantic, product)
    modes = _transition_modes(semantic)
    rows: list[dict] = []
    for raw in ir.get("relationships") or []:
        if not isinstance(raw, dict) or not _verified_relationship(raw):
            continue
        evidence_id = str(raw["evidence_id"])
        if raw["source_file"] not in selected and evidence_id not in flow_ids:
            continue
        row = dict(raw)
        kind = str(row.get("relationship_type") or "")
        row["transition_mode"] = modes.get(evidence_id) or (
            "structural" if kind in _STRUCTURAL_KINDS else None
        )
        rows.append(row)
    rows.sort(key=lambda row: (
        0 if str(row["evidence_id"]) in flow_ids else 1,
        preferred_order.get(str(row.get("source_file")), len(preferred_order) + 1),
        str(row.get("source_file")), int(row.get("source_line") or 0),
        str(row.get("evidence_id")),
    ))
    return rows[:MAX_TYPED_RELATIONSHIPS]


def _compact_code_index(index: dict, selected: set[str], product: dict) -> dict:
    preferred = _priority_paths(product)
    preferred_order = {path: n for n, path in enumerate(preferred)}
    symbols = [row for row in index.get("symbols") or [] if isinstance(row, dict)]
    symbols.sort(key=lambda row: (
        0 if row.get("file_path") in preferred_order else 1,
        preferred_order.get(str(row.get("file_path")), 999_999),
        0 if row.get("exported") else 1,
        str(row.get("file_path") or ""), int(row.get("line_start") or 0),
        str(row.get("id") or ""),
    ))
    symbols = symbols[:MAX_SYMBOLS]
    symbol_keys = ("id", "name", "local_qualified_name", "qualified_name", "module", "kind", "file_path",
                   "line_start", "line_end", "exported", "extraction_method", "declaration_only")
    symbols = [{key: row[key] for key in symbol_keys if key in row} for row in symbols]
    symbol_ids = {str(row.get("id")) for row in symbols}
    provenance_paths = selected | {str(row["file_path"]) for row in symbols if row.get("file_path")}
    relationships = [
        row for row in index.get("relationships") or []
        if isinstance(row, dict) and row.get("resolved") is True
        and row.get("semantic_state") in {"verified", "semantically_verified", None}
        and (row.get("source_file") in selected or row.get("target_file") in selected)
        and row.get("source_file") and int(row.get("source_line_start") or 0) > 0
        and row.get("provenance")
    ]
    relationships.sort(key=lambda row: (
        0 if row.get("source_file") in preferred_order else 1,
        preferred_order.get(str(row.get("source_file")), 999_999),
        0 if row.get("relationship_type") not in {"imports", "callback_boundary"} else 1,
        str(row.get("source_file")), int(row.get("source_line_start") or 0),
        str(row.get("id") or ""),
    ))
    relationships = relationships[:MAX_INDEX_RELATIONSHIPS]
    relationship_keys = ("id", "source_file", "source_symbol", "source_line_start", "source_line_end",
                         "target_file", "target_symbol", "external_target", "relationship_type",
                         "semantic_state", "resolved", "execution", "provenance", "source_digest",
                         "conditional", "condition")
    relationships = [{key: row[key] for key in relationship_keys if key in row} for row in relationships]
    lookups: dict[str, dict[str, list[str]]] = {}
    for family, mapping in (index.get("lookups") or {}).items():
        if not isinstance(mapping, dict):
            continue
        lookups[family] = {
            str(name): retained for name, ids in mapping.items()
            if isinstance(ids, list) and (retained := [str(item) for item in ids if str(item) in symbol_ids])
        }
    omitted_symbols = max(0, len(index.get("symbols") or []) - len(symbols))
    omitted_relationships = max(0, len(index.get("relationships") or []) - len(relationships))
    reasons = list(index.get("incomplete_reasons") or [])
    if omitted_symbols or omitted_relationships:
        reasons.append("ask_bundle_compacted")
    return {
        "version": index.get("version"), "repository": index.get("repository"),
        "ref": index.get("ref"), "inventory_fingerprint": index.get("inventory_fingerprint"),
        "status": "partial" if reasons else index.get("status", "complete"),
        "complete": not reasons, "incomplete_reasons": sorted(set(reasons)),
        "files": [row for row in index.get("files") or [] if isinstance(row, dict)],
        "symbols": symbols, "relationships": relationships,
        "lookups": lookups,
        "source_provenance": ({path: row for path, row in index["source_provenance"].items() if path in provenance_paths}
                              if isinstance(index.get("source_provenance"), dict) else
                              [row for row in index.get("source_provenance") or []
                               if isinstance(row, dict) and row.get("file_path") in provenance_paths]),
        "repository_identity": [row for row in index.get("repository_identity") or []
                                if isinstance(row, dict)][:80],
        "metrics": {
            "indexed_files": (index.get("metrics") or {}).get("indexed_files", 0),
            "symbols": len(symbols), "relationships": len(relationships),
            "omitted_symbols": omitted_symbols,
            "omitted_relationships": omitted_relationships,
        },
    }


def _source_windows(raw_contents: list[dict], ir: dict, index: dict,
                    semantic: dict, product: dict) -> list[dict]:
    preferred = _priority_paths(product)
    preferred_order = {path: n for n, path in enumerate(preferred)}
    flow_ids = _flow_evidence_ids(semantic, product)
    candidates: list[tuple[int, int, str, int, str]] = []
    for entity in [*(product.get("components") or []),
                   *((product.get("flow") or {}).get("steps") or [])]:
        for proof in entity.get("evidence") or []:
            path = str(proof.get("path") or "")
            if proof.get("line"):
                candidates.append((0, preferred_order.get(path, 999_999), path,
                                   int(proof["line"]), ""))
    for row in ir.get("relationships") or []:
        if not isinstance(row, dict) or not _verified_relationship(row):
            continue
        path = str(row.get("source_file") or "")
        evidence_id = str(row.get("evidence_id") or "")
        priority = 2 if evidence_id in flow_ids else 3
        candidates.append((priority, preferred_order.get(path, 999_999), path,
                           int(row.get("source_line") or 0), evidence_id))
    for row in index.get("symbols") or []:
        if not isinstance(row, dict):
            continue
        path = str(row.get("file_path") or "")
        if path not in preferred_order:
            continue
        candidates.append((1, preferred_order[path], path,
                           int(row.get("line_start") or 0), str(row.get("id") or "")))
    candidates.sort()
    readable = {
        str(item.get("path") or ""): item for item in raw_contents
        if isinstance(item, dict) and item.get("path")
        and isinstance(item.get("content"), str)
        and not is_secret_path(str(item.get("path") or ""))
        and not contains_private_key(str(item.get("content") or ""))
    }
    by_path: dict[str, tuple[dict[int, str], str, bool]] = {}
    for path, item in readable.items():
        content = item["content"]
        complete = item.get("source_complete") is not False and not item.get("structural_only")
        numbered = {}
        if complete:
            numbered = dict(enumerate(content.splitlines(), 1))
        else:
            # A compressed structural preview has no positional meaning.
            # Only explicit acquisition slices may supply source coordinates.
            for source_slice in item.get("source_slices") or []:
                start = int(source_slice.get("start_line") or source_slice.get("line_start") or 0)
                end = int(source_slice.get("end_line") or source_slice.get("line_end") or 0)
                for n, line in enumerate(str(source_slice.get("content") or "").splitlines(), start):
                    if start > 0 and n <= end:
                        numbered[n] = line
        by_path[path] = (numbered, hashlib.sha256(content.encode("utf-8")).hexdigest() if complete else "", complete)
    windows: list[dict] = []
    seen: set[tuple[str, int, int]] = set()
    total_chars = 0
    path_counts: dict[str, int] = {}
    for _, _, path, line, evidence_id in candidates:
        source = by_path.get(path)
        if not source or line not in source[0] or path_counts.get(path, 0) >= 24:
            continue
        lines, digest, complete = source
        owners = [row for row in index.get("symbols") or []
                  if row.get("file_path") == path and
                  int(row.get("line_start") or 0) <= line <= int(row.get("line_end") or 0)]
        owner = min(owners, key=lambda row: int(row.get("line_end") or 0) - int(row.get("line_start") or 0)) if owners else {}
        start, end = line, line
        lower = max(1, int(owner.get("line_start") or 1))
        upper = int(owner.get("line_end") or max(lines))
        while start > max(lower, line - 3) and start - 1 in lines:
            start -= 1
        while end < min(upper, line + 7) and end + 1 in lines:
            end += 1
        key = (path, start, end)
        if key in seen:
            continue
        retained = []
        for n in range(start, end + 1):
            value = redact_secret_values(lines[n])
            if len("\n".join([*retained, value])) > MAX_SOURCE_SLICE_CHARS:
                break
            retained.append(value)
        snippet = "\n".join(retained)
        end = start + len(retained) - 1
        if not snippet or total_chars + len(snippet) > MAX_SOURCE_TOTAL_CHARS:
            continue
        seen.add(key)
        windows.append({
            "file_path": path, "line_start": start, "line_end": end,
            "text": snippet, "source_digest": digest,
            "slice_sha256": hashlib.sha256(snippet.encode()).hexdigest(),
            "source_complete": complete,
            "provenance": "complete_source_read" if complete else "structural_source_slice",
            "symbol": str(owner.get("local_qualified_name") or owner.get("qualified_name") or owner.get("name") or ""),
            "provenance_ids": [evidence_id] if evidence_id else [],
        })
        total_chars += len(snippet)
        path_counts[path] = path_counts.get(path, 0) + 1
        if len(windows) >= MAX_SOURCE_SLICES:
            break
    return windows


def _symbol_evidence(raw_contents: list[dict], ir: dict, index: dict) -> dict[str, list[dict]]:
    """Keep endpoint proofs independently of truncated component display proofs."""
    sources = {item['path']: item for item in raw_contents}
    symbols = ir.get('symbols') or []
    counts = Counter((s.get('file'), s.get('name')) for s in symbols)
    # The Code Index already distinguishes overload signatures from the one
    # concrete implementation. Reuse that identity rather than guessing by line.
    concrete_ids = {s.get('id') for s in index.get('symbols') or []
                    if not str(s.get('kind') or '').endswith('_overload')}
    symbols = [s for s in symbols if counts[s.get('file'), s.get('name')] == 1
               or s.get('symbol_id') in concrete_ids]
    counts = Counter((s.get('file'), s.get('name')) for s in symbols)
    endpoints = {(s.get('file'), s.get('name')) for s in symbols
                 if counts[s.get('file'), s.get('name')] == 1}
    result: dict[str, list[dict]] = {}
    for row in ir.get('relationships') or []:
        path, name = row.get('source_file'), row.get('source_symbol')
        target = row.get('target_file'), row.get('target_symbol')
        item = sources.get(path) or {}
        content = item.get('content')
        if (row.get('relationship_type') != 're_exports' or not _verified_relationship(row)
                or target not in endpoints or target[0] not in sources or not name
                or item.get('structural_only') or item.get('source_complete') is False
                or not isinstance(content, str)
                or hashlib.sha256(content.encode()).hexdigest() != row.get('source_digest')):
            continue
        line = int(row['source_line'])
        lines = content.splitlines()
        if not 1 <= line <= len(lines) or not re.search(r'\b' + re.escape(name) + r'\b', lines[line - 1]):
            continue
        proof = {'path': path, 'symbol': name, 'line': line, 'line_end': line,
                 'relationship': 're_exports', 'target_file': target[0], 'target_symbol': target[1],
                 'evidence_id': row['evidence_id'], 'source_digest': row['source_digest'],
                 'provenance': row['provenance']}
        for endpoint in {target, (path, name)}:
            result.setdefault('::'.join(endpoint), []).append(proof)
    for symbol in symbols:
        path, name = symbol.get('file'), symbol.get('name')
        item = sources.get(path) or {}
        if (path, name) not in endpoints or not isinstance(item.get('content'), str):
            continue
        start, end = int(symbol.get('start_line') or 0), int(symbol.get('end_line') or 0)
        complete = not item.get('structural_only') and item.get('source_complete') is not False
        digest = hashlib.sha256(item['content'].encode()).hexdigest() if complete else ''
        if complete:
            if not 1 <= start <= end <= len(item['content'].splitlines()):
                continue
            provenance = 'complete_source_read'
        else:
            source_slice = next((s for s in item.get('source_slices') or []
                                 if s.get('start_line') == start and s.get('end_line', 0) >= start), None)
            if not source_slice:
                continue
            end = min(end, source_slice['end_line'])
            provenance = 'structural_source_slice'
        proof = {'path': path, 'symbol': name, 'line': start, 'line_end': end,
                 'relationship': 'declares', 'evidence_id': symbol['symbol_id'],
                 'source_digest': digest, 'provenance': provenance,
                 'declaration_only': not complete}
        if not complete:
            proof['slice_sha256'] = hashlib.sha256(source_slice['content'].encode()).hexdigest()
        result.setdefault(path + '::' + name, []).append(proof)
    return result


def build_ask_evidence_bundle(
    repository: str, ref: str, raw_contents: list[dict], evidence_ir: Any,
    semantic_architecture: Any, repository_code_index: dict, product: Any,
    *, rag_indexing: Any, professional_evidence: Any = None,
    surface_selection: Any = None,
) -> dict:
    """Package existing verified analysis facts without re-running inference."""
    if not _valid_repository_and_ref(repository, ref):
        raise ValueError("Ask evidence requires a canonical repository and immutable ref")
    ir = _plain(evidence_ir)
    semantic = _plain(semantic_architecture)
    projected = _plain(product)
    index = _plain(repository_code_index)
    if str(index.get("repository") or "").casefold() != repository.casefold() or index.get("ref") != ref:
        raise ValueError("Code Index revision does not match analyzed repository")
    selected = _selected_paths(raw_contents)
    # A public class in a structural-only module must not resolve to a similarly
    # named complete function elsewhere. Admit only uniquely verified exported
    # declarations, with a declaration coordinate and no implementation body.
    public_endpoints = {(r.get("target_file"), r.get("target_symbol")) for r in ir.get("relationships") or []
                        if r.get("semantic_state") == "semantically_verified"
                        and r.get("semantic_contract") in {"python_re_exports", "python_exports"}}
    ir_symbols = {s.get("symbol_id") for s in ir.get("symbols") or []}
    declarations = []
    for item in raw_contents:
        if not item.get("structural_only") or item.get("path") not in selected:
            continue
        records = item.get("structural_symbols") or []
        counts = Counter(s.get("name") for s in records)
        for s in records:
            path, name = item["path"], s.get("name")
            if (s.get("file") != path or counts[name] != 1 or (path, name) not in public_endpoints
                or s.get("symbol_id") not in ir_symbols or not name or "." in name
                or s.get("kind") not in {"class", "function", "async_function"}):
                continue
            declarations.append({"id": s["symbol_id"], "name": name, "local_qualified_name": name,
                                 "qualified_name": path + "::" + name, "file_path": path,
                                 "kind": s["kind"], "line_start": s["start_line"], "line_end": s["start_line"],
                                 "exported": True, "extraction_method": s["extraction_method"],
                                 "declaration_only": True})
    symbol_evidence = _symbol_evidence(raw_contents, ir, index)
    # Only verified renamed public bindings need an extra query candidate.
    aliases = [{"id": r["evidence_id"], "name": r["symbol"], "local_qualified_name": r["symbol"],
                "qualified_name": r["path"] + "::" + r["symbol"], "file_path": r["path"],
                "kind": "re_export", "line_start": r["line"], "line_end": r["line_end"],
                "exported": True, "declaration_only": True}
               for endpoint, proofs in symbol_evidence.items() for r in proofs
               if r['relationship'] == 're_exports' and r['symbol'] != r['target_symbol']
               and endpoint == r['path'] + '::' + r['symbol']]
    code_index = _compact_code_index({**index, "symbols": [*(index.get("symbols") or []), *declarations, *aliases]}, selected, projected)
    professional = _plain(professional_evidence)
    professional = {key: professional[key] for key in _PROFESSIONAL_KEYS if key in professional}
    if len(_json_bytes(professional)) > MAX_PROFESSIONAL_BYTES:
        professional = {key: professional[key] for key in _PROFESSIONAL_KEYS[:7] if key in professional}
    if len(_json_bytes(professional)) > MAX_PROFESSIONAL_BYTES:
        raise ValueError("Professional evidence exceeds Ask handoff bound")
    principal_flows = []
    for flow in (semantic.get("principal_flows") or [])[:4]:
        if isinstance(flow, dict):
            principal_flows.append(flow)
    registry = dict(ir.get("evidence_registry") or {})
    for key, family in (("evidence_id", "relationships"), ("symbol_id", "symbols"), ("file_id", "files")):
        registry.update({row[key]: row for row in ir.get(family) or [] if isinstance(row, dict) and row.get(key)})

    def with_proofs(entity):
        if entity.get("evidence"):
            return entity
        proofs = []
        for evidence_id in entity.get("evidence_ids") or []:
            record = registry.get(evidence_id) or {}
            path = record.get("source_file") or record.get("file") or record.get("path")
            if path:
                proofs.append({"path": path, "symbol": record.get("source_symbol") or record.get("name"),
                               "line": record.get("source_line") or record.get("start_line"),
                               "evidence_id": evidence_id, "provenance": record.get("provenance") or record.get("extraction_method"),
                               "source_digest": record.get("source_digest"), "direct": record.get("direct", True)})
            if len(proofs) >= 8:
                break
        return {**entity, "evidence": proofs}

    semantic_ownership = {c.get("component_id"): c for c in semantic.get("components") or []
                          if c.get("component_id") and c.get("role_contract") == "python_implementation_closure"}
    components = []
    for component in projected.get("components") or semantic.get("components") or []:
        owner = semantic_ownership.get(component.get("id") or component.get("component_id"))
        if owner:
            # Display truncation must not erase revision-bound exact ownership.
            # The IR symbol cap and total bundle byte cap still bound this data.
            component = {**component, "owned_symbols": owner.get("symbols") or [],
                         "owned_endpoints": owner.get("owned_endpoints") or [],
                         "role_contract": owner.get("role_contract")}
        components.append(with_proofs(component))

    # Fingerprints and coordinates alone license optional vector results for
    # this revision. No extra chunk text is persisted. Structural previews
    # are excluded because their compressed coordinates are not source lines.
    complete_paths = {str(row.get("path")) for row in raw_contents if row.get("source_complete") is not False and not row.get("structural_only")}
    chunk_descriptors = [{key: chunk.get(key) for key in ("file_path", "chunk_index", "content_sha256", "line_start", "line_end")}
                         for chunk in build_chunks(raw_contents, repository)
                         if chunk.get("file_path") in complete_paths]
    bundle = {
        "version": BUNDLE_VERSION, "repository": repository, "ref": ref,
        "partial": bool(code_index.get("incomplete_reasons")),
        "rag_indexing": _plain(rag_indexing),
        "code_index": code_index,
        "typed_relationships": _typed_relationships(ir, semantic, projected, selected),
        "semantic_flow": {"principal_flows": principal_flows},
        "repository_type": semantic.get("profile") or "unknown",
        "public_surfaces": [{key: with_proofs(unit).get(key) for key in
                             ("unit_id", "name", "type", "responsibility", "entry_points", "evidence")}
                            for unit in semantic.get("runtime_units") or []],
        "semantic_components": components,
        "symbol_evidence": symbol_evidence,
        "public_interfaces": [with_proofs(c) for c in semantic.get("interfaces") or []],
        "vector_chunk_provenance": chunk_descriptors,
        "product_flow": projected.get("flow") or {},
        "important_files": projected.get("important_files") or professional.get("important_files") or [],
        "selected_sources": _source_windows(raw_contents, ir, index, semantic, projected),
        "professional_evidence": professional,
        "surface_selection": _plain(surface_selection),
        "reading_plan": professional.get("reading_plan") or projected.get("start_here") or [],
    }
    if len(_json_bytes(bundle)) > MAX_BUNDLE_BYTES:
        raise ValueError("Ask evidence exceeds bounded handoff size")
    return bundle


def _directory() -> Path:
    configured = os.getenv("WAJEEZ_ASK_EVIDENCE_DIR", "").strip()
    return Path(configured) if configured else Path(tempfile.gettempdir()) / "wajeez-ask-evidence-v1"


def _context_hash(context_id: str) -> str:
    return hashlib.sha256(context_id.encode("ascii")).hexdigest()


def _record_path(context_id: str) -> Path:
    return _directory() / f"{_context_hash(context_id)}.json.gz"


def _principal_hash(principal: str) -> str:
    return hashlib.sha256(principal.encode("utf-8")).hexdigest()


def _valid_record(record: Any, *, context_id: str, principal: str,
                  repository: str, ref: str, retained: bool = False) -> bool:
    if not isinstance(record, dict):
        return False
    bundle = record.get("bundle")
    if not isinstance(bundle, dict):
        return False
    if (record.get("version") != BUNDLE_VERSION or
            record.get("context_id_hash") != _context_hash(context_id) or
            record.get("principal_hash") != _principal_hash(principal) or
            str(record.get("repository") or "").casefold() != repository.casefold() or
            record.get("ref") != ref or
            str(bundle.get("repository") or "").casefold() != repository.casefold() or
            bundle.get("ref") != ref):
        return False
    try:
        if not retained and float(record.get("expires_at") or 0) <= time.time():
            return False
    except (TypeError, ValueError):
        return False
    payload = _json_bytes(bundle)
    return (len(payload) <= MAX_BUNDLE_BYTES and
            hashlib.sha256(payload).hexdigest() == record.get("bundle_sha256"))


def _save_local(context_id: str, record: dict) -> bool:
    try:
        return index_cache_storage.save(_record_path(context_id), record) > 0
    except Exception as exc:
        logger.warning("Ask evidence local persistence failed: %s", type(exc).__name__)
        return False


def _load_local(context_id: str) -> dict | None:
    try:
        loaded = index_cache_storage.load(_record_path(context_id))
        return loaded[0] if loaded else None
    except Exception:
        return None


def _remote_configuration() -> tuple[str, str] | None:
    url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    return (url, key) if url and key else None


def _remote_headers(key: str) -> dict[str, str]:
    return {"apikey": key, "Authorization": f"Bearer {key}",
            "Content-Type": "application/json"}


def _user_id(principal: str) -> str | None:
    if not principal.startswith("user:"):
        return None
    try:
        return str(UUID(principal.removeprefix("user:")))
    except (ValueError, TypeError):
        return None


async def _save_remote(context_id: str, record: dict) -> bool:
    config = _remote_configuration()
    if not config:
        return False
    url, key = config
    payload = _json_bytes(record)
    compressed = gzip.compress(payload, compresslevel=6, mtime=0)
    if len(compressed) > MAX_COMPRESSED_BYTES:
        return False
    row = {
        "context_id_hash": _context_hash(context_id),
        "principal_hash": record["principal_hash"],
        "repository": record["repository"], "ref": record["ref"],
        "expires_at": datetime.fromtimestamp(record["expires_at"], timezone.utc).isoformat(),
        "payload_gzip": base64.b64encode(compressed).decode("ascii"),
        "payload_sha256": hashlib.sha256(payload).hexdigest(),
        "payload_size_bytes": len(payload),
        "user_id": record.get("user_id"), "retained": False,
        "surface_selection": {key: (record["bundle"].get("surface_selection") or {}).get(key)
                              for key in ("analysis_mode", "selected_surface_id")},
    }
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            response = await client.post(f"{url}/rest/v1/ask_evidence_bundles",
                                         headers={**_remote_headers(key), "Prefer": "return=minimal"},
                                         json=row)
            response.raise_for_status()
            return True
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Ask evidence shared persistence unavailable: %s", type(exc).__name__)
        return False


async def _load_remote(context_id: str) -> dict | None:
    config = _remote_configuration()
    if not config:
        return None
    url, key = config
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.get(
                f"{url}/rest/v1/ask_evidence_bundles",
                headers=_remote_headers(key),
                params={"select": "context_id_hash,principal_hash,repository,ref,user_id,retained,expires_at,payload_gzip,payload_sha256,payload_size_bytes",
                        "context_id_hash": f"eq.{_context_hash(context_id)}", "limit": "1"},
            )
            response.raise_for_status()
        rows = response.json()
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            return None
        row = rows[0]
        encoded = str(row.get("payload_gzip") or "")
        if len(encoded) > 5_592_408:
            return None
        compressed = base64.b64decode(encoded, validate=True)
        if len(compressed) > MAX_COMPRESSED_BYTES:
            return None
        with gzip.GzipFile(fileobj=__import__("io").BytesIO(compressed)) as stream:
            payload = stream.read(MAX_BUNDLE_BYTES + 4096)
        if (len(payload) != int(row.get("payload_size_bytes") or 0) or
                len(payload) > MAX_BUNDLE_BYTES + 4095 or
                hashlib.sha256(payload).hexdigest() != row.get("payload_sha256")):
            return None
        value = json.loads(payload)
        if not isinstance(value, dict) or any(row.get(key) != value.get(key)
                for key in ("context_id_hash", "principal_hash", "repository", "ref")):
            return None
        value["_shared_retained"] = False
        if row.get("retained") is True:
            uid = row.get("user_id")
            if (not uid or _principal_hash(f"user:{uid}") != value.get("principal_hash")
                    or row.get("expires_at") is not None):
                return None
            # An authoritative History association is required, even if a
            # stale/corrupt local record claims retention.
            async with httpx.AsyncClient(timeout=5.0) as client:
                links = await client.get(f"{url}/rest/v1/ask_evidence_history_links",
                    headers=_remote_headers(key), params={
                    "select": "history_id,history:analysis_history!inner(user_id,context_id:result_snapshot->>analysis_context_id,index:result_snapshot->repository_code_index,selection:result_snapshot->surface_selection)",
                    "context_id_hash": f"eq.{_context_hash(context_id)}", "limit": "64"})
                links.raise_for_status()
            linked = links.json()
            if not isinstance(linked, list) or not any(
                    _history_matches_bundle(link, context_id=context_id, user_id=uid,
                                            bundle=value.get("bundle")) for link in linked):
                return None
            value["_shared_retained"] = True
        elif row.get("expires_at") is None:
            return None
        return value
    except httpx.HTTPError as exc:
        logger.warning("Ask evidence shared lookup failed: %s", type(exc).__name__)
        raise AskPersistenceError("Shared Ask storage could not be read; retry when available.") from exc
    except (ValueError, OSError, EOFError, TypeError, KeyError, AttributeError) as exc:
        logger.warning("Ask evidence shared lookup unavailable: %s", type(exc).__name__)
        return None


def _history_matches_bundle(link: Any, *, context_id: str, user_id: str, bundle: Any) -> bool:
    """History retention requires its actual scope to match trusted evidence.

    This also verifies legacy rows whose original SQL metadata had no surface.
    The embedded projection is read with backend credentials; it is never sent
    to the browser or used to rebuild claims.
    """
    if not isinstance(link, dict) or not link.get("history_id") or not isinstance(bundle, dict):
        return False
    history = link.get("history")
    if not isinstance(history, dict) or history.get("user_id") != user_id or history.get("context_id") != context_id:
        return False
    index = history.get("index")
    if (not isinstance(index, dict)
            or str(index.get("repository") or "").casefold() != str(bundle.get("repository") or "").casefold()
            or index.get("ref") != bundle.get("ref")):
        return False
    selection = history.get("selection")
    if selection is not None and not isinstance(selection, dict):
        return False
    bound = bundle.get("surface_selection") or {}
    if not isinstance(bound, dict):
        return False
    return all((selection or {}).get(key) == bound.get(key)
               for key in ("analysis_mode", "selected_surface_id"))


async def cleanup_ask_evidence_bundles(*, limit: int = 64) -> int:
    """One bounded cleanup pass; retained History evidence is excluded in SQL."""
    config = _remote_configuration()
    if not config:
        if shared_ask_storage_required():
            raise AskPersistenceError("Shared Ask storage is not configured.")
        index_cache_storage.snapshot(_directory())
        return 0
    url, key = config
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            response = await client.post(f"{url}/rest/v1/rpc/cleanup_ask_evidence_bundles",
                headers=_remote_headers(key), json={"p_limit": min(256, max(1, int(limit)))})
            response.raise_for_status()
            count = response.json()
        if not isinstance(count, int) or isinstance(count, bool) or count < 0 or count > min(256, max(1, int(limit))):
            raise ValueError("Invalid cleanup count")
        return count
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        logger.warning("Ask evidence cleanup failed: %s", type(exc).__name__)
        raise AskPersistenceError("Ask evidence cleanup failed; a later pass must retry.") from exc


async def save_ask_evidence_bundle(bundle: dict, *, principal: str) -> str | None:
    """Persist an opaque, bounded snapshot; return ID only after a successful store."""
    shared = shared_ask_storage_required()
    if not principal or not isinstance(bundle, dict):
        if shared:
            raise AskPersistenceError("Ask evidence handoff is invalid; no context was saved.")
        return None
    repository, ref = str(bundle.get("repository") or ""), str(bundle.get("ref") or "")
    if not _valid_repository_and_ref(repository, ref):
        if shared:
            raise AskPersistenceError("Ask evidence revision is invalid; no context was saved.")
        return None
    payload = _json_bytes(bundle)
    if len(payload) > MAX_BUNDLE_BYTES:
        if shared:
            raise AskPersistenceError("Ask evidence exceeds storage bounds; no context was saved.")
        return None
    context_id = secrets.token_urlsafe(32)
    record = {
        "version": BUNDLE_VERSION, "context_id_hash": _context_hash(context_id),
        "principal_hash": _principal_hash(principal),
        "repository": repository, "ref": ref,
        "created_at": time.time(), "expires_at": time.time() + EVIDENCE_TTL_SECONDS,
        "bundle_sha256": hashlib.sha256(payload).hexdigest(), "bundle": bundle,
        "user_id": _user_id(principal),
    }
    if shared:
        if not await _save_remote(context_id, record):
            raise AskPersistenceError("Shared Ask evidence could not be saved; retry when available.")
        readback = await _load_remote(context_id)
        if (not _valid_record(readback, context_id=context_id, principal=principal,
                             repository=repository, ref=ref)
                or readback.get("bundle_sha256") != record["bundle_sha256"]):
            raise AskPersistenceError("Shared Ask evidence readback could not be verified; retry when available.")
        return context_id
    return context_id if _save_local(context_id, record) else None


async def load_ask_evidence_bundle(context_id: str, *, principal: str,
                                   repository: str, ref: str,
                                   surface_selection: dict | None = None) -> dict | None:
    """Fail closed on expired, mismatched or tampered handles and revisions."""
    if (not isinstance(context_id, str) or not CONTEXT_ID_PATTERN.fullmatch(context_id) or
            not principal or not _valid_repository_and_ref(repository, ref) or
            surface_selection is not None and not isinstance(surface_selection, dict)):
        return None
    shared = shared_ask_storage_required()
    if shared:
        if not _remote_configuration():
            raise AskPersistenceError("Shared Ask storage is not configured.")
        record = await _load_remote(context_id)
    else:
        record = _load_local(context_id)
    if not _valid_record(record, context_id=context_id, principal=principal,
                         repository=repository, ref=ref,
                         retained=bool(shared and record and record.get("_shared_retained"))):
        return None
    bound_selection = record["bundle"].get("surface_selection") or {}
    if surface_selection and any(
        surface_selection[key] != bound_selection.get(key)
        for key in ("analysis_mode", "selected_surface_id") if key in surface_selection
    ):
        return None
    return record["bundle"]
