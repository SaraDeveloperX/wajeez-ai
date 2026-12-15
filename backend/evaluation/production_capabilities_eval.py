"""Offline replay of historical behavior requests under the consolidated contract."""
import asyncio
import gzip
import hashlib
import json
from pathlib import Path
import statistics
import time

from app.api import chat
from app.schemas.analyze_schema import ChatRequest, ChatRepositoryIdentifier

ROOT = Path(__file__).resolve().parents[2]
INPUTS = ROOT / '.artifacts/phase15a-codeql-shadow/evaluation-inputs.json'
DEST = ROOT / '.artifacts/phase16a-consolidation'


async def main():
    inputs = json.loads(INPUTS.read_text(encoding='utf-8'))
    original = chat.acquire_repository_code_index_evidence
    async def fetch(owner, repo, ref, path, **kwargs):
        record = inputs['repositories'][f'{owner}/{repo}']
        assert ref == record['commit']
        root = Path(record['source_root']).resolve()
        source = (root / path).resolve()
        assert source.is_relative_to(root)
        return dict(ok=True, content=source.read_text(encoding='utf-8'))
    async def acquire(**kwargs): return await original(**kwargs, fetcher=fetch)
    async def forbidden(*args, **kwargs): raise AssertionError('Unexpected synthesis, planner or external retrieval')
    chat.acquire_repository_code_index_evidence = acquire
    chat.call_llm = chat.acquire_on_demand_evidence = chat.embed_texts = chat.search_chunks = forbidden
    chat._get_api_key = lambda: ''
    results = []
    for case in inputs['cases']:
        path = Path(case['index_path'])
        assert hashlib.sha256(path.read_bytes()).hexdigest() == case['index_sha256']
        index = json.loads(gzip.decompress(path.read_bytes()) if path.suffix == '.gz' else path.read_bytes())
        q = case['question']; record = inputs['repositories'][q['repository']]
        owner, repo = q['repository'].split('/')
        context = dict(repository=dict(owner=owner, name=repo, full_name=q['repository']),
            metadata=dict(default_branch=record['commit']), repository_code_index=index,
            rag_indexing=dict(status='not_started'),
            surface_selection=dict(analysis_mode='automatic', selected_surface_id=None, candidate_surfaces=[]))
        started = time.perf_counter()
        response = await chat.chat_with_repo(ChatRequest(question=q['question'], analysis_context=context,
            repository=ChatRepositoryIdentifier(owner=owner, name=repo, full_name=q['repository'])), user_id=None)
        seconds = time.perf_counter() - started
        assert response.grounding in ('partial', 'insufficient')
        for citation in response.sources:
            assert any(citation.file_path == target['file_path'] and
                       target['line_start'] <= citation.line_start <= citation.line_end <= target['line_end']
                       for target in case['resolution']['candidates'])
        if response.sources:
            assert 'complete execution' in response.answer or 'التنفيذ الكامل' in response.answer
        results.append(dict(id=case['id'], seconds=seconds, response=response.model_dump(mode='json')))
    DEST.mkdir(exist_ok=True)
    (DEST/'historical-results.json').write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding='utf-8')
    summary=dict(cases=len(results), cited_local=sum(bool(x['response']['sources']) for x in results),
        limited_without_sources=sum(not x['response']['sources'] for x in results),
        model_calls=0, planner_calls=0, unsupported_execution_completion=0,
        median_seconds=statistics.median(x['seconds'] for x in results),
        max_seconds=max(x['seconds'] for x in results))
    (DEST/'historical-summary.json').write_text(json.dumps(summary,indent=2))
    print(json.dumps(summary))


if __name__ == '__main__': asyncio.run(main())
