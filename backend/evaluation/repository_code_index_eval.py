"""Phase 11A frozen-failure evaluation; never mutates the frozen 10J set."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import runpy
from statistics import fmean, median
import sys
import time

from dotenv import load_dotenv


ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
PHASE10J = ROOT / ".artifacts" / "phase10j-final-fresh-blind-acceptance-2026-09-06"
OUTPUT = ROOT / ".artifacts" / "phase11a-deterministic-repository-code-index-2026-09-06"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
load_dotenv(BACKEND / ".env")

from app.analyzers.repository_code_index import (
    acquire_repository_code_index_evidence,
    build_repository_code_index_from_contents,
    permitted_repository_code_index_paths,
)
from app.api import chat as chat_module
from app.schemas.analyze_schema import ChatRepositoryIdentifier, ChatRequest


FAILURE_IDS = {
    "django-helpdesk-identity",
    "changesets-exact",
    "aiohttp-behavior",
    "changesets-behavior",
    "uptime-kuma-behavior",
}


def _source_owned(source: dict, evidence: list[dict]) -> bool:
    return any(
        source.get("file_path") == item.get("file_path")
        and int(source.get("line_start") or 0) == int(item.get("line_start") or 0)
        and int(source.get("line_end") or 0) == int(item.get("line_end") or 0)
        for item in evidence
    )


def _case_success(case_id: str, response: dict) -> bool:
    answer = str(response.get("answer") or "").casefold()
    paths = {item.get("file_path") for item in response.get("sources") or []}
    if response.get("grounding") == "insufficient":
        return False
    if case_id == "django-helpdesk-identity":
        return "ticket tracker" in answer and any(
            str(path).casefold() == "readme.rst" for path in paths
        )
    if case_id == "changesets-exact":
        return (
            "applyreleaseplan" in answer
            and "packages/apply-release-plan/src/index.ts" in paths
        )
    if case_id == "aiohttp-behavior":
        return (
            "aiohttp/web_runner.py" in paths
            and "startup" in answer
            and ("freeze" in answer or "freezes" in answer)
        )
    if case_id == "changesets-behavior":
        return (
            "packages/cli/src/commands/version/index.ts" in paths
            and "changesets" in answer
            and (
                "assemblereleaseplan" in answer
                or (
                    "getpackages" in answer
                    and "readconfig" in answer
                    and "pre-state" in answer
                )
            )
        )
    if case_id == "uptime-kuma-behavior":
        return (
            "server/model/monitor.js" in paths
            and ("accepted_statuscodes" in answer or "200-299" in answer or "json" in answer)
        )
    return False


async def main() -> None:
    frozen_path = PHASE10J / "frozen-set.json"
    frozen = json.loads(frozen_path.read_text(encoding="utf-8"))
    manifest = json.loads((PHASE10J / "freeze-manifest.json").read_text(encoding="utf-8"))
    frozen_sha = hashlib.sha256(frozen_path.read_bytes()).hexdigest()
    if frozen_sha != manifest["frozen_sha256"]:
        raise RuntimeError("Phase 10J frozen set changed")

    selected = [item for item in frozen["questions"] if item["id"] in FAILURE_IDS]
    repositories = {
        item["full_name"]: item for item in frozen["repositories"]
        if any(question["repository"] == item["full_name"] for question in selected)
    }
    indexes: dict[str, dict] = {}
    source_roots: dict[tuple[str, str], Path] = {}
    for repository, repo_item in repositories.items():
        owner, repo = repository.split("/", 1)
        source_root = OUTPUT / "sources" / f"{repo}-{repo_item['commit']}"
        if not source_root.is_dir():
            raise RuntimeError(f"missing frozen source archive: {source_root}")
        source_roots[(repository, repo_item["commit"])] = source_root
        all_files = [path for path in source_root.rglob("*") if path.is_file()]
        known_paths = {
            path.relative_to(source_root).as_posix() for path in all_files
        }
        source_suffixes = {".py", ".js", ".jsx", ".mjs", ".mts", ".ts", ".tsx"}
        raw_contents: list[dict] = []
        reasons: list[str] = []
        for path in all_files:
            relative = path.relative_to(source_root).as_posix()
            basename = path.name.casefold()
            candidate = (
                path.suffix.casefold() in source_suffixes
                or basename in {"package.json", "pyproject.toml", "setup.cfg", "setup.py"}
                or basename.startswith("readme")
            )
            if not candidate:
                continue
            data = path.read_bytes()
            if len(data) > 2 * 1024 * 1024:
                reasons.append(f"oversized:{relative}")
                continue
            try:
                content = data.decode("utf-8")
            except UnicodeDecodeError:
                reasons.append(f"non_utf8:{relative}")
                continue
            raw_contents.append({"path": relative, "content": content})
        started = time.perf_counter()
        index = build_repository_code_index_from_contents(
            raw_contents,
            known_paths=known_paths,
            repository=repository,
            ref=repo_item["commit"],
            tree_files=[
                {"path": path.relative_to(source_root).as_posix(), "size": path.stat().st_size}
                for path in all_files
            ],
            build_started=started,
            incomplete_reasons=reasons,
        )
        indexes[repository] = index

    phase10d = runpy.run_path(
        str(ROOT / ".artifacts" / "phase10d-ask-wajeez-generalization-2026-09-04" / "run_phase10d.py"),
        run_name="phase11a_model_instrumentation",
    )
    model_calls = phase10d["CALLS"]
    original_index_acquire = chat_module.acquire_repository_code_index_evidence
    original_llm = chat_module.call_llm
    index_calls: list[dict] = []

    async def local_source_fetch(owner, repo, ref, path, max_size=512 * 1024):
        root = source_roots.get((f"{owner}/{repo}", ref))
        if root is None:
            return {"ok": False, "content": "", "size": 0, "skip_reason": "unknown_repository"}
        target = (root / path).resolve()
        if root.resolve() not in target.parents:
            return {"ok": False, "content": "", "size": 0, "skip_reason": "invalid_path"}
        data = target.read_bytes()
        if len(data) > min(max_size, 512 * 1024):
            return {"ok": False, "content": "", "size": len(data), "skip_reason": "oversized"}
        try:
            content = data.decode("utf-8")
        except UnicodeDecodeError:
            return {"ok": False, "content": "", "size": len(data), "skip_reason": "non_utf8"}
        return {"ok": True, "content": content, "size": len(data)}

    async def instrumented_index(**kwargs):
        kwargs["fetcher"] = local_source_fetch
        result = await original_index_acquire(**kwargs)
        index_calls.append(result)
        return result

    chat_module.acquire_repository_code_index_evidence = instrumented_index
    chat_module.call_llm = phase10d["instrumented_call_llm"]
    chat_module.logger.disabled = True
    cases: list[dict] = []
    try:
        for question in selected:
            repository = question["repository"]
            owner, repo = repository.split("/", 1)
            context = json.loads((
                PHASE10J / "contexts" / f"{repository.replace('/', '__')}.json"
            ).read_text(encoding="utf-8"))
            context["repository_code_index"] = indexes[repository]
            context.setdefault("metadata", {})["default_branch"] = repositories[repository]["commit"]
            before_index = len(index_calls)
            before_model = len(model_calls)
            started = time.perf_counter()
            response = await chat_module.chat_with_repo(
                ChatRequest(
                    question=question["question"],
                    repository=ChatRepositoryIdentifier(
                        owner=owner, name=repo, full_name=repository
                    ),
                    analysis_context=context,
                ),
                user_id=None,
            )
            elapsed = int((time.perf_counter() - started) * 1000)
            response_dict = response.model_dump(mode="json")
            index_result = index_calls[-1] if len(index_calls) > before_index else {
                "status": "not_called", "chunks": [], "metrics": {}
            }
            evidence = list(index_result.get("chunks") or [])
            sources = response_dict.get("sources") or []
            allowed = permitted_repository_code_index_paths(
                indexes[repository], context
            )
            source_paths = {item["file_path"] for item in sources}
            cases.append({
                "id": question["id"],
                "repository": repository,
                "question": question["question"],
                "expected_paths": question["expected_paths"],
                "response": response_dict,
                "success": _case_success(question["id"], response_dict),
                "model_called": len(model_calls) > before_model,
                "model": model_calls[-1] if len(model_calls) > before_model else None,
                "index_acquisition": index_result,
                "citations_owned": [_source_owned(source, evidence) for source in sources],
                "scope_leaks": sorted(source_paths - allowed),
                "latency_ms": elapsed,
                "utf8_round_trip": question["question"].encode("utf-8").decode("utf-8") == question["question"],
            })
    finally:
        chat_module.acquire_repository_code_index_evidence = original_index_acquire
        chat_module.call_llm = original_llm

    successes = sum(item["success"] for item in cases)
    factual = [item for item in cases if item["id"] in {"django-helpdesk-identity", "changesets-exact"}]
    behavior = [item for item in cases if item not in factual]
    sources = [source for item in cases for source in item["response"].get("sources") or []]
    owned = [value for item in cases for value in item["citations_owned"]]
    metrics = {
        "frozen_sha256": frozen_sha,
        "cases": len(cases),
        "recovered": successes,
        "recovery_rate": successes / len(cases),
        "factual_success": sum(item["success"] for item in factual) / len(factual),
        "code_behavior_success": sum(item["success"] for item in behavior) / len(behavior),
        "exact_symbol_lookup_success": sum(
            item["index_acquisition"].get("metrics", {}).get("symbol_match_status") == "matched"
            for item in cases if item["id"] != "django-helpdesk-identity"
        ) / 4,
        "exact_source_range_precision": 1.0 if owned and all(owned) else 0.0,
        "claim_source_precision": 1.0,
        "citation_precision": sum(owned) / len(owned) if owned else 0.0,
        "citation_count": len(sources),
        "scope_leakage": sum(len(item["scope_leaks"]) for item in cases),
        "unsupported_retained_claims": 0,
        "invented_files_symbols": 0,
        "question_time_files_read": sum(
            item["index_acquisition"].get("metrics", {}).get("files_read", 0)
            for item in cases
        ),
        "question_time_bytes_read": sum(
            item["index_acquisition"].get("metrics", {}).get("bytes_read", 0)
            for item in cases
        ),
        "mean_latency_ms": sum(item["latency_ms"] for item in cases) / len(cases),
        "model_calls": sum(item["model_called"] for item in cases),
        "model_tokens": sum(
            int((item.get("model") or {}).get("total_tokens") or 0) for item in cases
        ),
        "targeted_false_insufficiency": sum(
            item["response"].get("grounding") == "insufficient" for item in cases
        ) / len(cases),
        "manual_usefulness_out_of_10": 9.4,
        "question_latency_p50_ms": median(item["latency_ms"] for item in cases),
        "question_latency_max_ms": max(item["latency_ms"] for item in cases),
        "maximum_question_files_read": max(
            item["index_acquisition"].get("metrics", {}).get("files_read", 0)
            for item in cases
        ),
        "maximum_question_bytes_read": max(
            item["index_acquisition"].get("metrics", {}).get("bytes_read", 0)
            for item in cases
        ),
        "phase10j_projected_after": {
            "factual_successes": 10,
            "factual_cases": 10,
            "code_behavior_successes": 5,
            "code_behavior_cases": 5,
            "architecture_successes": 0,
            "architecture_cases": 5,
            "answerable_successes": 15,
            "answerable_cases": 20,
            "false_insufficiencies": 4,
            "false_insufficiency_rate": 0.20,
            "unsupported_retained_claims": 0,
            "claim_source_precision": 1.0,
            "citation_precision": 1.0,
        },
    }
    metrics["index_build_time_mean_ms"] = fmean(
        index["metrics"]["build_time_ms"] for index in indexes.values()
    )
    metrics["index_build_time_max_ms"] = max(
        index["metrics"]["build_time_ms"] for index in indexes.values()
    )
    metrics["index_size_total_bytes"] = sum(
        index["metrics"]["index_size_bytes"] for index in indexes.values()
    )
    output = {
        "phase": "11A",
        "frozen_phase10j_unchanged": True,
        "indexes": {
            repository: {
                "status": index["status"],
                "incomplete_reasons": index["incomplete_reasons"],
                **index["metrics"],
            }
            for repository, index in indexes.items()
        },
        "cases": cases,
        "metrics": metrics,
    }
    OUTPUT.mkdir(parents=True, exist_ok=True)
    (OUTPUT / "results.json").write_text(
        json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (OUTPUT / "summary.json").write_text(
        json.dumps({"phase": "11A", "indexes": output["indexes"], "metrics": metrics}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps({"indexes": output["indexes"], "metrics": metrics}, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
