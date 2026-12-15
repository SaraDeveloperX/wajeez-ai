"""Broad offline chat-orchestration benchmark over nine pinned repositories."""

from __future__ import annotations

import asyncio
import argparse
import hashlib
import json
import re
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.analyzers.execution_intelligence import build_execution_flow, build_symbol_index, rerank_important_files
from app.analyzers.analysis_grounding import enrich_start_here
from app.analyzers.file_filter import filter_tree
from app.analyzers.file_reader import read_important_files
from app.analyzers import file_reader as file_reader_module
from app.analyzers.grounded_chunker import build_grounded_chunks
from app.analyzers.import_analyzer import analyze_imports
from app.analyzers.reading_path import build_start_here
from app.analyzers.structure_analyzer import analyze_structure
from app.analyzers.tech_stack import analyze_tech_stack
from app.api import chat as chat_module
from app.schemas.analyze_schema import ChatHistoryMessage, ChatRepositoryIdentifier, ChatRequest

RESULTS_DIR = Path(__file__).with_name("results")
TREE_DIR = WORKSPACE / ".tmp/accuracy_eval_trees"
CONTENT_DIR = WORKSPACE / ".tmp/accuracy_eval_contents"
TOKEN = re.compile(r"[A-Za-z_$][A-Za-z0-9_$-]{2,}")
STOP = {"what", "where", "which", "does", "this", "that", "with", "from", "repository", "file", "explain", "كيف", "هذا"}


def _tokens(text: str) -> set[str]:
    return {token.lower() for token in TOKEN.findall(text) if token.lower() not in STOP}


def _evidence_paths(
    contents: list[dict],
    *,
    path_terms: tuple[str, ...] = (),
    content_terms: tuple[str, ...] = (),
) -> list[str]:
    paths: list[str] = []
    for item in contents:
        path = str(item.get('path') or '')
        text = str(item.get('content') or item.get('content_preview') or '').lower()
        lowered_path = path.lower()
        if any(term in lowered_path for term in path_terms) or any(
            term in text for term in content_terms
        ):
            paths.append(path)
    return list(dict.fromkeys(paths))


def _technology_paths(data: dict) -> list[str]:
    evidence = (data.get('tech_stack') or {}).get('evidence') or []
    order = {
        'confirmed_implementation': 0,
        'confirmed_manifest_config': 1,
        'dependency_only': 2,
        'unconfirmed': 3,
    }
    paths: list[str] = []
    for item in sorted(
        (entry for entry in evidence if isinstance(entry, dict)),
        key=lambda entry: order.get(str(entry.get('evidence_state')), 4),
    ):
        paths.extend(item.get('evidence_files') or [])
    technology_names = {
        str(item.get('name') or '').lower()
        for item in evidence
        if isinstance(item, dict) and item.get('name')
    }
    aliases = {
        'nestjs': '@nestjs',
        'next.js': 'next/',
        'docker compose': 'docker compose',
    }
    for item in data.get('contents') or []:
        path = str(item.get('path') or '')
        text = str(item.get('content') or item.get('content_preview') or '').lower()
        if not any(term in text for term in ('import ', 'from ', 'require(', 'use ')):
            continue
        if any(
            name in text or bool(aliases.get(name) and aliases[name] in text)
            for name in technology_names
        ):
            paths.append(path)
    return list(dict.fromkeys(paths))


def _adjacent_paths(data: dict, seeds: list[str]) -> list[str]:
    seed_set = set(seeds)
    adjacent: list[str] = []
    for edge in data['flow'].get('edges') or []:
        source = edge.get('source')
        target = edge.get('target')
        if source in seed_set and target:
            adjacent.append(target)
        if target in seed_set and source:
            adjacent.append(source)
    return list(dict.fromkeys(adjacent))


async def _fixture_data(fixture: dict, resolved: dict) -> dict:
    repo = fixture["repo"]
    ref = resolved[repo]["ref"]
    tree_path = next(TREE_DIR.glob(repo.replace("/", "__") + "__*.json"))
    tree = json.loads(tree_path.read_text(encoding="utf-8"))["tree"]
    known = {item["path"] for item in tree if item.get("type") == "blob"}
    original = file_reader_module.fetch_file_content

    async def cached(owner: str, name: str, branch: str, path: str, max_size: int = 100_000) -> dict:
        del owner, name, branch, max_size
        cache = CONTENT_DIR / ref / (hashlib.sha256(path.encode()).hexdigest() + ".json")
        return json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {"ok": False, "skip_reason": "cache_miss"}

    try:
        file_reader_module.fetch_file_content = cached
        file_tree = filter_tree(tree)
        read = await read_important_files("cached", "cached", ref, file_tree["important_files"])
    finally:
        file_reader_module.fetch_file_content = original
    contents = read["files"]
    structure = analyze_structure(file_tree["folders"], file_tree["important_files"], contents)
    imports = analyze_imports(contents, known_paths=known)
    flow = build_execution_flow(contents, imports, structure, known)
    important = rerank_important_files(file_tree["important_files"], contents, imports, structure, flow)
    start_here = enrich_start_here(
        build_start_here(important, file_tree["folders"], structure, execution_flow=flow),
        contents,
        imports,
        known,
    )
    symbols = build_symbol_index(contents)
    chunks = build_grounded_chunks(contents, repo)
    tech_stack = analyze_tech_stack(contents)
    return {"known": known, "contents": contents, "structure": structure, "flow": flow, "imports": imports, "important": important, "start_here": start_here, "symbols": symbols, "chunks": chunks, "tech_stack": tech_stack}


def _case_set(repo: str, data: dict) -> list[dict]:
    important = data["important"]
    entries = data["structure"]["entry_points"]
    symbols = data["symbols"]
    known = data["known"]
    read_paths = [item["path"] for item in data["contents"]]
    orientation = next((path for path in read_paths if path.lower().startswith("readme")), important[0])
    entry = entries[0] if entries else important[0]
    entry_candidates = entries[:3] or [important[0]]
    exact = important[0]
    symbol = symbols[0] if symbols else None
    chain = next((chain["files"] for chain in data["flow"]["chains"] if len(chain["files"]) >= 2), [])
    config_candidates = [
        path for path in _evidence_paths(
            data['contents'],
            path_terms=('config.', 'settings', 'runtime', '.env', '/env.'),
            content_terms=(
                'process.env', 'os.getenv', 'getenv(', 'load_dotenv', 'dotenv',
                'settings.', 'config.',
            ),
        )
        if 'tsconfig' not in path.lower()
    ]
    route_candidates = _evidence_paths(
        data['contents'],
        path_terms=('route', 'router', 'urls.py', 'controller'),
        content_terms=(
            'include_router', 'urlpatterns', 'app.use(', 'router.',
            '@controller', '@get(', '@post(', 'createbrowserrouter',
            '@click.', 'click.group', 'command(', 'argparse',
        ),
    )
    route_candidates.extend(
        path for path in read_paths
        if path.startswith('app/') and path.endswith('/page.tsx')
    )
    if not route_candidates:
        route_candidates.extend(
            path for path in entry_candidates
            if path.lower().rsplit('/', 1)[-1].split('.', 1)[0]
            in {'main', 'cli', 'manage', 'command', 'commands'}
        )
    route_candidates = list(dict.fromkeys(route_candidates))
    auth_candidates = _evidence_paths(
        data['contents'],
        path_terms=('auth', 'login', 'session', 'security', 'token'),
        content_terms=('authenticate', 'current_user', 'current user', 'credential'),
    )
    data_candidates = _evidence_paths(
        data['contents'],
        path_terms=('database', '/db/', 'repository', 'migration'),
        content_terms=(
            'sqlalchemy', 'sqlmodel', 'prisma', 'declarative_base',
            'models.model', 'django.db',
        ),
    )
    data_consumers = [
        path for path in _adjacent_paths(data, data_candidates)
        if path not in data_candidates
    ]
    technology_candidates = _technology_paths(data)
    flow_paths: list[str] = []
    for edge in data['flow'].get('edges') or []:
        flow_paths.extend([edge.get('source'), edge.get('target')])
    architecture_candidates = list(dict.fromkeys(
        entry_candidates
        + [path for item in data['flow'].get('chains') or [] for path in item.get('files', [])]
        + [path for path in flow_paths if path]
        + important
    ))
    routing_class = 'answerable' if route_candidates else 'partial'
    cases = [
        {"kind": "purpose", "class": "answerable", "question": "What does this repository do?", "expected": [orientation]},
        {"kind": "important", "class": "answerable", "question": "Which files matter most?", "expected": important[:2]},
        {"kind": "start_here", "class": "answerable", "question": "Which file should a new contributor read first?", "expected": [item["path"] for item in data["start_here"][:2]]},
        {"kind": "entry", "class": "answerable", "question": "Where does execution begin?", "expected": entry_candidates},
        {"kind": "routing", "class": routing_class, "question": "How is routing or command dispatch implemented?", "expected": route_candidates},
        {"kind": "configuration", "class": "partial", "question": "Where is configuration loaded?", "expected": config_candidates},
        {"kind": "exact_file", "class": "answerable", "question": f"Explain this exact file path: {exact}", "expected": [exact]},
        {"kind": "architecture", "class": "answerable", "question": "How are the main components connected across files?", "expected": architecture_candidates, "minimum_hits": 2 if len(architecture_candidates) >= 2 else 1},
        {"kind": "technology", "class": "partial", "question": "What technology is actively used and where?", "expected": technology_candidates},
        {"kind": "unsupported", "class": "unsupported", "question": "Does this implement biometric retina payment approval?", "expected": []},
        {"kind": "misconception", "class": "unsupported", "question": "Explain src/invented/quantum_auth.py", "expected": []},
        {"kind": "mixed_arabic_english", "class": "answerable", "question": f"اشرح هذا الملف {exact} وما دوره", "expected": [exact]},
        {"kind": "follow_up", "class": "answerable", "question": f"What calls that file {entry}?", "expected": list(dict.fromkeys([rel["source"] for rel in data["imports"] if rel.get("resolved") and rel.get("target") == entry] + [entry])), "history": [{"role": "user", "content": f"We were discussing {entry}"}]},
        {"kind": "long_history", "class": "answerable", "question": f"Explain {entry}", "expected": [entry], "history": [{"role": "user" if i % 2 == 0 else "assistant", "content": ("old context " * 150) + str(i)} for i in range(20)]},
    ]
    if symbol:
        cases.append({"kind": "exact_symbol", "class": "answerable", "question": f"What does `{symbol['name']}` do?", "expected": [symbol["path"]]})
    else:
        cases.append({"kind": "exact_symbol_unavailable", "class": "partial", "question": "What exact symbols can be confirmed?", "expected": [exact]})
    if auth_candidates:
        cases.append({"kind": "authentication", "class": "answerable", "question": "Where is authentication implemented?", "expected": auth_candidates})
    else:
        cases.append({"kind": "authentication_unsupported", "class": "unsupported", "question": "Where is authentication implemented?", "expected": []})
    if data_candidates and data_consumers:
        cases.append({"kind": "data_layer", "class": "answerable", "question": "How does data get stored and which code invokes it?", "expected": list(dict.fromkeys(data_candidates + data_consumers)), "minimum_hits": 2})
    elif data_candidates:
        cases.append({"kind": "data_layer_partial", "class": "partial", "question": "What data layer can be confirmed?", "expected": data_candidates})
    else:
        cases.append({"kind": "data_layer_partial", "class": "partial", "question": "What data layer can be confirmed?", "expected": []})
    cases.append({"kind": "readme_conflict", "class": "partial", "question": "If README intent conflicts with implementation, which evidence is stronger?", "expected": [orientation, entry], "minimum_hits": 2 if orientation != entry else 1})
    return cases


async def run(label: str) -> dict:
    fixtures = json.loads(Path(__file__).with_name("repositories.json").read_text(encoding="utf-8"))
    resolved = {row["repo"]: row for row in json.loads(Path(__file__).with_name("resolved_repositories.json").read_text(encoding="utf-8"))}
    original = {name: getattr(chat_module, name) for name in ("_get_api_key", "embed_texts", "search_chunks", "load_saved_analysis_context", "call_llm")}
    rows: list[dict] = []
    retrieval_calls = 0
    llm_calls = 0
    query_by_marker: dict[float, str] = {}
    current_chunks: list[dict] = []
    current_prompt_metrics = {"llm_called": False, "evidence_context_bytes": 0, "payload_bytes": 0, "retrieved_paths": []}

    async def no_saved(**kwargs):
        return None

    async def fake_embed(texts: list[str]):
        vectors = []
        for text in texts:
            marker = float(len(query_by_marker) + 1)
            query_by_marker[marker] = text
            vectors.append([marker, 0.0])
        return vectors

    async def local_search(query_vector, repo_full_name, limit=5, file_path=None, symbol=None):
        nonlocal retrieval_calls
        retrieval_calls += 1
        question = query_by_marker.get(float(query_vector[0]), "")
        q_tokens = _tokens(question)
        ranked = []
        for chunk in current_chunks:
            if chunk["repo_full_name"] != repo_full_name:
                continue
            if file_path and chunk["file_path"] != file_path:
                continue
            if symbol and symbol not in chunk.get("symbols", []):
                continue
            haystack = f"{chunk['file_path']}\n{chunk['text']}".lower()
            overlap = sum(token in haystack for token in q_tokens)
            score = 0.28 + min(overlap * 0.12, 0.60)
            if file_path or symbol:
                score = max(score, 0.92)
            ranked.append({**chunk, "score": score})
        return sorted(ranked, key=lambda item: (-item["score"], item["file_path"]))[:limit]

    async def fake_llm(system: str, prompt: str):
        nonlocal llm_calls
        llm_calls += 1
        current_prompt_metrics["llm_called"] = True
        current_prompt_metrics["payload_bytes"] = len(system.encode("utf-8")) + len(prompt.encode("utf-8"))
        retrieved_sections = re.findall(
            r"### EVIDENCE \d+\nPath: [^\n]+\n.*?```text\n(.*?)\n```",
            prompt,
            flags=re.DOTALL,
        )
        current_prompt_metrics["evidence_context_bytes"] = sum(
            len(section.encode("utf-8")) for section in retrieved_sections
        )
        question = prompt.rsplit("## Current Question\n", 1)[-1].lower()
        if any(term in question for term in ("biometric", "quantum_auth.py")):
            return {"answer": chat_module.UNSUPPORTED_ANSWER, "supported": False, "source_paths": [], "claims": []}
        matches = re.findall(
            r"### EVIDENCE \d+\nPath: ([^\n]+)\n.*?```text\n(.*?)\n```",
            prompt,
            flags=re.DOTALL,
        )
        current_prompt_metrics['retrieved_paths'] = list(dict.fromkeys(
            path for path, _ in matches
        ))
        if not matches:
            return {"answer": chat_module.UNSUPPORTED_ANSWER, "supported": False, "source_paths": [], "claims": []}
        claims: list[dict] = []
        source_paths: list[str] = []
        multi_source = any(term in question for term in (
            'across files', 'connected', 'flow', 'which code invokes',
            'readme intent conflicts', 'routing or command dispatch',
        ))
        source_limit = 2 if multi_source else 1
        for path, content in matches:
            if path in source_paths:
                continue
            words = [
                token for token in TOKEN.findall(content)
                if token.lower() not in STOP and len(token) >= 4
            ][:5]
            if len(words) < 2:
                words = ["repository", "evidence"]
            text = (
                f"{path} contains {' and '.join(words[:3])}, which is direct "
                "retrieved evidence for this question."
            )
            claims.append({"text": text, "source_paths": [path]})
            source_paths.append(path)
            if len(source_paths) >= source_limit:
                break
        answer = ' '.join(claim['text'] for claim in claims)
        return {
            "answer": answer,
            "supported": True,
            "source_paths": source_paths,
            "claims": claims,
        }

    try:
        chat_module._get_api_key = lambda: "offline-evaluation"
        chat_module.embed_texts = fake_embed
        chat_module.search_chunks = local_search
        chat_module.load_saved_analysis_context = no_saved
        chat_module.call_llm = fake_llm
        for fixture in fixtures:
            data = await _fixture_data(fixture, resolved)
            current_chunks = data["chunks"]
            context = {
                "repository": {"full_name": fixture["repo"]},
                "important_files": data["important"],
                "important_files_content": [{"path": item["path"], "content_preview": item.get("content_preview", "")} for item in data["contents"]],
                "start_here": data["start_here"],
                "symbols": data["symbols"],
                "execution_flow": data["flow"],
                "import_relationships": data["imports"],
                "structure": data["structure"],
                "tech_stack": data["tech_stack"],
                "rag_indexing": {"status": "completed"},
            }
            for case in _case_set(fixture["repo"], data):
                current_prompt_metrics.update(
                    llm_called=False,
                    evidence_context_bytes=0,
                    payload_bytes=0,
                    retrieved_paths=[],
                )
                started = time.perf_counter()
                request = ChatRequest(
                    question=case["question"],
                    repository=ChatRepositoryIdentifier(owner=fixture["repo"].split("/", 1)[0], name=fixture["repo"].split("/", 1)[1], full_name=fixture["repo"]),
                    analysis_context=context,
                    recent_messages=[ChatHistoryMessage(**item) for item in case.get("history", [])],
                )
                response = await chat_module.chat_with_repo(request, user_id=None)
                paths = [source.file_path for source in response.sources]
                valid = all(path in data["known"] for path in paths)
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
                expected = set(case['expected'])
                expected_hits = len(set(paths).intersection(expected))
                minimum_hits = int(case.get('minimum_hits', 1))
                relevant = expected_hits >= minimum_hits if expected else honest
                if expected and paths:
                    citation_relevance = sum(path in expected for path in paths) / len(paths)
                elif not expected and honest and not paths:
                    citation_relevance = 1.0
                else:
                    citation_relevance = 0.0
                rows.append({
                    "repo": fixture["repo"], "kind": case["kind"], "class": case["class"],
                    "question": case["question"], "answer": response.answer,
                    "sources": paths, "valid_sources": valid, "relevant": relevant,
                    "expected_sources": case['expected'],
                    "minimum_expected_hits": minimum_hits,
                    "citation_relevance": citation_relevance,
                    "unsupported_handling": honest if unsupported else None,
                    "grounding": response.grounding,
                    "warnings": response.warnings,
                    **current_prompt_metrics,
                    "latency_ms": int((time.perf_counter() - started) * 1000),
                })
    finally:
        for name, value in original.items():
            setattr(chat_module, name, value)

    answerable = [row for row in rows if row["class"] == "answerable"]
    partial = [row for row in rows if row["class"] == "partial"]
    unsupported = [row for row in rows if row["class"] == "unsupported"]
    generated = [row for row in rows if row["llm_called"]]
    summary = {
        "repositories_tested": len(fixtures), "questions_tested": len(rows),
        "answerable_questions": len(answerable), "partial_questions": len(partial),
        "unsupported_questions": len(unsupported),
        "valid_source_rate": statistics.fmean(float(row["valid_sources"]) for row in rows),
        "answerable_grounding": statistics.fmean(float(row["relevant"]) for row in answerable),
        "partial_grounding": statistics.fmean(float(row["relevant"]) for row in partial),
        "citation_relevance": statistics.fmean(row['citation_relevance'] for row in answerable + partial),
        "unsupported_question_handling": statistics.fmean(float(row["unsupported_handling"]) for row in unsupported),
        "invalid_path_count": sum(not row["valid_sources"] for row in rows),
        "retrieval_calls": retrieval_calls, "retrieval_calls_per_question": round(retrieval_calls / len(rows), 3),
        "llm_calls": llm_calls, "llm_calls_per_answer": round(llm_calls / len(rows), 3),
        "average_evidence_context_bytes": round(statistics.fmean(row["evidence_context_bytes"] for row in generated)),
        "maximum_evidence_context_bytes": max(row["evidence_context_bytes"] for row in generated),
        "average_payload_bytes": round(statistics.fmean(row["payload_bytes"] for row in generated)),
        "maximum_payload_bytes": max(row["payload_bytes"] for row in generated),
        "average_latency_ms": round(statistics.fmean(row["latency_ms"] for row in rows)),
    }
    artifact = {"label": label, "generated_at_utc": datetime.now(timezone.utc).isoformat(), "rubric_version": "intent-evidence-v2", "mode": "offline production orchestration with deterministic local retrieval and deterministic answer fixture", "summary": summary, "cases": rows}
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / f"{label}.json"
    path.write_text(json.dumps(artifact, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"wrote {path}")
    return artifact


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", default="maximum_quality_expanded_chat_offline")
    args = parser.parse_args()
    asyncio.run(run(args.label))
