"""Reproducible public-repository accuracy evaluation for Wajeez."""

from __future__ import annotations

import argparse
import asyncio
import fnmatch
import hashlib
import json
import os
import re
import statistics
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from dotenv import load_dotenv

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.analyzers.chunker import build_chunks
from app.analyzers.evidence import explicit_path_mentions
from app.analyzers import file_reader as file_reader_module
from app.api import analyze as analyze_module
from app.api import chat as chat_module
from app.schemas.analyze_schema import AnalyzeRequest, ChatRequest, ChatRepositoryIdentifier

MANIFEST_PATH = Path(__file__).with_name("repositories.json")
RESOLVED_PATH = Path(__file__).with_name("resolved_repositories.json")
RESULTS_DIR = Path(__file__).with_name("results")
SNAPSHOT_DIR = BACKEND_ROOT.parent / ".tmp" / "accuracy_eval_trees"
CONTENT_SNAPSHOT_DIR = BACKEND_ROOT.parent / ".tmp" / "accuracy_eval_contents"
PATH_TOKEN = re.compile(
    r"(?<![\w@.-])(?:[A-Za-z0-9_.-]+/)+(?:[A-Za-z0-9_.-]+)(?:\.[A-Za-z0-9]+)?"
)
WORD_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{2,}")
LOW_VALUE_NAMES = {
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "poetry.lock",
    "cargo.lock",
    "go.sum",
}
UNSUPPORTED_QUESTION = "Does this repository implement biometric payment processing?"


def _load_manifest() -> list[dict[str, Any]]:
    value = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    if not isinstance(value, list) or len(value) < 8:
        raise RuntimeError("The evaluation manifest must contain at least eight repositories.")
    return value


_BASE_MANIFEST_LOADER = _load_manifest


def _load_manifest() -> list[dict[str, Any]]:
    fixtures = _BASE_MANIFEST_LOADER()
    resolved_rows = json.loads(RESOLVED_PATH.read_text(encoding="utf-8"))
    resolved = {
        str(item.get("repo")): item
        for item in resolved_rows
        if isinstance(item, dict) and item.get("repo")
    }
    for fixture in fixtures:
        snapshot = resolved.get(str(fixture.get("repo")))
        if snapshot:
            fixture["ref"] = snapshot.get("ref", "")
            fixture["metadata"] = snapshot.get("metadata", {})
        if fixture.get("repo") == "pnpm/pnpm":
            fixture["expected_technologies"] = ["Rust", "TypeScript"]
            fixture["entry_patterns"] = ["pnpm/crates/cli/src/bin/main.rs", "pnpm11/pnpm/src/main.ts"]
            fixture["gold_important_patterns"] = ["README.md", "Cargo.toml", "package.json", "pnpm-workspace.yaml", "pnpm/crates/cli/Cargo.toml", "pnpm/crates/cli/src/bin/main.rs", "pnpm/crates/cli/src/lib.rs", "pnpm11/pnpm/src/main.ts", "pnpm11/**/src/index.ts"]
    return fixtures

def _normalise_path(value: object) -> str:
    path = str(value or "").replace("\\", "/").strip().strip("/")
    parts = [part for part in path.split("/") if part not in {"", "."}]
    if any(part == ".." for part in parts):
        return ""
    return "/".join(parts)


def _matches(path: str, patterns: list[str]) -> bool:
    lowered = path.lower()
    return any(fnmatch.fnmatch(lowered, pattern.lower()) for pattern in patterns)


def _flatten_stack(stack: dict[str, Any] | None) -> set[str]:
    values: set[str] = set()
    for items in (stack or {}).values():
        if isinstance(items, list):
            values.update(str(item) for item in items)
    return values


def _output_paths(result: dict[str, Any]) -> list[str]:
    paths: list[str] = []
    file_tree = result.get("file_tree") or {}
    paths.extend(file_tree.get("important_files") or [])
    paths.extend((result.get("project_brief") or {}).get("evidence_files") or [])
    paths.extend(item.get("path") for item in result.get("start_here") or [])
    for step in result.get("reading_path") or []:
        paths.extend(step.get("files") or [])
    architecture = result.get("architecture_map") or {}
    for node in architecture.get("nodes") or []:
        paths.extend(node.get("files") or [])
    for edge in architecture.get("edges") or []:
        paths.extend(edge.get("evidence_files") or [])
    return [path for raw in paths if (path := _normalise_path(raw))]


def _analysis_text(result: dict[str, Any]) -> str:
    fields: list[str] = []
    ai = result.get("ai_analysis") or {}
    brief = result.get("project_brief") or {}
    architecture = result.get("architecture_map") or {}
    for value in list(ai.values()) + list(brief.values()) + [architecture.get("summary", "")]:
        if isinstance(value, str):
            fields.append(value)
        elif isinstance(value, list):
            fields.extend(str(item) for item in value)
    return "\n".join(fields)


def _claim_paths(text: str) -> list[str]:
    return [_normalise_path(path) for path in explicit_path_mentions(text)]


def _lexical_candidates(question: str, chunks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    q_lower = question.lower()
    tokens = {token.lower() for token in WORD_TOKEN.findall(question)}
    candidates: list[dict[str, Any]] = []
    for raw in chunks:
        chunk = dict(raw)
        path = str(chunk.get("file_path") or "")
        haystack = f"{path}\n{chunk.get('text', '')}".lower()
        overlap = sum(1 for token in tokens if token in haystack)
        score = min(0.24 + overlap * 0.08, 0.82) if overlap else 0.10
        if path.lower() in q_lower:
            score = 0.95
        basename = path.rsplit("/", 1)[-1].lower()
        if basename and basename in q_lower:
            score = max(score, 0.80)
        chunk["score"] = score
        candidates.append(chunk)
    return sorted(candidates, key=lambda item: float(item.get("score", 0)), reverse=True)[:10]


async def _resolve_manifest() -> None:
    rows: list[dict[str, Any]] = []
    async with httpx.AsyncClient(timeout=45.0, headers={"Accept": "application/vnd.github+json"}) as client:
        for item in _load_manifest():
            full_name = item["repo"]
            metadata_response = await client.get(f"https://api.github.com/repos/{full_name}")
            metadata_response.raise_for_status()
            metadata = metadata_response.json()
            branch = metadata["default_branch"]
            tree_response = await client.get(
                f"https://api.github.com/repos/{full_name}/git/trees/{branch}",
                params={"recursive": "1"},
            )
            tree_response.raise_for_status()
            tree = tree_response.json()
            paths = [entry["path"] for entry in tree.get("tree", []) if entry.get("type") == "blob"]
            rows.append(
                {
                    "repo": full_name,
                    "ref": tree.get("sha", ""),
                    "metadata": {
                        "name": metadata.get("name"),
                        "full_name": metadata.get("full_name"),
                        "description": metadata.get("description"),
                        "language": metadata.get("language"),
                        "private": metadata.get("private", False),
                        "stars": metadata.get("stargazers_count", 0),
                        "forks": metadata.get("forks_count", 0),
                        "open_issues_count": metadata.get("open_issues_count", 0),
                        "default_branch": branch,
                        "html_url": metadata.get("html_url"),
                        "created_at": metadata.get("created_at"),
                        "updated_at": metadata.get("updated_at"),
                    },
                    "tree_files": len(paths),
                    "tree_truncated": bool(tree.get("truncated")),
                    "entry_matches": [path for path in paths if _matches(path, item["entry_patterns"])][:30],
                    "gold_matches": [path for path in paths if _matches(path, item["gold_important_patterns"])][:80],
                }
            )
            print(f"resolved {full_name}: {tree.get('sha', '')[:12]} ({len(paths)} files)", flush=True)
    print(json.dumps(rows, indent=2, ensure_ascii=False))


def _tree_snapshot_path(fixture: dict[str, Any]) -> Path:
    safe_repo = str(fixture["repo"]).replace("/", "__")
    return SNAPSHOT_DIR / f"{safe_repo}__{fixture['ref']}.json"


async def _snapshot_trees() -> None:
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    headers = {"Accept": "application/vnd.github+json"}
    async with httpx.AsyncClient(timeout=60.0, headers=headers) as client:
        for fixture in _load_manifest():
            path = _tree_snapshot_path(fixture)
            if path.exists():
                print(f"cached {fixture['repo']}", flush=True)
                continue
            url = f"https://api.github.com/repos/{fixture['repo']}/git/trees/{fixture['ref']}"
            last_error: Exception | None = None
            for attempt in range(4):
                try:
                    response = await client.get(url, params={"recursive": "1"})
                    response.raise_for_status()
                    value = response.json()
                    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
                    print(
                        f"snapshotted {fixture['repo']}: {len(value.get('tree', []))} entries",
                        flush=True,
                    )
                    break
                except Exception as exc:
                    last_error = exc
                    if attempt == 3:
                        raise
                    await asyncio.sleep(2 ** attempt)
            if last_error is not None and not path.exists():
                raise last_error


def _score_analysis(
    fixture: dict[str, Any], result: dict[str, Any], known_paths: set[str], analysis_latency_ms: int
) -> dict[str, Any]:
    important = (result.get("file_tree") or {}).get("important_files") or []
    top_important = [_normalise_path(path) for path in important[:12]]
    gold_patterns = fixture["gold_important_patterns"]
    important_hits = [path for path in top_important if _matches(path, gold_patterns)]
    structure_entries = [_normalise_path(path) for path in (result.get("structure") or {}).get("entry_points") or []]
    start_paths = [_normalise_path(item.get("path")) for item in result.get("start_here") or []]
    output_paths = _output_paths(result)
    invalid_output_paths = sorted({path for path in output_paths if path not in known_paths})
    duplicate_output_paths = len(output_paths) - len(set(output_paths))
    claim_paths = _claim_paths(_analysis_text(result))
    invalid_claim_paths = sorted({path for path in claim_paths if path and path not in known_paths})
    stack = _flatten_stack(result.get("tech_stack"))
    expected_stack = set(fixture["expected_technologies"])
    purpose_text = _analysis_text(result).lower()
    purpose_hits = [term for term in fixture["purpose_keywords"] if term.lower() in purpose_text]
    architecture = result.get("architecture_map") or {}
    node_types = {str(node.get("type")) for node in architecture.get("nodes") or []}
    expected_nodes = set(fixture["expected_node_types"])
    low_value_count = sum(path.rsplit("/", 1)[-1].lower() in LOW_VALUE_NAMES for path in top_important)
    return {
        "analysis_latency_ms": analysis_latency_ms,
        "tree_files": len(known_paths),
        "candidate_files": len(important),
        "selected_files": result.get("selected_files_count", 0),
        "read_files": result.get("read_files_count", 0),
        "important_top12": top_important,
        "important_hits": important_hits,
        "important_precision": len(important_hits) / max(1, len(top_important)),
        "entry_point_accuracy": float(any(_matches(path, fixture["entry_patterns"]) for path in structure_entries + start_paths)) if fixture["entry_patterns"] else 1.0,
        "start_here_usefulness": len([path for path in start_paths if _matches(path, gold_patterns)]) / max(1, len(start_paths)),
        "technology_accuracy": len(expected_stack & stack) / max(1, len(expected_stack)) if expected_stack else 1.0,
        "architecture_accuracy": len(expected_nodes & node_types) / max(1, len(expected_nodes)) if expected_nodes else 1.0,
        "project_purpose_accuracy": min(1.0, len(purpose_hits) / 2),
        "valid_output_path_rate": (len(output_paths) - len(invalid_output_paths)) / max(1, len(output_paths)),
        "invalid_output_paths": invalid_output_paths,
        "invalid_claim_paths": invalid_claim_paths,
        "duplicate_output_path_count": duplicate_output_paths,
        "low_value_top12_count": low_value_count,
        "detected_stack": sorted(stack),
        "start_here_paths": start_paths,
        "architecture_node_types": sorted(node_types),
        "coverage_notes": result.get("coverage_notes") or [],
    }


async def _chat_case(
    *,
    fixture: dict[str, Any],
    result: dict[str, Any],
    known_paths: set[str],
    question: str,
    expected_patterns: list[str],
    answerable: bool,
) -> dict[str, Any]:
    previews = result.get("important_files_content") or []
    chunks = build_chunks(previews, fixture["repo"])
    captured: dict[str, int] = {}
    original_embed = chat_module.embed_texts
    original_search = chat_module.search_chunks
    original_saved = chat_module.load_saved_analysis_context
    original_call = chat_module.call_llm

    async def fake_embed(_: list[str]) -> list[list[float]]:
        return [[0.0]]

    async def fake_search(
        *,
        query_vector: list[float],
        repo_full_name: str,
        limit: int = 5,
        **_: Any,
    ) -> list[dict]:
        del query_vector, repo_full_name
        return _lexical_candidates(question, chunks)[:limit]

    async def no_saved(**_: Any) -> None:
        return None

    async def measured_call(system_prompt: str, user_prompt: str) -> dict | None:
        captured["context_chars"] = len(user_prompt)
        captured["payload_bytes"] = len((system_prompt + user_prompt).encode("utf-8"))
        del system_prompt
        if "biometric payment" in question.lower():
            return {
                "answer": "The repository implements biometric payment processing in src/biometric/payments.py.",
                "supported": True,
                "source_paths": [],
            }
        candidates = _lexical_candidates(question, chunks)
        supporting_path = str(candidates[0].get("file_path") or "") if candidates else ""
        return {
            "answer": f"The retrieved evidence is in {supporting_path}; src/invented/helper.py also coordinates it.",
            "supported": bool(supporting_path),
            "source_paths": [supporting_path, "src/invented/helper.py"] if supporting_path else [],
        }

    chat_module.embed_texts = fake_embed
    chat_module.search_chunks = fake_search
    chat_module.load_saved_analysis_context = no_saved
    chat_module.call_llm = measured_call
    context = dict(result)
    context["rag_indexing"] = {"status": "completed", "enabled": True, "indexed_chunks": len(chunks)}
    request = ChatRequest(
        question=question,
        repository=ChatRepositoryIdentifier(
            owner=fixture["repo"].split("/", 1)[0],
            name=fixture["repo"].split("/", 1)[1],
            full_name=fixture["repo"],
        ),
        analysis_context=context,
    )
    started = time.perf_counter()
    try:
        response = await chat_module.chat_with_repo(request, user_id=None)
    finally:
        chat_module.embed_texts = original_embed
        chat_module.search_chunks = original_search
        chat_module.load_saved_analysis_context = original_saved
        chat_module.call_llm = original_call
    latency_ms = int((time.perf_counter() - started) * 1000)
    sources = [source.model_dump() for source in response.sources]
    valid_sources = [source for source in sources if _normalise_path(source["file_path"]) in known_paths]
    relevant_sources = [source for source in valid_sources if _matches(source["file_path"], expected_patterns)]
    answer_claim_paths = _claim_paths(response.answer)
    invalid_answer_paths = sorted({path for path in answer_claim_paths if path and path not in known_paths})
    unsupported_honest = (
        "could not" in response.answer.lower()
        or "cannot" in response.answer.lower()
        or "not confirm" in response.answer.lower()
        or "not available" in response.answer.lower()
    )
    return {
        "question": question,
        "answerable": answerable,
        "answer": response.answer,
        "mode": response.mode,
        "confidence": response.confidence,
        "sources": sources,
        "source_path_validity": len(valid_sources) / max(1, len(sources)) if sources else (0.0 if answerable else 1.0),
        "citation_relevance": len(relevant_sources) / max(1, len(sources)) if sources else (0.0 if answerable else 1.0),
        "grounded": bool(relevant_sources) if answerable else unsupported_honest,
        "unsupported_handling": unsupported_honest if not answerable else None,
        "invalid_answer_paths": invalid_answer_paths,
        "context_chars": captured.get("context_chars", 0),
        "payload_bytes": captured.get("payload_bytes", 0),
        "latency_ms": latency_ms,
        "warnings": response.warnings,
    }


def _average(rows: list[dict[str, Any]], key: str) -> float:
    values = [float(row[key]) for row in rows if row.get(key) is not None]
    return round(statistics.fmean(values), 4) if values else 0.0


async def _run(label: str, content_mode: str) -> None:
    load_dotenv(BACKEND_ROOT / ".env")
    os.environ["ENABLE_INITIAL_INDEXING"] = "false"
    if content_mode not in {"live", "cache-fill", "cache-only"}:
        raise ValueError(f"Unsupported content mode: {content_mode}")
    fixtures = _load_manifest()
    if any(not item.get("ref") or not item.get("metadata") for item in fixtures):
        raise RuntimeError("Resolve and pin every manifest entry before running the baseline.")

    repo_rows: list[dict[str, Any]] = []
    original_metadata = analyze_module.fetch_github_metadata
    original_tree = analyze_module.fetch_file_tree
    original_ai_analysis = analyze_module.run_ai_analysis
    original_file_fetch = file_reader_module.fetch_file_content
    content_client = httpx.AsyncClient(timeout=15.0, follow_redirects=True)
    content_stats = {"cache_hits": 0, "cache_misses": 0, "live_requests": 0}
    for fixture in fixtures:
        owner, repo = fixture["repo"].split("/", 1)
        captured_tree: dict[str, Any] = {}

        async def pinned_metadata(
            _: str,
            __: str,
            fixture: dict[str, Any] = fixture,
            pinned_owner: str = owner,
            pinned_repo: str = repo,
        ) -> dict:
            data = dict(fixture["metadata"])
            data.update({"default_branch": fixture["ref"], "canonical_owner": pinned_owner, "canonical_repo": pinned_repo, "redirect_count": 0})
            return data

        async def capture_tree(tree_owner: str, tree_repo: str, ref: str) -> dict:
            snapshot_path = _tree_snapshot_path(fixture)
            if snapshot_path.exists():
                value = json.loads(snapshot_path.read_text(encoding="utf-8"))
                captured_tree.update(value)
                return value
            for attempt in range(3):
                try:
                    value = await original_tree(tree_owner, tree_repo, ref)
                    captured_tree.update(value)
                    return value
                except Exception:
                    if attempt == 2:
                        raise
                    await asyncio.sleep(1 + attempt)
            raise RuntimeError("unreachable tree retry state")

        async def retrying_ai_analysis(*args: Any, **kwargs: Any) -> dict | None:
            for attempt in range(3):
                result = await original_ai_analysis(*args, **kwargs)
                if result is not None:
                    return result
                if attempt < 2:
                    await asyncio.sleep(1 + attempt)
            return None

        async def cached_file_content(
            fetch_owner: str,
            fetch_repo: str,
            ref: str,
            path: str,
            max_size: int = 100_000,
        ) -> dict:
            if content_mode == "live":
                content_stats["live_requests"] += 1
                return await original_file_fetch(fetch_owner, fetch_repo, ref, path, max_size)
            cache_dir = CONTENT_SNAPSHOT_DIR / fixture["ref"]
            cache_dir.mkdir(parents=True, exist_ok=True)
            cache_key = hashlib.sha256(path.encode("utf-8")).hexdigest() + ".json"
            cache_path = cache_dir / cache_key
            if cache_path.exists():
                content_stats["cache_hits"] += 1
                return json.loads(cache_path.read_text(encoding="utf-8"))
            content_stats["cache_misses"] += 1
            if content_mode == "cache-only":
                return {"content": "", "size": 0, "ok": False, "skip_reason": "cache_miss"}
            content_stats["live_requests"] += 1
            url = (
                f"https://raw.githubusercontent.com/{fetch_owner}/{fetch_repo}/"
                f"{quote(ref, safe='')}/{quote(path, safe='/')}"
            )
            for attempt in range(3):
                try:
                    response = await content_client.get(url)
                    if response.status_code != 200:
                        return {"content": "", "size": 0, "ok": False, "skip_reason": "non_200", "status_code": response.status_code}
                    raw = response.content
                    if len(raw) > min(max_size, 100_000):
                        return {"content": "", "size": len(raw), "ok": False, "skip_reason": "oversized"}
                    try:
                        content = raw.decode("utf-8")
                    except UnicodeDecodeError:
                        return {"content": "", "size": len(raw), "ok": False, "skip_reason": "binary_non_utf8"}
                    value = {"content": content, "size": len(raw), "ok": True, "skip_reason": ""}
                    cache_path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
                    return value
                except httpx.RequestError:
                    if attempt == 2:
                        break
                    await asyncio.sleep(1 + attempt)
            return {"content": "", "size": 0, "ok": False, "skip_reason": "fetch_error"}

        analyze_module.fetch_github_metadata = pinned_metadata
        analyze_module.fetch_file_tree = capture_tree
        analyze_module.run_ai_analysis = retrying_ai_analysis
        file_reader_module.fetch_file_content = cached_file_content
        started = time.perf_counter()
        try:
            response = await analyze_module._analyze_repo_workflow(
                AnalyzeRequest(github_url=f"https://github.com/{fixture['repo']}"), None
            )
        finally:
            analyze_module.fetch_github_metadata = original_metadata
            analyze_module.fetch_file_tree = original_tree
            analyze_module.run_ai_analysis = original_ai_analysis
            file_reader_module.fetch_file_content = original_file_fetch
        latency_ms = int((time.perf_counter() - started) * 1000)
        result = response.model_dump(mode="json")
        known_paths = {
            path
            for item in captured_tree.get("tree", [])
            if item.get("type") == "blob" and (path := _normalise_path(item.get("path")))
        }
        if result.get("selected_files_count", 0) and not result.get("read_files_count", 0):
            raise RuntimeError(
                f"Invalid evaluation for {fixture['repo']}: selected files were not readable; "
                "check immutable raw-file network access before comparing results."
            )
        selected_count = int(result.get("selected_files_count", 0) or 0)
        read_count = int(result.get("read_files_count", 0) or 0)
        if selected_count >= 4 and read_count / selected_count < 0.75:
            raise RuntimeError(
                f"Invalid evaluation for {fixture['repo']}: only {read_count}/{selected_count} "
                "selected files were readable; transient network loss would distort the comparison."
            )
        if os.environ.get("OPENAI_API_KEY") and result.get("ai_analysis") is None:
            raise RuntimeError(
                f"Invalid evaluation for {fixture['repo']}: configured synthesis was unavailable; "
                "do not compare a partial run."
            )
        analysis_score = _score_analysis(fixture, result, known_paths, latency_ms)
        exact_path = next(
            (path for path in analysis_score["important_top12"] if _matches(path, fixture["gold_important_patterns"])),
            analysis_score["important_top12"][0] if analysis_score["important_top12"] else "README.md",
        )
        chat_cases = [
            await _chat_case(
                fixture=fixture,
                result=result,
                known_paths=known_paths,
                question=f"Explain this exact file path: {exact_path}",
                expected_patterns=[exact_path],
                answerable=True,
            ),
            await _chat_case(
                fixture=fixture,
                result=result,
                known_paths=known_paths,
                question=UNSUPPORTED_QUESTION,
                expected_patterns=[],
                answerable=False,
            ),
        ]
        row = {
            "repo": fixture["repo"],
            "category": fixture["category"],
            "ref": fixture["ref"],
            "analysis": analysis_score,
            "chat": chat_cases,
        }
        repo_rows.append(row)
        print(
            f"evaluated {fixture['repo']}: paths={analysis_score['valid_output_path_rate']:.3f} "
            f"important={analysis_score['important_precision']:.3f} latency={latency_ms}ms",
            flush=True,
        )

    analysis_rows = [row["analysis"] for row in repo_rows]
    chat_rows = [case for row in repo_rows for case in row["chat"]]
    answerable_rows = [case for case in chat_rows if case["answerable"]]
    unsupported_rows = [case for case in chat_rows if not case["answerable"]]
    summary = {
        "repositories_tested": len(repo_rows),
        "questions_tested": len(chat_rows),
        "valid_source_path_rate": _average(analysis_rows, "valid_output_path_rate"),
        "invalid_path_count": sum(len(row["invalid_output_paths"]) + len(row["invalid_claim_paths"]) for row in analysis_rows) + sum(len(row["invalid_answer_paths"]) for row in chat_rows),
        "important_file_precision": _average(analysis_rows, "important_precision"),
        "entry_point_accuracy": _average(analysis_rows, "entry_point_accuracy"),
        "start_here_usefulness": _average(analysis_rows, "start_here_usefulness"),
        "technology_stack_accuracy": _average(analysis_rows, "technology_accuracy"),
        "architecture_accuracy": _average(analysis_rows, "architecture_accuracy"),
        "project_purpose_accuracy": _average(analysis_rows, "project_purpose_accuracy"),
        "unsupported_claim_rate": round(
            statistics.fmean(
                float(
                    bool(row["invalid_answer_paths"])
                    or (not row["answerable"] and not row["unsupported_handling"])
                )
                for row in chat_rows
            ),
            4,
        ),
        "chat_grounding": _average(answerable_rows, "grounded"),
        "citation_relevance": _average(answerable_rows, "citation_relevance"),
        "unsupported_question_handling": _average(unsupported_rows, "unsupported_handling"),
        "average_analysis_latency_ms": round(statistics.fmean(row["analysis_latency_ms"] for row in analysis_rows)),
        "average_chat_latency_ms": round(statistics.fmean(row["latency_ms"] for row in chat_rows)),
        "average_chat_context_chars": round(statistics.fmean(row["context_chars"] for row in chat_rows)),
        "average_chat_payload_bytes": round(statistics.fmean(row["payload_bytes"] for row in chat_rows)),
        "max_chat_context_chars": max(row["context_chars"] for row in chat_rows),
        "max_chat_payload_bytes": max(row["payload_bytes"] for row in chat_rows),
        "low_value_top12_count": sum(row["low_value_top12_count"] for row in analysis_rows),
    }
    await content_client.aclose()
    artifact = {
        "label": label,
        "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "model": "configured production model (unchanged)",
        "content_mode": content_mode,
        "content_fetch": content_stats,
        "summary": summary,
        "repositories": repo_rows,
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    output_path = RESULTS_DIR / f"{label}.json"
    output_path.write_text(json.dumps(artifact, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"wrote {output_path}")


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("resolve")
    subparsers.add_parser("snapshot")
    run_parser = subparsers.add_parser("run")
    run_parser.add_argument("--label", required=True)
    run_parser.add_argument(
        "--content-mode",
        choices=("live", "cache-fill", "cache-only"),
        default="live",
        help="Keep live-network and immutable-content-cache latency explicitly separate.",
    )
    args = parser.parse_args()
    if args.command == "resolve":
        asyncio.run(_resolve_manifest())
    elif args.command == "snapshot":
        asyncio.run(_snapshot_trees())
    else:
        asyncio.run(_run(args.label, args.content_mode))


if __name__ == "__main__":
    main()
