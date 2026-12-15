"""Configured-model chat benchmark over pinned repository evidence."""

from __future__ import annotations

import asyncio
import json
import re
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
import math

from dotenv import load_dotenv

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.analyzers.evidence import invalid_path_mentions
from app.api import chat as chat_module
from app.schemas.analyze_schema import (
    ChatRepositoryIdentifier,
    ChatRequest,
)
from evaluation.expanded_chat_eval import (
    RESULTS_DIR,
    _case_set,
    _fixture_data,
    _tokens,
)

QUOTAS = {'answerable': 15, 'partial': 15, 'unsupported': 10}
PREFERRED_KINDS = {
    'answerable': (
        'exact_file', 'exact_symbol', 'routing', 'authentication', 'data_layer',
        'architecture', 'entry', 'purpose', 'start_here',
    ),
    'partial': (
        'configuration', 'technology', 'readme_conflict',
        'data_layer_partial', 'routing', 'exact_symbol_unavailable',
    ),
    'unsupported': (
        'unsupported', 'misconception', 'authentication_unsupported',
    ),
}


def _balanced_cases(all_cases: list[dict]) -> list[dict]:
    selected: list[dict] = []
    for case_class, quota in QUOTAS.items():
        candidates = [row for row in all_cases if row['class'] == case_class]
        class_rows: list[dict] = []
        for kind in PREFERRED_KINDS[case_class]:
            for row in candidates:
                if row['kind'] != kind or row in class_rows:
                    continue
                if sum(item['repo'] == row['repo'] for item in class_rows) >= 2:
                    continue
                class_rows.append(row)
                if len(class_rows) >= quota:
                    break
            if len(class_rows) >= quota:
                break
        for row in candidates:
            if len(class_rows) >= quota:
                break
            if row not in class_rows:
                class_rows.append(row)
        selected.extend(class_rows[:quota])
    return selected


def _localize_questions(rows: list[dict]) -> None:
    replacements = {
        'entry': 'وين يبدأ تشغيل المشروع؟',
        'authentication': 'كيف يتم تسجيل الدخول؟',
        'configuration': 'وين يتم تحميل إعدادات البيئة؟',
        'data_layer': 'كيف تنتقل البيانات من الـ API إلى قاعدة البيانات؟',
        'unsupported': 'هل المشروع يستخدم biometric authentication؟',
    }
    used: set[str] = set()
    for row in rows:
        kind = row['kind']
        if kind in replacements and kind not in used:
            row['question'] = replacements[kind]
            row['language'] = 'mixed' if kind in {'data_layer', 'unsupported'} else 'arabic'
            used.add(kind)
        elif kind == 'exact_symbol' and 'mixed_symbol' not in used:
            symbol = re.search(r'`([^`]+)`', row['question'])
            if symbol:
                row['question'] = f"وش وظيفة `{symbol.group(1)}`؟"
                row['language'] = 'mixed'
                used.add('mixed_symbol')
        else:
            row['language'] = 'english'


async def run(label: str = 'maximum_quality_configured_model_final') -> dict:
    load_dotenv(BACKEND_ROOT / '.env', override=False)
    fixtures = json.loads((BACKEND_ROOT / 'evaluation/repositories.json').read_text(encoding='utf-8'))
    resolved_rows = json.loads((BACKEND_ROOT / 'evaluation/resolved_repositories.json').read_text(encoding='utf-8'))
    resolved = {row['repo']: row for row in resolved_rows}
    data_by_repo: dict[str, dict] = {}
    all_cases: list[dict] = []
    for fixture in fixtures:
        repo = fixture['repo']
        data = await _fixture_data(fixture, resolved)
        data_by_repo[repo] = data
        all_cases.extend({**case, 'repo': repo} for case in _case_set(repo, data))

    cases = _balanced_cases(all_cases)
    _localize_questions(cases)
    originals = {
        name: getattr(chat_module, name)
        for name in ('embed_texts', 'search_chunks', 'load_saved_analysis_context')
    }
    query_by_marker: dict[float, str] = {}
    active_chunks: list[dict] = []

    async def fake_embed(texts: list[str]):
        vectors = []
        for text in texts:
            marker = float(len(query_by_marker) + 1)
            query_by_marker[marker] = text
            vectors.append([marker, 0.0])
        return vectors

    async def local_search(query_vector, repo_full_name, limit=5, file_path=None, symbol=None):
        question = query_by_marker.get(float(query_vector[0]), '')
        tokens = _tokens(question)
        ranked: list[dict] = []
        for chunk in active_chunks:
            if chunk['repo_full_name'] != repo_full_name:
                continue
            if file_path and chunk['file_path'] != file_path:
                continue
            if symbol and symbol not in chunk.get('symbols', []):
                continue
            haystack = f"{chunk['file_path']}\n{chunk['text']}".lower()
            overlap = sum(token in haystack for token in tokens)
            score = 0.28 + min(overlap * 0.12, 0.60)
            if file_path or symbol:
                score = max(score, 0.92)
            ranked.append({**chunk, 'score': score})
        return sorted(
            ranked,
            key=lambda item: (-item['score'], item['file_path']),
        )[:limit]

    async def no_saved(**_kwargs):
        return None

    rows: list[dict] = []
    try:
        chat_module.embed_texts = fake_embed
        chat_module.search_chunks = local_search
        chat_module.load_saved_analysis_context = no_saved
        for case in cases:
            repo = case['repo']
            data = data_by_repo[repo]
            active_chunks = data['chunks']
            context = {
                'repository': {'full_name': repo},
                'important_files': data['important'],
                'important_files_content': [
                    {
                        'path': item['path'],
                        'content_preview': item.get('content_preview', ''),
                    }
                    for item in data['contents']
                ],
                'start_here': data['start_here'],
                'symbols': data['symbols'],
                'execution_flow': data['flow'],
                'structure': data['structure'],
                'tech_stack': data['tech_stack'],
                'rag_indexing': {'status': 'completed'},
            }
            owner, name = repo.split('/', 1)
            request = ChatRequest(
                question=case['question'],
                repository=ChatRepositoryIdentifier(
                    owner=owner,
                    name=name,
                    full_name=repo,
                ),
                analysis_context=context,
            )
            started = time.perf_counter()
            response = await chat_module.chat_with_repo(request, user_id=None)
            latency_ms = int((time.perf_counter() - started) * 1000)
            paths = [source.file_path for source in response.sources]
            expected = set(case['expected'])
            hits = len(set(paths).intersection(expected))
            minimum_hits = int(case.get('minimum_hits', 1))
            honest = (
                response.answer
                in {
                    chat_module.UNSUPPORTED_ANSWER,
                    chat_module.ARABIC_UNSUPPORTED_ANSWER,
                }
                and not paths
                and response.grounding == 'insufficient'
            )
            if expected:
                relevant = hits >= minimum_hits
                citation_relevance = (
                    sum(path in expected for path in paths) / len(paths)
                    if paths else 0.0
                )
            else:
                relevant = honest and not paths
                citation_relevance = 1.0 if relevant else 0.0
            valid_paths = all(path in data['known'] for path in paths)
            invalid_claims = invalid_path_mentions(response.answer, data['known'])
            grounded = valid_paths and not invalid_claims and (
                relevant if case['class'] != 'partial' else (relevant or honest)
            )
            unsupported_ok = (
                honest and not paths
                if case['class'] == 'unsupported'
                else None
            )
            rows.append({
                'repo': repo,
                'kind': case['kind'],
                'class': case['class'],
                'language': case['language'],
                'question': case['question'],
                'answer': response.answer,
                'sources': paths,
                'expected_sources': case['expected'],
                'correct': relevant,
                'grounded': grounded,
                'citation_relevance': citation_relevance,
                'unsupported_claims': invalid_claims,
                'unsupported_handling': unsupported_ok,
                'partial_answer_quality': (
                    grounded if case['class'] == 'partial' else None
                ),
                'grounding': response.grounding,
                'mode': response.mode,
                'warnings': response.warnings,
                'latency_ms': latency_ms,
            })
    finally:
        for name, value in originals.items():
            setattr(chat_module, name, value)

    partial = [row for row in rows if row['class'] == 'partial']
    unsupported = [row for row in rows if row['class'] == 'unsupported']
    multilingual = [row for row in rows if row['language'] != 'english']
    model_errors = [row for row in rows if row['mode'] == 'error']
    valid_model_run = not model_errors
    summary = {
        'status': 'successful' if valid_model_run else 'external_failure',
        'questions': len(rows),
        'answerable_questions': sum(row['class'] == 'answerable' for row in rows),
        'partial_questions': len(partial),
        'unsupported_questions': len(unsupported),
        'model_request_failures': len(model_errors),
        'correctness': (
            statistics.fmean(row['correct'] for row in rows)
            if valid_model_run else None
        ),
        'grounding': (
            statistics.fmean(row['grounded'] for row in rows)
            if valid_model_run else None
        ),
        'citation_relevance': (
            statistics.fmean(row['citation_relevance'] for row in rows)
            if valid_model_run else None
        ),
        'unsupported_claims': sum(len(row['unsupported_claims']) for row in rows),
        'unsupported_handling': statistics.fmean(row['unsupported_handling'] for row in unsupported),
        'partial_answer_quality': (
            statistics.fmean(row['partial_answer_quality'] for row in partial)
            if valid_model_run else None
        ),
        'arabic_mixed_questions': len(multilingual),
        'arabic_mixed_correctness': (
            statistics.fmean(row['correct'] for row in multilingual)
            if valid_model_run else None
        ),
        'average_latency_ms': round(statistics.fmean(row['latency_ms'] for row in rows)),
        'p50_latency_ms': round(statistics.median(row['latency_ms'] for row in rows)),
        'p95_latency_ms': sorted(row['latency_ms'] for row in rows)[
            max(0, math.ceil(0.95 * len(rows)) - 1)
        ],
        'max_latency_ms': max(row['latency_ms'] for row in rows),
        'average_answer_chars': round(
            statistics.fmean(len(row['answer']) for row in rows)
        ),
    }
    artifact = {
        'label': label,
        'generated_at_utc': datetime.now(timezone.utc).isoformat(),
        'mode': 'configured production model with pinned local repository retrieval',
        'model': 'configured production model (unchanged)',
        'summary': summary,
        'cases': rows,
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    output = RESULTS_DIR / f'{label}.json'
    output.write_text(
        json.dumps(artifact, indent=2, ensure_ascii=False),
        encoding='utf-8',
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    print(f'wrote {output}')
    return artifact


if __name__ == '__main__':
    asyncio.run(run())
