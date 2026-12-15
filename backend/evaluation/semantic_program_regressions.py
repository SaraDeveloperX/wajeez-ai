"""Replay frozen Phase 12F cases as regression data, never as a blind set.

Only transport is replaced with the previously frozen local source snapshot.
The production chat entrypoint is used. Network/model synthesis is forbidden.
No previous evaluation artifacts are modified.
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
from pathlib import Path
import time

from app.api import chat
from app.analyzers import semantic_program_model
from app.schemas.analyze_schema import ChatRepositoryIdentifier, ChatRequest

ROOT = Path(__file__).resolve().parents[2]
PRIOR = ROOT / '.artifacts/phase12f-final-fresh-blind-typed-query-acceptance-2026-09-09'
CACHE = ROOT / '.artifacts/phase13c-fresh-blind-2026-09-10/regression-index-cache'
OUTPUT = ROOT / '.artifacts/phase14-semantic-program-model'


async def main():
    frozen = json.loads((PRIOR / 'frozen-set.json').read_text(encoding='utf-8'))
    repositories = {r['repository']: r for r in frozen['repositories']}
    indexes = {}
    for path in CACHE.glob('*.gz'):
        index = json.loads(gzip.decompress(path.read_bytes()))
        indexes[index['repository']] = index
    original_acquire = chat.acquire_repository_code_index_evidence
    original_llm = chat.call_llm
    original_enabled = semantic_program_model.ENABLED
    semantic_program_model.ENABLED = True
    fetches = []
    async def fetch(owner, repo, ref, path, max_size=1_500_000, **kwargs):
        repository = repositories[f'{owner}/{repo}']
        assert ref == repository['commit']
        root = Path(repository['source_root']).resolve()
        target = (root / path).resolve()
        assert target.is_relative_to(root)
        raw = target.read_bytes()
        fetches.append(dict(path=path, bytes=len(raw)))
        if len(raw) > max_size: return dict(ok=False, status='oversized')
        return dict(ok=True, content=raw.decode('utf-8'), path=path)
    async def acquire(**kwargs):
        return await original_acquire(**kwargs, fetcher=fetch)
    async def forbidden_llm(*args, **kwargs):
        raise AssertionError('Behavior entered model synthesis')
    chat.acquire_repository_code_index_evidence = acquire
    chat.call_llm = forbidden_llm
    cases = []
    try:
        for question in frozen['questions']:
            if question['kind'] != 'code_behavior': continue
            repository = repositories[question['repository']]
            index = indexes[question['repository']]
            assert index['ref'] == repository['commit']
            path = question['expected_path']
            raw = (Path(repository['source_root']) / path).read_bytes()
            assert hashlib.sha256(raw).hexdigest().upper() == question['source_sha256'].upper()
            owner, name = question['repository'].split('/')
            context = dict(repository=dict(owner=owner, name=name, full_name=question['repository']),
                           metadata=dict(default_branch=repository['commit']), repository_code_index=index,
                           rag_indexing=dict(status='not_started'),
                           surface_selection=dict(analysis_mode='automatic', selected_surface_id=None, candidate_surfaces=[]))
            fetches.clear()
            started = time.perf_counter()
            try:
                response = await chat.chat_with_repo(ChatRequest(
                    question=question['question'],
                    repository=ChatRepositoryIdentifier(owner=owner, name=name, full_name=question['repository']),
                    analysis_context=context), user_id=None)
                result = response.model_dump(mode='json')
                citations = result.get('sources', [])
                citation_errors = []
                for citation in citations:
                    actual = Path(repository['source_root']) / citation['file_path']
                    if not actual.is_file(): citation_errors.append('invented_file'); continue
                    line_count = len(actual.read_text(encoding='utf-8').splitlines())
                    if not 1 <= citation['line_start'] <= citation['line_end'] <= line_count:
                        citation_errors.append('invalid_range')
                    if citation['file_path'] != path: citation_errors.append('unexpected_owner')
                cases.append(dict(id=question['id'], language=question['language'], response=result,
                                  required_answer_points=question['required_answer_points'],
                                  citation_errors=citation_errors,
                                  # A partial source-operation listing cannot pass full behavior obligations.
                                  behavior_gate_pass=result.get('grounding') == 'strong',
                                  latency_ms=(time.perf_counter() - started) * 1000,
                                  fetches=list(fetches)))
            except Exception as error:
                cases.append(dict(id=question['id'], error=f'{type(error).__name__}: {error}',
                                  behavior_gate_pass=False, latency_ms=(time.perf_counter() - started) * 1000))
    finally:
        chat.acquire_repository_code_index_evidence = original_acquire
        chat.call_llm = original_llm
        semantic_program_model.ENABLED = original_enabled
    summary = dict(cases=len(cases), behavior_gate_passes=sum(c['behavior_gate_pass'] for c in cases),
                   candidate_enabled_for_evaluation=True, default_enabled=original_enabled,
                   errors=sum('error' in c for c in cases),
                   citation_range_or_owner_errors=sum(len(c.get('citation_errors', [])) for c in cases),
                   mean_latency_ms=sum(c['latency_ms'] for c in cases) / len(cases),
                   max_latency_ms=max(c['latency_ms'] for c in cases),
                   fresh_blind='not_run_regression_behavior_gate_failed',
                   semantic_claim_precision='requires_manual_audit', usefulness='not_scored')
    OUTPUT.mkdir(parents=True, exist_ok=True)
    (OUTPUT / 'historical-regressions.json').write_text(json.dumps(dict(summary=summary, cases=cases), ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(summary))


if __name__ == '__main__':
    asyncio.run(main())
