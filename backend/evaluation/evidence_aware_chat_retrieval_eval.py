"""Deterministic Phase 10A retrieval evaluation (no model calls)."""

from __future__ import annotations

import json
from statistics import mean

from app.analyzers.evidence_aware_retrieval import (
    build_retrieval_scope,
    structured_evidence_chunks,
)
from app.analyzers.retrieval_grounding import (
    analysis_known_paths,
    classify_query_intent,
    rerank_chunks,
    select_chunks,
)


def _ref(path: str, symbol: str, line: int, relationship: str = "", target: str = "") -> dict:
    return {
        "path": path,
        "symbol": symbol,
        "line": line,
        "relationship": relationship or None,
        "target": target or None,
        "direct": True,
        "confidence": "high",
    }


def _fixture() -> dict:
    route = _ref("apps/product/api.ts", "POST", 12, "invokes", "checkout")
    service = _ref("apps/product/checkout.ts", "checkout", 20)
    auth = _ref("apps/product/auth.ts", "requireUser", 9)
    data = _ref("apps/product/orders.ts", "saveOrder", 31)
    config = _ref("apps/product/config.ts", "env", 5)
    external = _ref("apps/product/stripe.ts", "createPayment", 18)
    return {
        "metadata": {"full_name": "evaluation/product"},
        "surface_selection": {
            "analysis_mode": "automatic",
            "selected_surface_id": "product",
            "candidate_surfaces": [{
                "surface_id": "product",
                "label": "Product API",
                "product_role": "Backend / API application",
                "root": "apps/product",
                "confidence": "high",
                "verified_anchors": [{
                    "path": "apps/product/api.ts",
                    "anchor_type": "api_root",
                    "evidence": "package.json:start",
                    "symbol": "POST",
                }],
            }],
        },
        "professional_analysis": {
            "project_brief": {
                "identity": "A checkout product API.",
                "behavior": "Authenticates checkout requests and stores orders.",
                "runtime_model": "TypeScript API runtime.",
                "execution_model": "POST delegates to checkout logic.",
                "confidence": "high",
                "evidence": [route],
            },
            "capabilities": [],
            "important_files": [{
                "path": "apps/product/api.ts",
                "role": "route/API",
                "why_it_matters": "Verified checkout entry.",
                "important_symbols": ["POST"],
                "components": ["api"],
                "principal_flows": ["checkout"],
                "evidence": [route],
            }],
            "reading_plan": [{
                "order": 1,
                "path": "apps/product/api.ts",
                "why_now": "Begin at the verified public interface.",
                "what_to_understand": "Request dispatch.",
                "connects_to_next": ["apps/product/checkout.ts"],
                "principal_flows": ["checkout"],
                "evidence": [route],
            }],
            "architecture_summary": {
                "runtime_units": [{
                    "name": "Product API", "type": "backend/API",
                    "responsibility": "Serve checkout requests.",
                    "entry_points": ["apps/product/api.ts"], "evidence": [route],
                }],
                "components": [{
                    "name": "Checkout", "type": "service/domain",
                    "responsibility": "Coordinate checkout.",
                    "files": ["apps/product/checkout.ts"],
                    "symbols": ["checkout"], "evidence": [service],
                }],
                "interfaces": [],
                "principal_flows": [{
                    "name": "Checkout request", "type": "HTTP",
                    "steps": [
                        {"id": "route", "label": "POST", "file": "apps/product/api.ts", "symbol": "POST"},
                        {"id": "service", "label": "Checkout", "file": "apps/product/checkout.ts", "symbol": "checkout"},
                    ],
                    "transitions": [{
                        "source": "route", "target": "service",
                        "relationship": "invokes", "direct": True,
                        "confidence": "high", "evidence": [route],
                    }],
                }],
                "evidence": [route, service],
            },
            "architecture_graph": {"nodes": [], "edges": [], "limitations": []},
            "technology_roles": [],
            "concerns": [
                {"type": "authentication", "mechanism": "requireUser verifies the session.", "owning_components": ["auth"], "consumers": ["api"], "evidence": [auth]},
                {"type": "data", "mechanism": "saveOrder persists the order.", "owning_components": ["orders"], "consumers": ["checkout"], "evidence": [data]},
                {"type": "configuration", "mechanism": "env loads runtime configuration.", "owning_components": ["config"], "consumers": ["api"], "evidence": [config]},
                {"type": "external", "mechanism": "createPayment calls Stripe.", "owning_components": ["stripe"], "consumers": ["checkout"], "evidence": [external]},
            ],
            "technology_roles": [],
            "limitations": [],
        },
        "important_files_content": [
            {"path": path, "content_preview": "x" * 700}
            for path in (
                "apps/product/api.ts", "apps/product/checkout.ts",
                "apps/product/auth.ts", "apps/product/orders.ts",
                "apps/product/config.ts", "apps/product/stripe.ts",
                "apps/secondary/admin.ts", "apps/secondary/report.ts",
            )
        ],
        "file_tree": {"important_files": ["README.md", "apps/secondary/admin.ts"]},
    }


def main() -> None:
    context = _fixture()
    known = analysis_known_paths(context)
    scope = build_retrieval_scope(context, known)
    chunks = structured_evidence_chunks(context, set(scope.allowed_paths))
    cases = (
        ("What does this repository do?", "repository_identity"),
        ("Where should I start?", "reading_plan"),
        ("Where is `checkout` implemented?", "semantic_component"),
        ("Explain the request execution flow", "verified_relationship"),
        ("How is authentication enforced?", "cross_cutting_concern"),
        ("Where is persistence implemented?", "cross_cutting_concern"),
        ("How is runtime configuration loaded?", "cross_cutting_concern"),
        ("Which external service is called?", "cross_cutting_concern"),
    )
    hits = 0
    selected_sizes: list[int] = []
    selected_records = 0
    relevant_records = 0
    misses: list[str] = []
    for question, expected in cases:
        intent = classify_query_intent(question, set(scope.allowed_paths))
        ranked = rerank_chunks(question, chunks, set(scope.allowed_paths), intent=intent)
        selected, _ = select_chunks(
            ranked, max_chunks=5, max_chars=15_000,
            minimum_score=0.25, intent=intent,
        )
        kinds = {str(item.get("source_type")) for item in selected}
        hits += int(expected in kinds)
        if expected not in kinds:
            misses.append(question)
        selected_records += len(selected)
        relevant_records += sum(1 for item in selected if item.get("structured_evidence"))
        selected_sizes.append(sum(len(str(item.get("text") or "")) for item in selected))
    legacy_chars = sum(
        len(str(item.get("content_preview") or ""))
        for item in context["important_files_content"]
    )
    leakage = sum(
        1 for item in chunks
        if str(item.get("file_path") or "").startswith("apps/secondary/")
    )
    print(json.dumps({
        "questions": len(cases),
        "grounded_evidence_hits": hits,
        "grounded_evidence_rate": round(hits / len(cases), 3),
        "misses": misses,
        "evidence_source_precision": round(relevant_records / max(selected_records, 1), 3),
        "scope_leakage_records": leakage,
        "legacy_preview_chars": legacy_chars,
        "mean_compact_bundle_chars": round(mean(selected_sizes), 1),
        "context_reduction": round(1 - mean(selected_sizes) / legacy_chars, 3),
        "legacy_fallback_cases": sum(
            1 for size in selected_sizes if size == 0
        ),
        "model_calls_added": 0,
    }, indent=2))


if __name__ == "__main__":
    main()
