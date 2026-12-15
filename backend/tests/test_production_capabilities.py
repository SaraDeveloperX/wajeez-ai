import asyncio
from unittest.mock import AsyncMock

import pytest

from app.api import chat
from app.analyzers.repository_code_index import build_repository_code_index_from_contents
from app.schemas.analyze_schema import ChatRequest


@pytest.mark.parametrize('question', [
    'How does `choose` in `a.py` choose its return value?',
    'كيف تنفذ `choose` في `a.py` جميع مسارات الإرجاع؟',
])
def test_behavior_is_local_evidence_not_semantic_completion(monkeypatch, question):
    source = 'def choose(value):\n    if value:\n        return 1\n    return 0\n'
    index = build_repository_code_index_from_contents(
        [dict(path='a.py', content=source)], known_paths={'a.py'},
        repository='owner/repo', ref='commit', lazy_relationships=True)
    original = chat.acquire_repository_code_index_evidence
    async def fetch(*args, **kwargs): return dict(ok=True, content=source)
    async def acquire(**kwargs): return await original(**kwargs, fetcher=fetch)
    forbidden = AsyncMock(side_effect=AssertionError('No speculative completion'))
    monkeypatch.setattr(chat, 'acquire_repository_code_index_evidence', acquire)
    monkeypatch.setattr(chat, 'call_llm', forbidden)
    monkeypatch.setattr(chat, 'acquire_on_demand_evidence', forbidden)
    context = dict(repository=dict(owner='owner', name='repo', full_name='owner/repo'),
        metadata=dict(default_branch='commit'), repository_code_index=index,
        rag_indexing=dict(status='not_started'),
        surface_selection=dict(analysis_mode='automatic', selected_surface_id=None, candidate_surfaces=[]))
    response = asyncio.run(chat.chat_with_repo(ChatRequest(
        question=question, analysis_context=context), user_id=None))
    assert response.grounding == 'partial'
    assert 'execution' in response.answer or 'التنفيذ' in response.answer
    assert 'Return expression' not in response.answer
    assert response.sources and all(s.file_path == 'a.py' for s in response.sources)
    assert all(s.line_start == 1 and s.line_end == 4 for s in response.sources)
    forbidden.assert_not_called()


def test_missing_architecture_fails_before_model_or_planner(monkeypatch):
    forbidden = AsyncMock(side_effect=AssertionError('No speculative architecture closure'))
    monkeypatch.setattr(chat, 'call_llm', forbidden)
    monkeypatch.setattr(chat, 'acquire_on_demand_evidence', forbidden)
    monkeypatch.setattr(chat, '_get_api_key', lambda: '')
    response = asyncio.run(chat.chat_with_repo(ChatRequest(
        question='Explain the end-to-end architecture across the repository.',
        analysis_context={'repository': {'owner': 'owner', 'name': 'repo'},
                          'rag_indexing': {'status': 'not_started'}}), user_id=None))
    assert response.grounding == 'insufficient'
    assert not response.sources
    assert response.mode != 'not_configured'
    forbidden.assert_not_called()


@pytest.mark.parametrize('text', ['2: return 1', '1: def f():\n3: return 1', 'not numbered'])
def test_local_excerpt_rejects_unbound_line_ranges(text):
    response = chat._local_implementation_response('How does f work?', {
        'repository_code_index': True, 'evidence_direct': True,
        'line_start': 1, 'line_end': 2, 'file_path': 'a.py', 'symbol': 'f', 'text': text,
    }, [])
    assert response.grounding == 'insufficient'
    assert not response.sources
