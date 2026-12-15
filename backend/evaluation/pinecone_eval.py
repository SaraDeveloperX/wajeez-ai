"""Safe live OpenAI-embedding and Pinecone retrieval evaluation."""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.analyzers.grounded_chunker import build_grounded_chunks
from app.analyzers.retrieval_grounding import (
    classify_query_intent,
    merge_chunks,
    rerank_chunks,
    select_chunks,
    structural_path_hints,
)
from app.services.embedding_service import embed_texts
from app.services.pinecone_service import (
    delete_repo_chunks,
    search_chunks,
    upsert_chunks,
)

RESULTS_DIR = Path(__file__).with_name("results")


def _files(version: int) -> list[dict]:
    service_body = (
        "export async function loadAccount(id: string) {\n"
        "  return findAccount(id)\n}\n"
        if version == 1
        else
        "export async function loadAccount(id: string) {\n"
        "  return findActiveAccount(id)\n}\n"
    )
    files = [
        {
            "path": "README.md",
            "language_hint": "markdown",
            "content": (
                "# Evaluation app\nLegacy planning text mentions biometric login, "
                "but the current implementation uses bearer tokens."
            ),
        },
        {
            "path": "src/main.ts",
            "language_hint": "typescript",
            "content": (
                "import { createApp } from './app'\n"
                "const app = createApp()\napp.listen(3000)\n"
            ),
        },
        {
            "path": "src/app.ts",
            "language_hint": "typescript",
            "content": (
                "import { registerRoutes } from './routes'\n"
                "export function createApp() {\n"
                "  const app = new WebApplication()\n"
                "  registerRoutes(app)\n  return app\n}\n"
            ),
        },
        {
            "path": "src/routes.ts",
            "language_hint": "typescript",
            "content": (
                "import { verifyBearerToken } from './auth'\n"
                "import { loadAccount } from './service'\n"
                "export function registerRoutes(app: WebApplication) {\n"
                "  app.get('/accounts/:id', verifyBearerToken, loadAccount)\n}\n"
            ),
        },
        {
            "path": "src/auth.ts",
            "language_hint": "typescript",
            "content": (
                "export function verifyBearerToken(request: Request) {\n"
                "  return request.headers.authorization?.startsWith('Bearer ')\n}\n"
            ),
        },
        {
            "path": "src/service.ts",
            "language_hint": "typescript",
            "content": "import { findAccount, findActiveAccount } from './db'\n" + service_body,
        },
        {
            "path": "src/db.ts",
            "language_hint": "typescript",
            "content": (
                "export function findAccount(id: string) { return database.accounts.find(id) }\n"
                "export function findActiveAccount(id: string) { return database.accounts.findActive(id) }\n"
            ),
        },
        {
            "path": "config/runtime.ts",
            "language_hint": "typescript",
            "content": "export const port = Number(process.env.PORT || 3000)\n",
        },
    ]
    if version == 1:
        files.append(
            {
                "path": "src/legacy.ts",
                "language_hint": "typescript",
                "content": "export const obsoleteEvaluationMarker = 'old-only-vector'\n",
            }
        )
    return files


def _other_repo_files() -> list[dict]:
    return [{
        "path": "src/private.ts",
        "language_hint": "typescript",
        "content": "export function unrelatedInventorySecret() { return 'other-repo-only' }",
    }]


async def _wait_search(
    vector: list[float], repo: str, *, file_path: str | None = None,
    symbol: str | None = None, attempts: int = 8,
) -> list[dict]:
    for attempt in range(attempts):
        rows = await search_chunks(
            vector, repo, limit=10, file_path=file_path, symbol=symbol
        )
        if rows:
            return rows
        if attempt + 1 < attempts:
            await asyncio.sleep(2)
    return []


async def run(label: str) -> dict:
    load_dotenv(BACKEND_ROOT / ".env", override=False)
    run_id = uuid.uuid4().hex
    repo_a = f"wajeez-eval-{run_id}/repository-a"
    repo_b = f"wajeez-eval-{run_id}/repository-b"
    started = time.perf_counter()
    cleanup = {"repository_a": False, "repository_b": False}
    result: dict = {
        "label": label,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "isolation": "unique evaluation-only repo_full_name filters",
        "questions": [],
    }
    try:
        chunks_a_v1 = build_grounded_chunks(_files(1), repo_a)
        chunks_b = build_grounded_chunks(_other_repo_files(), repo_b)
        embeddings = await embed_texts(
            [chunk["text"] for chunk in chunks_a_v1 + chunks_b]
        )
        if not embeddings or len(embeddings) != len(chunks_a_v1 + chunks_b):
            raise RuntimeError("embedding generation failed")
        split = len(chunks_a_v1)
        await delete_repo_chunks(repo_a)
        await delete_repo_chunks(repo_b)
        upsert_a = await upsert_chunks(chunks_a_v1, embeddings[:split])
        upsert_b = await upsert_chunks(chunks_b, embeddings[split:])
        duplicate_upsert = await upsert_chunks(chunks_a_v1, embeddings[:split])
        if upsert_a != len(chunks_a_v1) or upsert_b != len(chunks_b):
            raise RuntimeError("Pinecone upsert count mismatch")

        config_index = next(
            index for index, chunk in enumerate(chunks_a_v1)
            if chunk["file_path"] == "config/runtime.ts"
        )
        config_probe = await _wait_search(
            embeddings[config_index],
            repo_a,
            file_path="config/runtime.ts",
            attempts=4,
        )
        config_unfiltered_probe = await _wait_search(
            embeddings[config_index], repo_a, attempts=4
        )
        result["configuration_probe"] = {
            "filtered_paths": [row.get("file_path") for row in config_probe],
            "unfiltered_paths": [
                row.get("file_path") for row in config_unfiltered_probe
            ],
        }

        cases = [
            ("exact_path", "Explain src/app.ts", "src/app.ts", None, {"src/app.ts"}),
            ("exact_symbol", "What does createApp do?", None, "createApp", {"src/app.ts"}),
            ("architecture", "How is the application architecture connected?", None, None, {"src/main.ts", "src/app.ts", "src/routes.ts"}),
            ("routing", "Where are account routes registered?", None, None, {"src/routes.ts"}),
            ("authentication", "How is authentication implemented?", None, None, {"src/auth.ts", "src/routes.ts"}),
            ("data_flow", "How does account data flow from route to database?", None, None, {"src/routes.ts", "src/service.ts", "src/db.ts"}),
            ("configuration", "Where is runtime configuration loaded?", None, None, {"config/runtime.ts"}),
            ("important_file", "Which file composes the application?", None, None, {"src/app.ts"}),
            ("unsupported_feature", "Is retina scanning implemented?", None, None, set()),
            ("readme_conflict", "Does implementation confirm biometric login?", None, None, {"README.md", "src/auth.ts"}),
            ("two_file", "How does createApp connect to registerRoutes?", None, None, {"src/app.ts", "src/routes.ts"}),
        ]
        vectors = await embed_texts([case[1] for case in cases])
        if not vectors or len(vectors) != len(cases):
            raise RuntimeError("question embedding generation failed")

        known = {item["path"] for item in _files(1)}
        cross_repo = 0
        exact_path_ok = False
        exact_symbol_ok = False
        relevant = 0
        latencies: list[int] = []
        for vector, (kind, question, path, symbol, expected) in zip(vectors, cases):
            q_started = time.perf_counter()
            intent = classify_query_intent(question, known)
            rows = await _wait_search(vector, repo_a, file_path=path, symbol=symbol)
            structural_groups: list[list[dict]] = []
            structural_paths = structural_path_hints(question, known)
            for structural_path in structural_paths:
                focused = await _wait_search(
                    vector, repo_a, file_path=structural_path, attempts=4
                )
                for row in focused:
                    row["structural_match"] = True
                structural_groups.append(focused)
            rows = merge_chunks(rows, *structural_groups)
            latency_ms = int((time.perf_counter() - q_started) * 1000)
            latencies.append(latency_ms)
            contamination = [
                row for row in rows if row.get("repo_full_name") != repo_a
            ]
            cross_repo += len(contamination)
            reranked = rerank_chunks(question, rows, known, intent=intent)
            selected, truncated = select_chunks(
                reranked, max_chunks=5, max_chars=15_000, minimum_score=0.25,
                intent=intent,
            )
            paths = [row.get("file_path") for row in selected]
            hit = bool(expected.intersection(paths)) if expected else not any(
                token in " ".join(str(row.get("text", "")).lower() for row in selected)
                for token in ("retina", "fingerprint")
            )
            relevant += int(hit)
            exact_path_ok = exact_path_ok or (kind == "exact_path" and paths[:1] == ["src/app.ts"])
            exact_symbol_ok = exact_symbol_ok or (kind == "exact_symbol" and "src/app.ts" in paths)
            result["questions"].append({
                "kind": kind,
                "question": question,
                "paths": paths,
                "expected_any": sorted(expected),
                "relevant": hit,
                "latency_ms": latency_ms,
                "truncated": truncated,
                "cross_repository_count": len(contamination),
                "intent": intent,
                "structural_paths": structural_paths,
                "focused_paths": [
                    row.get("file_path")
                    for group in structural_groups for row in group
                ],
            })

        unique_ids = {
            (row.get("file_path"), row.get("chunk_index"), row.get("content_sha256"))
            for row in await _wait_search(vectors[2], repo_a)
        }
        duplicate_behavior_ok = len(unique_ids) == len(
            await _wait_search(vectors[2], repo_a)
        )

        if not await delete_repo_chunks(repo_a):
            raise RuntimeError("isolated repository replacement delete failed")
        chunks_a_v2 = build_grounded_chunks(_files(2), repo_a)
        embeddings_v2 = await embed_texts([chunk["text"] for chunk in chunks_a_v2])
        if not embeddings_v2:
            raise RuntimeError("replacement embedding generation failed")
        replacement_upsert = await upsert_chunks(chunks_a_v2, embeddings_v2)
        legacy_vector = (await embed_texts(["old-only-vector obsoleteEvaluationMarker"]))[0]
        await asyncio.sleep(2)
        legacy_rows = await search_chunks(legacy_vector, repo_a, limit=10)
        stale_count = sum(
            1 for row in legacy_rows
            if row.get("file_path") == "src/legacy.ts"
            or "old-only-vector" in str(row.get("text") or "")
        )

        result["summary"] = {
            "status": "successful",
            "questions_tested": len(cases),
            "retrieval_correctness": relevant / len(cases),
            "exact_path_retrieval": exact_path_ok,
            "exact_symbol_retrieval": exact_symbol_ok,
            "cross_repository_contamination_count": cross_repo,
            "duplicate_chunk_behavior": duplicate_behavior_ok,
            "initial_upsert_count": upsert_a,
            "duplicate_upsert_count": duplicate_upsert,
            "replacement_upsert_count": replacement_upsert,
            "stale_chunk_count_after_replacement": stale_count,
            "unsupported_question_behavior": result["questions"][8]["relevant"],
            "average_retrieval_latency_ms": round(statistics.mean(latencies)),
            "p50_retrieval_latency_ms": round(statistics.median(latencies)),
            "max_retrieval_latency_ms": max(latencies),
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
        }
        return result
    except Exception as exc:
        chain: list[str] = []
        current: BaseException | None = exc
        while current is not None and len(chain) < 6:
            chain.append(type(current).__name__)
            current = current.__cause__ or current.__context__
        result["summary"] = {
            "status": "external_failure",
            "error_type": type(exc).__name__,
            "error_chain": chain,
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
        }
        return result
    finally:
        cleanup["repository_a"] = await delete_repo_chunks(repo_a)
        cleanup["repository_b"] = await delete_repo_chunks(repo_b)
        result["cleanup"] = cleanup


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", default="pinecone_live")
    parser.add_argument("--cleanup-repo", action="append", default=[])
    args = parser.parse_args()
    if args.cleanup_repo:
        load_dotenv(BACKEND_ROOT / ".env", override=False)
        invalid = [
            repo for repo in args.cleanup_repo
            if not repo.startswith("wajeez-eval-")
        ]
        if invalid:
            raise SystemExit("Cleanup is restricted to wajeez-eval-* namespaces.")
        cleaned = {
            repo: asyncio.run(delete_repo_chunks(repo))
            for repo in args.cleanup_repo
        }
        print(json.dumps(cleaned, indent=2))
        return
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    result = asyncio.run(run(args.label))
    path = RESULTS_DIR / f"{args.label}.json"
    path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result["summary"], indent=2))
    print(f"cleanup={result['cleanup']}")
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
