"""Evaluate the unified Evidence IR on the five pinned repositories without LLMs."""

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import sys


BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.analyzers import file_reader as file_reader_module
from app.analyzers.evidence_ir import build_evidence_ir, evidence_ir_summary
from app.analyzers.file_filter import filter_tree
from app.analyzers.file_reader import MAX_FILES_TO_READ, read_important_files


TREE_DIR = WORKSPACE / ".tmp/accuracy_eval_trees"
CONTENT_DIR = WORKSPACE / ".tmp/accuracy_eval_contents"
RESULTS_DIR = Path(__file__).with_name("results")
RESOLVED = Path(__file__).with_name("resolved_repositories.json")
AUDIT_REPOSITORIES = (
    "nextjs/saas-starter",
    "fastapi/full-stack-fastapi-template",
    "vitejs/vite",
    "psf/requests",
    "pallets/click",
)
SEMANTIC_TYPES = {
    "auth_dependency",
    "auth_usage",
    "config_read",
    "database_query",
    "database_read",
    "database_write",
    "dependency_injection",
    "event_consumption",
    "event_registration",
    "external_api_call",
    "invokes",
    "renders",
    "route_registration",
}
CHAIN_PREFERENCES = {
    "nextjs/saas-starter": (
        "auth/session",
        "db/queries",
        "payments/stripe",
        "stripe",
    ),
    "fastapi/full-stack-fastapi-template": (
        "routes/login",
        "core/security",
        "crud.py",
        "core/db.py",
        "models.py",
        "routes/users",
        "routes/items",
    ),
    "vitejs/vite": (
        "createserver",
        "plugincontainer",
        "modulegraph",
        "transformrequest",
        "createbuilder",
        "resolveconfig",
    ),
    "psf/requests": (
        "session.request",
        "session.send",
        "get_adapter",
        "adapters.py",
        "httpadapter.send",
    ),
    "pallets/click": (
        "decorators.py",
        "parser.py",
        "types.py",
        "formatting.py",
        "termui",
        "echo",
    ),
}
CHAIN_TARGET_PREFERENCES = {
    **CHAIN_PREFERENCES,
    "vitejs/vite": (
        "plugincontainer",
        "modulegraph",
        "transformrequest",
        "createbuilder",
        "resolveconfig",
        "createserver",
    ),
    "psf/requests": (
        "session.send",
        "get_adapter",
        "adapters.py",
        "httpadapter.send",
        "session.request",
    ),
}


def _tree_path(repo: str, ref: str) -> Path:
    return TREE_DIR / f"{repo.replace('/', '__')}__{ref}.json"


def _cache_path(ref: str, path: str) -> Path:
    digest = hashlib.sha256(path.encode("utf-8")).hexdigest()
    return CONTENT_DIR / ref / f"{digest}.json"


def _node(file: str | None, symbol: str | None, external: str | None = None) -> str:
    if external:
        return external
    if not file:
        return symbol or "unknown"
    return f"{file}:{symbol}" if symbol else file


def _chain_candidates(relationships: list[dict], repo: str) -> list[list[dict]]:
    semantic = [item for item in relationships if item["relationship_type"] in SEMANTIC_TYPES]
    outgoing: dict[tuple[str, str | None], list[dict]] = defaultdict(list)
    for item in semantic:
        outgoing[(item["source_file"], item.get("source_symbol"))].append(item)
    for values in outgoing.values():
        values.sort(key=lambda item: (item["source_line"], item["evidence_id"]))

    def preferred_rank(item: dict) -> tuple[int, int, str]:
        label = " ".join(
            str(item.get(key) or "").lower()
            for key in ("source_file", "source_symbol", "target_file", "target_symbol")
        )
        preferences = CHAIN_PREFERENCES[repo]
        rank = next(
            (index for index, token in enumerate(preferences) if token in label),
            len(preferences),
        )
        return rank, item["source_line"], item["evidence_id"]

    def target_rank(item: dict) -> tuple[int, int, str]:
        label = " ".join(
            str(item.get(key) or "").lower()
            for key in ("target_file", "target_symbol")
        )
        preferences = CHAIN_TARGET_PREFERENCES[repo]
        rank = next(
            (index for index, token in enumerate(preferences) if token in label),
            len(preferences),
        )
        return rank, item["source_line"], item["evidence_id"]

    starts = [item for item in semantic if item["relationship_type"] == "route_registration"]
    if "vitejs/vite" == repo:
        starts.extend(item for item in semantic if "cli" in item["source_file"].lower())
        starts.extend(
            item
            for item in semantic
            if any(
                token in item["source_file"].lower()
                for token in ("modulegraph", "plugincontainer", "transformrequest")
            )
        )
    elif "psf/requests" == repo:
        starts.extend(item for item in semantic if item["source_file"].endswith("/api.py"))
        starts.extend(
            item
            for item in semantic
            if item.get("source_symbol") in {"Session.__init__", "HTTPAdapter.send"}
        )
    elif "pallets/click" == repo:
        starts.extend(
            item
            for item in semantic
            if item["source_file"].endswith(
                (
                    "/__init__.py",
                    "/decorators.py",
                    "/formatting.py",
                    "/parser.py",
                    "/termui.py",
                    "/types.py",
                )
            )
        )
    starts.sort(key=preferred_rank)

    chains: list[list[dict]] = []
    seen: set[tuple[str, ...]] = set()
    starts_per_file: Counter[str] = Counter()
    for start in starts:
        if starts_per_file[start["source_file"]] >= 2:
            continue
        chain = [start]
        used = {start["evidence_id"]}
        current = start
        for _ in range(5):
            target_file = current.get("target_file")
            target_symbol = current.get("target_symbol")
            if not target_file:
                break
            candidates = list(outgoing.get((target_file, target_symbol), []))
            if not candidates and target_symbol and "." in target_symbol:
                candidates = list(outgoing.get((target_file, target_symbol.rsplit(".", 1)[-1]), []))
            candidates = [item for item in candidates if item["evidence_id"] not in used]
            if not candidates:
                break
            candidates.sort(
                key=lambda item: (
                    target_rank(item),
                    item["relationship_type"] == "renders",
                    item["relationship_type"] == "imports",
                    item["source_line"],
                )
            )
            current = candidates[0]
            used.add(current["evidence_id"])
            chain.append(current)
        key = tuple(item["evidence_id"] for item in chain)
        if len(chain) >= 2 and key not in seen:
            seen.add(key)
            starts_per_file[start["source_file"]] += 1
            chains.append(chain)
        if len(chains) >= 5:
            break

    if not chains:
        for item in semantic[:5]:
            chains.append([item])
    return chains


def _present_chain(chain: list[dict]) -> dict:
    first = chain[0]
    nodes = [_node(first["source_file"], first.get("source_symbol"))]
    for item in chain:
        nodes.append(
            _node(
                item.get("target_file"),
                item.get("target_symbol"),
                item.get("external_target"),
            )
        )
    return {
        "nodes": nodes,
        "relationships": [item["relationship_type"] for item in chain],
        "evidence_ids": [item["evidence_id"] for item in chain],
        "source_lines": [f"{item['source_file']}:{item['source_line']}" for item in chain],
    }


async def evaluate() -> dict:
    resolved = {
        item["repo"]: item
        for item in json.loads(RESOLVED.read_text(encoding="utf-8"))
    }
    original_fetch = file_reader_module.fetch_file_content
    rows: list[dict] = []
    try:
        for repo in AUDIT_REPOSITORIES:
            ref = resolved[repo]["ref"]
            tree = json.loads(_tree_path(repo, ref).read_text(encoding="utf-8"))["tree"]
            known = {item["path"] for item in tree if item.get("type") == "blob"}
            candidates = {
                item["path"]: int(item.get("size") or 0)
                for item in tree
                if item.get("type") == "blob"
            }
            file_tree = filter_tree(tree)

            async def cached_content(owner: str, name: str, branch: str, path: str) -> dict:
                del owner, name, branch
                cache = _cache_path(ref, path)
                if not cache.exists():
                    return {"ok": False, "skip_reason": "cache_miss", "size": 0}
                return json.loads(cache.read_text(encoding="utf-8"))

            file_reader_module.fetch_file_content = cached_content
            owner, name = repo.split("/", 1)
            read = await read_important_files(
                owner,
                name,
                ref,
                file_tree["important_files"],
                candidate_files=candidates,
                folders=file_tree["folders"],
            )
            ir = build_evidence_ir(
                read["files"],
                selection_details=read["selection_details"],
                known_paths=known,
            )
            value = ir.to_dict()
            summary = evidence_ir_summary(ir)
            counts = Counter(
                item["relationship_type"] for item in value["relationships"]
            )
            route_symbols = [
                item for item in value["symbols"] if item["kind"] == "route_handler"
            ]
            semantic_relationships = [
                item
                for item in value["relationships"]
                if item["relationship_type"] in SEMANTIC_TYPES
            ]
            semantic_grounded = sum(
                bool(item["source_symbol"] and item["source_line"])
                for item in semantic_relationships
            )
            row = {
                "repo": repo,
                "ref": ref,
                "selected_files": len(read["selected_paths"]),
                "read_files": len(read["files"]),
                "symbols_extracted": len(value["symbols"]),
                "symbol_counts": dict(sorted(Counter(item["kind"] for item in value["symbols"]).items())),
                "direct_relationships": len(value["relationships"]),
                "relationship_counts": dict(sorted(counts.items())),
                "routes_and_handlers": {
                    "route_handler_symbols": len(route_symbols),
                    "route_registrations": counts["route_registration"],
                    "handlers": [f"{item['file']}:{item['name']}" for item in route_symbols],
                },
                "call_edges": counts["invokes"],
                "database_evidence": (
                    counts["database_read"]
                    + counts["database_query"]
                    + counts["database_write"]
                ),
                "auth_evidence": counts["auth_dependency"] + counts["auth_usage"],
                "config_env_evidence": counts["config_read"],
                "external_service_evidence": counts["external_api_call"],
                "source_symbol_and_line_percentage": round(
                    summary["source_symbol_and_line_rate"] * 100,
                    2,
                ),
                "semantic_source_symbol_and_line_percentage": round(
                    (
                        semantic_grounded / len(semantic_relationships) * 100
                        if semantic_relationships
                        else 100.0
                    ),
                    2,
                ),
                "confidence_counts": dict(
                    sorted(Counter(item["confidence"] for item in value["relationships"]).items())
                ),
                "unsupported_relationships_emitted": len(value["validation_errors"]),
                "validation_errors": value["validation_errors"],
                "principal_flow_readiness": value["principal_flow_readiness"],
                "evidence_chains": [
                    _present_chain(chain)
                    for chain in _chain_candidates(value["relationships"], repo)
                ],
                "relationships": value["relationships"],
                "symbols": value["symbols"],
            }
            rows.append(row)
            print(
                f"{repo}: symbols={row['symbols_extracted']} "
                f"relationships={row['direct_relationships']} "
                f"semantic={sum(counts[kind] for kind in SEMANTIC_TYPES)} "
                f"unsupported={row['unsupported_relationships_emitted']}",
                flush=True,
            )
    finally:
        file_reader_module.fetch_file_content = original_fetch

    summary = {
        "repositories_tested": len(rows),
        "maximum_selected_files": max(row["selected_files"] for row in rows),
        "total_symbols": sum(row["symbols_extracted"] for row in rows),
        "total_direct_relationships": sum(row["direct_relationships"] for row in rows),
        "total_semantic_relationships_beyond_imports": sum(
            sum(row["relationship_counts"].get(kind, 0) for kind in SEMANTIC_TYPES)
            for row in rows
        ),
        "unsupported_relationships_emitted": sum(
            row["unsupported_relationships_emitted"] for row in rows
        ),
        "repositories_with_semantic_evidence": sum(
            any(row["relationship_counts"].get(kind, 0) for kind in SEMANTIC_TYPES)
            for row in rows
        ),
        "repositories_with_connected_chains": sum(
            any(len(chain["relationships"]) >= 2 for chain in row["evidence_chains"])
            for row in rows
        ),
    }
    summary["evidence_ir_gate"] = (
        summary["maximum_selected_files"] <= MAX_FILES_TO_READ
        and summary["unsupported_relationships_emitted"] == 0
        and summary["repositories_with_semantic_evidence"] == len(rows)
        and summary["repositories_with_connected_chains"] == len(rows)
    )
    artifact = {
        "content_mode": "cache-only-offline-no-llm",
        "summary": summary,
        "repositories": rows,
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / "evidence_ir_phase2.json"
    path.write_text(json.dumps(artifact, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"wrote {path}")
    return artifact


if __name__ == "__main__":
    asyncio.run(evaluate())
