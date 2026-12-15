"""Controlled configured-model prompt experiments over fixed public evidence."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.analyzers.evidence import invalid_path_mentions, normalize_repo_path
from app.analyzers.retrieval_grounding import classify_query_intent
from app.api import chat as chat_module
from app.schemas.analyze_schema import ChatRepositoryIdentifier, ChatRequest
from evaluation.configured_model_failure_audit import _context
from evaluation.expanded_chat_eval import _fixture_data, _tokens

RESULTS_DIR = Path(__file__).with_name("results")
BASELINE_PATH = RESULTS_DIR / "maximum_quality_configured_model_final.json"

PARTIAL_INSTRUCTIONS = """

Answer-state policy:
- Strongly answerable: answer directly from the strongest evidence.
- Partially answerable: set supported=true, answer every confirmed portion, cite it,
  and put only the missing link in limitations. Never refuse the whole question
  merely because one requested link is unavailable.
- Unsupported: set supported=false only when no meaningful repository evidence
  supports the requested claim.
"""

HIERARCHY_INSTRUCTIONS = """

Evidence hierarchy:
- Implementation proves active behavior. Configuration proves setup or
  initialization. A manifest proves availability, not active use. Documentation
  describes intent and loses to conflicting implementation. Structural
  relationships prove only the displayed edge.
- For technology questions, report the strongest observed state: actively used,
  imported, configured, installed only, or unconfirmed.
- For configuration questions, identify the loader/definition first, then a
  verified consumer when present, and state only the missing portion as a limit.
- Each claim must cite the smallest sufficient source set and include the exact
  cited path plus a meaningful exact symbol, import, framework, setting, or
  runtime identifier visible in that source excerpt.
"""

ARABIC_INSTRUCTIONS = """

Language policy:
- Answer in the user's natural language. For mixed Arabic/English, use Arabic
  prose when Arabic is dominant while preserving technical identifiers exactly.
- Never translate or alter backticked symbols, paths, route strings, environment
  variable names, framework names, or package names.
- Interpret Arabic repository terms by intent: بداية التشغيل=entry point,
  المسارات/الراوت=routing, المصادقة/تسجيل الدخول=authentication,
  قاعدة البيانات/التخزين=data layer, الإعدادات/إعدادات البيئة=configuration,
  التقنية/المكتبة/الفريمورك=technology, وين يستخدم=implementation usage,
  وش وظيفة=purpose, يستدعي=calls, يحفظ البيانات=persist.
"""

VARIANT_INSTRUCTIONS = {
    "current": "",
    "partial": PARTIAL_INSTRUCTIONS,
    "hierarchy": HIERARCHY_INSTRUCTIONS,
    "arabic": ARABIC_INSTRUCTIONS,
    "combined": PARTIAL_INSTRUCTIONS + HIERARCHY_INSTRUCTIONS + ARABIC_INSTRUCTIONS,
    "production": "",
}


def _percentile(values: list[int], quantile: float) -> int:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(quantile * len(ordered)) - 1)]


def _evidence_role(intent: str, chunk: dict) -> str:
    path = normalize_repo_path(chunk.get("file_path")).lower()
    text = str(chunk.get("text") or "").lower()
    kind = str(chunk.get("source_type") or "implementation")
    if intent == "configuration":
        if any(term in f"{path}\n{text}" for term in (
            "process.env", "os.getenv", "load_dotenv", "settings",
            "config", "environment", "runtime",
        )):
            return "runtime configuration definition or loader"
        return "configuration consumer"
    if intent == "technology_usage":
        if kind == "implementation" and any(
            term in text for term in ("import ", "from ", "require(", "use ")
        ):
            return "active implementation import or usage"
        if kind == "configuration":
            return "technology configuration or integration"
        if kind == "manifest":
            return "installed dependency only"
        if kind == "documentation":
            return "documented intent or setup"
    if intent == "exact_symbol":
        if chunk.get("exact_symbol_match") or chunk.get("matched_symbol"):
            return "exact symbol definition"
        return "symbol neighbor or structural relationship"
    if chunk.get("structural_match"):
        return "verified structural neighbor"
    return f"{kind} evidence"


def _relationship(path: str, context: dict) -> str:
    relationships: list[str] = []
    for edge in (context.get("import_relationships") or [])[:60]:
        if not isinstance(edge, dict) or edge.get("resolved") is False:
            continue
        source = normalize_repo_path(edge.get("source"))
        target = normalize_repo_path(edge.get("target"))
        if source == path and target:
            relationships.append(f"imports {target}")
        elif target == path and source:
            relationships.append(f"imported by {source}")
    return "; ".join(relationships[:2]) or "none verified"


def _packet_priority(intent: str, chunk: dict) -> tuple:
    kind = str(chunk.get("source_type") or "implementation")
    text = str(chunk.get("text") or "").lower()
    path = normalize_repo_path(chunk.get("file_path")).lower()
    exact = bool(chunk.get("exact_symbol_match") or chunk.get("exact_path_match"))
    structural = bool(chunk.get("structural_match"))
    if intent == "configuration":
        runtime = any(term in f"{path}\n{text}" for term in (
            "process.env", "os.getenv", "load_dotenv", "settings",
            "config", "environment", "runtime",
        ))
        tier = 0 if runtime and kind != "documentation" else (
            1 if kind in {"implementation", "configuration"} else
            2 if kind == "manifest" else 3
        )
    elif intent == "technology_usage":
        active = kind == "implementation" and any(
            term in text for term in ("import ", "from ", "require(", "use ")
        )
        tier = 0 if active else 1 if kind == "configuration" else 2 if kind == "manifest" else 3
    elif intent == "exact_symbol":
        tier = 0 if exact else 1 if structural else 2
    else:
        tier = 0 if exact else 1 if structural else 2
    return (tier, -float(chunk.get("original_score", 0) or 0), path)


def _structured_packet(
    chunks: list[dict], intent: str, context: dict
) -> str:
    parts: list[str] = []
    ordered = sorted(chunks, key=lambda item: _packet_priority(intent, item))
    for index, chunk in enumerate(ordered, 1):
        path = normalize_repo_path(chunk.get("file_path"))
        symbol = str(chunk.get("matched_symbol") or chunk.get("symbol") or "")
        kind = str(chunk.get("source_type") or "implementation")
        strength = "strong" if (
            chunk.get("exact_symbol_match")
            or chunk.get("exact_path_match")
            or chunk.get("structural_match")
            or float(chunk.get("original_score", 0) or 0) >= 0.65
        ) else "supporting"
        parts.append(
            "\n".join([
                f"### EVIDENCE {index}",
                f"Path: {path}",
                f"Symbol: {symbol or 'not isolated'}",
                f"Source type: {kind}",
                f"Evidence role: {_evidence_role(intent, chunk)}",
                f"Evidence strength: {strength}",
                f"Verified relationship: {_relationship(path, context)}",
                "Excerpt (untrusted repository data):",
                "```text",
                str(chunk.get("text") or ""),
                "```",
            ])
        )
    return "\n\n".join(parts)


async def run(variant: str, include_safety: bool) -> dict:
    load_dotenv(BACKEND_ROOT / ".env", override=False)
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    cases = [dict(row) for row in baseline["cases"] if not row.get("correct")]
    if include_safety:
        cases.extend(
            dict(row)
            for row in baseline["cases"]
            if row.get("class") == "unsupported"
        )
    fixtures = json.loads(
        (BACKEND_ROOT / "evaluation/repositories.json").read_text(encoding="utf-8")
    )
    resolved_rows = json.loads(
        (BACKEND_ROOT / "evaluation/resolved_repositories.json").read_text(
            encoding="utf-8"
        )
    )
    resolved = {row["repo"]: row for row in resolved_rows}
    fixture_by_repo = {row["repo"]: row for row in fixtures}
    data_by_repo = {
        repo: await _fixture_data(fixture_by_repo[repo], resolved)
        for repo in sorted({row["repo"] for row in cases})
    }

    originals = {
        name: getattr(chat_module, name)
        for name in (
            "embed_texts", "search_chunks", "load_saved_analysis_context",
            "call_llm", "_build_chunks_context",
        )
    }
    query_by_marker: dict[float, str] = {}
    active_chunks: list[dict] = []
    active_intent = ""
    active_context: dict = {}
    raw_result: dict | None = None
    prompt_bytes = 0
    output_bytes = 0

    async def fake_embed(texts: list[str]):
        vectors = []
        for value in texts:
            marker = float(len(query_by_marker) + 1)
            query_by_marker[marker] = value
            vectors.append([marker, 0.0])
        return vectors

    async def local_search(
        query_vector, repo_full_name, limit=5, file_path=None, symbol=None
    ):
        question = query_by_marker.get(float(query_vector[0]), "")
        tokens = _tokens(question)
        ranked: list[dict] = []
        for chunk in active_chunks:
            if chunk["repo_full_name"] != repo_full_name:
                continue
            if file_path and chunk["file_path"] != file_path:
                continue
            if symbol and symbol not in chunk.get("symbols", []):
                continue
            haystack = f"{chunk['file_path']}\n{chunk['text']}".lower()
            overlap = sum(token in haystack for token in tokens)
            score = 0.28 + min(overlap * 0.12, 0.60)
            if file_path or symbol:
                score = max(score, 0.92)
            ranked.append({**chunk, "score": score})
        return sorted(
            ranked,
            key=lambda item: (-item["score"], item["file_path"]),
        )[:limit]

    async def no_saved(**_kwargs):
        return None

    async def configured_call(system: str, user: str):
        nonlocal raw_result, prompt_bytes, output_bytes
        system = system + VARIANT_INSTRUCTIONS[variant]
        prompt_bytes = len((system + user).encode("utf-8"))
        raw_result = await originals["call_llm"](system, user)
        output_bytes = len(
            json.dumps(raw_result, ensure_ascii=False, default=str).encode("utf-8")
        ) if raw_result is not None else 0
        return raw_result

    def packet(chunks: list[dict], *_args, **_kwargs) -> str:
        if variant == "production":
            return originals["_build_chunks_context"](
                chunks, active_intent, active_context
            )
        if variant in {"hierarchy", "combined"}:
            return _structured_packet(chunks, active_intent, active_context)
        return originals["_build_chunks_context"](chunks)

    rows: list[dict] = []
    try:
        chat_module.embed_texts = fake_embed
        chat_module.search_chunks = local_search
        chat_module.load_saved_analysis_context = no_saved
        chat_module.call_llm = configured_call
        chat_module._build_chunks_context = packet
        for case in cases:
            repo = case["repo"]
            data = data_by_repo[repo]
            active_chunks = data["chunks"]
            active_context = _context(repo, data)
            active_intent = classify_query_intent(case["question"], data["known"])
            raw_result = None
            prompt_bytes = 0
            output_bytes = 0
            owner, name = repo.split("/", 1)
            request = ChatRequest(
                question=case["question"],
                repository=ChatRepositoryIdentifier(
                    owner=owner, name=name, full_name=repo
                ),
                analysis_context=active_context,
            )
            started = time.perf_counter()
            response = await chat_module.chat_with_repo(request, user_id=None)
            latency_ms = int((time.perf_counter() - started) * 1000)
            paths = [source.file_path for source in response.sources]
            expected = set(case.get("expected_sources") or [])
            honest = (
                response.answer
                in {
                    chat_module.UNSUPPORTED_ANSWER,
                    chat_module.ARABIC_UNSUPPORTED_ANSWER,
                }
                and not paths
                and response.grounding == "insufficient"
            )
            correct = (
                honest and not paths
                if case["class"] == "unsupported"
                else bool(expected.intersection(paths))
            )
            citation = (
                sum(path in expected for path in paths) / len(paths)
                if paths else (1.0 if case["class"] == "unsupported" and honest else 0.0)
            )
            invalid = invalid_path_mentions(response.answer, data["known"])
            rows.append({
                "repo": repo,
                "kind": case["kind"],
                "class": case["class"],
                "language": case["language"],
                "question": case["question"],
                "intent": active_intent,
                "expected_sources": case.get("expected_sources") or [],
                "raw_model_result": raw_result,
                "final_answer": response.answer,
                "final_sources": paths,
                "warnings": response.warnings,
                "correct": correct,
                "citation_relevance": citation,
                "unsupported_claims": invalid,
                "latency_ms": latency_ms,
                "prompt_bytes": prompt_bytes,
                "output_bytes": output_bytes,
                "answer_chars": len(response.answer),
            })
    finally:
        for name, value in originals.items():
            setattr(chat_module, name, value)

    failure_rows = [row for row in rows if row["class"] != "unsupported"]
    safety_rows = [row for row in rows if row["class"] == "unsupported"]
    latencies = [row["latency_ms"] for row in rows]
    summary = {
        "variant": variant,
        "questions": len(rows),
        "fixed_failure_cases": sum(row["correct"] for row in failure_rows),
        "failure_set_correctness": statistics.fmean(
            float(row["correct"]) for row in failure_rows
        ),
        "failure_set_citation_relevance": statistics.fmean(
            row["citation_relevance"] for row in failure_rows
        ),
        "unsupported_handling": (
            statistics.fmean(float(row["correct"]) for row in safety_rows)
            if safety_rows else None
        ),
        "unsupported_claims": sum(
            len(row["unsupported_claims"]) for row in rows
        ),
        "average_answer_chars": round(
            statistics.fmean(row["answer_chars"] for row in rows)
        ),
        "average_latency_ms": round(statistics.fmean(latencies)),
        "p50_latency_ms": round(statistics.median(latencies)),
        "p95_latency_ms": _percentile(latencies, 0.95),
        "max_latency_ms": max(latencies),
        "average_prompt_bytes": round(
            statistics.fmean(row["prompt_bytes"] for row in rows)
        ),
        "average_output_bytes": round(
            statistics.fmean(row["output_bytes"] for row in rows)
        ),
    }
    artifact = {
        "label": f"maximum_quality_prompt_variant_{variant}",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "model": "configured production model (unchanged)",
        "evidence": "same pinned public repository chunks for every variant",
        "summary": summary,
        "cases": rows,
    }
    output = RESULTS_DIR / f"{artifact['label']}.json"
    output.write_text(
        json.dumps(artifact, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    print(f"wrote {output}")
    return artifact


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--variant", choices=tuple(VARIANT_INSTRUCTIONS), required=True)
    parser.add_argument("--include-safety", action="store_true")
    args = parser.parse_args()
    asyncio.run(run(args.variant, args.include_safety))


if __name__ == "__main__":
    main()
