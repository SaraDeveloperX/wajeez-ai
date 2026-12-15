"""Focused Arabic and mixed-language configured-model quality benchmark."""

from __future__ import annotations

import asyncio
import json
import math
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.analyzers.evidence import invalid_path_mentions
from app.api import chat as chat_module
from app.schemas.analyze_schema import (
    ChatHistoryMessage,
    ChatRepositoryIdentifier,
    ChatRequest,
)
from evaluation.configured_model_failure_audit import _context
from evaluation.expanded_chat_eval import _case_set, _fixture_data, _tokens

RESULTS_DIR = Path(__file__).with_name("results")

SPECS = (
    ("nestjs/typescript-starter", "entry", "وين يبدأ تشغيل المشروع؟", "entry_point"),
    ("vitejs/vite", "exact_file", "وش يصير داخل `packages/vite/src/node/cli.ts`؟", "exact_path"),
    ("nextjs/saas-starter", "exact_symbol", "وش وظيفة `RootLayout`؟", "exact_symbol"),
    ("fastapi/full-stack-fastapi-template", "routing", "كيف يتم تسجيل الـroutes وربطها بالـhandlers؟", "routing"),
    ("nextjs/saas-starter", "configuration", "وين يتم تحميل إعدادات البيئة؟", "configuration"),
    ("nestjs/typescript-starter", "technology", "وين يستخدم المشروع NestJS فعلياً؟", "technology_usage"),
    ("fastapi/full-stack-fastapi-template", "data_layer_partial", "كيف تنتقل البيانات من الـ API إلى قاعدة البيانات؟", "data_flow"),
    ("nextjs/saas-starter", "authentication", "كيف يتم تسجيل الدخول والمصادقة؟", "authentication"),
    ("psf/requests", "data_layer_partial", "وش نقدر نؤكد عن طبقة التخزين، ووش الجزء غير الواضح؟", "partial"),
    ("nestjs/typescript-starter", "unsupported", "هل المشروع يستخدم biometric authentication؟", "unsupported"),
    ("fastapi/full-stack-fastapi-template", "follow_up", "وش يستدعيه؟", "follow_up"),
    ("vitejs/vite", "technology", "كيف يستخدم Vite و TypeScript داخل التنفيذ؟", "technology_usage"),
    ("pnpm/pnpm", "exact_symbol", "وين يستخدم `isRootOnlyPatterns` ووش وظيفته؟", "exact_symbol"),
    ("django/djangoproject.com", "configuration", "أي ملف يتحكم في configuration وقت التشغيل؟", "configuration"),
    ("pallets/click", "routing", "كيف يصير command routing داخل Click؟", "routing"),
)


def _case_lookup(repo: str, data: dict, kind: str) -> dict:
    return next(case for case in _case_set(repo, data) if case["kind"] == kind)


async def run(label: str = "maximum_quality_arabic_mixed_final") -> dict:
    load_dotenv(BACKEND_ROOT / ".env", override=False)
    fixtures = json.loads(
        (BACKEND_ROOT / "evaluation/repositories.json").read_text(encoding="utf-8")
    )
    resolved_rows = json.loads(
        (BACKEND_ROOT / "evaluation/resolved_repositories.json").read_text(
            encoding="utf-8"
        )
    )
    fixture_by_repo = {row["repo"]: row for row in fixtures}
    resolved = {row["repo"]: row for row in resolved_rows}
    data_by_repo = {
        repo: await _fixture_data(fixture_by_repo[repo], resolved)
        for repo in sorted({spec[0] for spec in SPECS})
    }

    originals = {
        name: getattr(chat_module, name)
        for name in ("embed_texts", "search_chunks", "load_saved_analysis_context")
    }
    query_by_marker: dict[float, str] = {}
    active_chunks: list[dict] = []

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

    rows: list[dict] = []
    try:
        chat_module.embed_texts = fake_embed
        chat_module.search_chunks = local_search
        chat_module.load_saved_analysis_context = no_saved
        for repo, kind, question, category in SPECS:
            data = data_by_repo[repo]
            active_chunks = data["chunks"]
            case = _case_lookup(repo, data, kind)
            owner, name = repo.split("/", 1)
            history = []
            if kind == "follow_up":
                explicit = _case_lookup(repo, data, "exact_file")
                history = [
                    ChatHistoryMessage(
                        role="user",
                        content=f"كنا نتكلم عن {explicit['expected'][0]}",
                    )
                ]
            request = ChatRequest(
                question=question,
                repository=ChatRepositoryIdentifier(
                    owner=owner, name=name, full_name=repo
                ),
                analysis_context=_context(repo, data),
                recent_messages=history,
            )
            started = time.perf_counter()
            response = await chat_module.chat_with_repo(request, user_id=None)
            latency_ms = int((time.perf_counter() - started) * 1000)
            paths = [source.file_path for source in response.sources]
            expected = set(case["expected"])
            unsupported = case["class"] == "unsupported"
            honest = (
                response.answer
                in {
                    chat_module.UNSUPPORTED_ANSWER,
                    chat_module.ARABIC_UNSUPPORTED_ANSWER,
                }
                and not paths
                and response.grounding == "insufficient"
            )
            correct = honest and not paths if unsupported else bool(expected.intersection(paths))
            valid = all(path in data["known"] for path in paths)
            invalid = invalid_path_mentions(response.answer, data["known"])
            has_arabic = any("\u0600" <= char <= "\u06ff" for char in response.answer)
            rows.append({
                "repo": repo,
                "kind": kind,
                "category": category,
                "class": case["class"],
                "question": question,
                "answer": response.answer,
                "sources": paths,
                "expected_sources": case["expected"],
                "correct": correct,
                "valid_sources": valid,
                "unsupported_claims": invalid,
                "arabic_answer": has_arabic if not unsupported else None,
                "partial_answer_quality": (
                    correct and response.grounding in {"partial", "strong"}
                    if case["class"] == "partial" else None
                ),
                "unsupported_handling": honest and not paths if unsupported else None,
                "mode": response.mode,
                "grounding": response.grounding,
                "warnings": response.warnings,
                "latency_ms": latency_ms,
                "answer_chars": len(response.answer),
            })
    finally:
        for name, value in originals.items():
            setattr(chat_module, name, value)

    def category_accuracy(name: str) -> float | None:
        selected = [row for row in rows if row["category"] == name]
        return statistics.fmean(float(row["correct"]) for row in selected) if selected else None

    partial = [row for row in rows if row["class"] == "partial"]
    unsupported = [row for row in rows if row["class"] == "unsupported"]
    latencies = [row["latency_ms"] for row in rows]
    summary = {
        "questions": len(rows),
        "overall_correctness": statistics.fmean(float(row["correct"]) for row in rows),
        "exact_path_accuracy": category_accuracy("exact_path"),
        "exact_symbol_accuracy": category_accuracy("exact_symbol"),
        "configuration_accuracy": category_accuracy("configuration"),
        "technology_accuracy": category_accuracy("technology_usage"),
        "routing_accuracy": category_accuracy("routing"),
        "entry_point_accuracy": category_accuracy("entry_point"),
        "authentication_accuracy": category_accuracy("authentication"),
        "data_flow_accuracy": category_accuracy("data_flow"),
        "follow_up_accuracy": category_accuracy("follow_up"),
        "partial_answer_quality": statistics.fmean(
            float(row["partial_answer_quality"]) for row in partial
        ) if partial else None,
        "unsupported_handling": statistics.fmean(
            float(row["unsupported_handling"]) for row in unsupported
        ) if unsupported else None,
        "invalid_path_count": sum(not row["valid_sources"] for row in rows),
        "unsupported_claims": sum(len(row["unsupported_claims"]) for row in rows),
        "arabic_response_rate": statistics.fmean(
            float(row["arabic_answer"])
            for row in rows if row["arabic_answer"] is not None
        ),
        "average_latency_ms": round(statistics.fmean(latencies)),
        "p50_latency_ms": round(statistics.median(latencies)),
        "p95_latency_ms": sorted(latencies)[max(0, math.ceil(0.95 * len(latencies)) - 1)],
        "max_latency_ms": max(latencies),
        "average_answer_chars": round(
            statistics.fmean(row["answer_chars"] for row in rows)
        ),
    }
    artifact = {
        "label": label,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "model": "configured production model (unchanged)",
        "summary": summary,
        "cases": rows,
    }
    output = RESULTS_DIR / f"{label}.json"
    output.write_text(
        json.dumps(artifact, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    print(f"wrote {output}")
    return artifact


if __name__ == "__main__":
    asyncio.run(run())
