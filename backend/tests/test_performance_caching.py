"""Self-contained cold/warm production workflow and surface isolation tests."""
import asyncio
from collections import Counter
from copy import deepcopy
import hashlib
import json
from unittest.mock import patch

import httpx
import pytest

from app.api import analyze
from app.schemas.analyze_schema import AnalyzeRequest
from app.services import analysis_cache as cache
from app.services import github_service
from app.analyzers import repository_code_index as code_index


def surface_fixture():
    contents = {
        'README.md': b'# Workspace\nTwo independently deployable backend services.\n',
        'package.json': b'{"name":"workspace","private":true,"workspaces":["services/*"]}',
    }
    for name in ('alpha', 'beta'):
        contents[f'services/{name}/package.json'] = json.dumps({
            'name': name, 'scripts': {'start': 'node src/server.ts'},
            'dependencies': {'express': '4.18.0'},
        }).encode()
        contents[f'services/{name}/src/server.ts'] = (
            'import express from "express";\nconst app = express();\n'
            f'app.get("/{name}", (req, res) => res.json({{service: "{name}"}}));\n'
            'app.listen(3000);\n').encode()
        for number in range(30):
            contents[f'services/{name}/src/helper_{number}.ts'] = (
                f'export function helper_{number}(value: number) {{ return value + {number}; }}\n').encode()
    tree = [dict(path=path, type='blob', size=len(body),
                 sha=hashlib.sha1(b'blob ' + str(len(body)).encode() + b'\0' + body).hexdigest())
            for path, body in contents.items()]
    commit = hashlib.sha1(json.dumps(tree, sort_keys=True).encode()).hexdigest()
    return dict(repository='fixture/surfaces', commit=commit, tree=tree, contents=contents, kind='synthetic_surface_fixture')


class Replay:
    def __init__(self, fixture):
        self.fixture = fixture
        self.calls = Counter()

    async def handle(self, request):
        f = self.fixture
        name, commit = f['repository'], f['commit']
        if request.url.host == 'api.github.com':
            path = request.url.path
            if path == f'/repos/{name}':
                self.calls['metadata'] += 1
                owner, repo = name.split('/')
                return httpx.Response(200, json=dict(name=repo, full_name=name, owner={'login': owner},
                    private=False, default_branch='main', description='Repository performance replay.'))
            if path == f'/repos/{name}/commits/main':
                self.calls['commit_resolution'] += 1
                return httpx.Response(200, json={'sha': commit})
            if path == f'/repos/{name}/git/trees/{commit}':
                self.calls['tree'] += 1
                return httpx.Response(200, json={'tree': f['tree'], 'truncated': False})
        if request.url.host == 'raw.githubusercontent.com':
            prefix = f'/{name}/{commit}/'
            assert request.url.path.startswith(prefix), 'Mutable or wrong-repository source acquisition'
            path = request.url.path.removeprefix(prefix)
            self.calls['source'] += 1
            if path in f['contents']:
                return httpx.Response(200, content=f['contents'][path])
            return httpx.Response(404)
        raise AssertionError(f'Unexpected outbound operation: {request.url.host}')


def normalized(response):
    value = deepcopy(response.model_dump(mode='json'))
    # Only operational metrics differ. Every result, grounding, source range,
    # surface, warning, capability, and coverage field is compared exactly.
    metrics = value.get('repository_code_index', {}).get('metrics', {})
    for key in ('build_time_ms', 'load_time_ms', 'cache_hit', 'persistent_size_bytes',
                'index_size_bytes', 'persistence_status'):
        metrics.pop(key, None)
    (value.get('ingestion_summary') or {}).pop('stage_timings_ms', None)
    ((value.get('appendix') or {}).get('ingestion_summary') or {}).pop('stage_timings_ms', None)
    return value


async def measure(fixture, surface=None):
    replay = Replay(fixture)
    original_client = httpx.AsyncClient
    def client(*args, **kwargs):
        kwargs['transport'] = httpx.MockTransport(replay.handle)
        return original_client(*args, **kwargs)
    before = cache.CACHE.snapshot()
    with patch.object(github_service.httpx, 'AsyncClient', client):
        response = await analyze.analyze_repo(AnalyzeRequest(
            github_url='https://github.com/' + fixture['repository'],
            surface_id=surface), user_id=None)
    after = cache.CACHE.snapshot()
    return response, dict(calls=dict(replay.calls),
        hits=after.get('hits', 0) - before.get('hits', 0),
        index_metrics=response.repository_code_index.get('metrics', {}))


@pytest.fixture(autouse=True)
def isolated_cache(monkeypatch, tmp_path):
    monkeypatch.setenv('WAJEEZ_CODE_INDEX_DIR', str(tmp_path))
    monkeypatch.setenv('WAJEEZ_ANALYSIS_CACHE_ENABLED', 'true')
    monkeypatch.setenv('ENABLE_INITIAL_INDEXING', 'false')
    cache.CACHE.clear()
    code_index._INDEX_CACHE.clear()
    yield
    cache.CACHE.clear()
    code_index._INDEX_CACHE.clear()


def test_production_cold_warm_and_selected_surface_parity():
    fixture = surface_fixture()
    async def run():
        with patch.dict('os.environ', {'WAJEEZ_ANALYSIS_CACHE_ENABLED': 'false'}):
            uncached, _ = await measure(fixture)
        cold, _ = await measure(fixture)
        warm, metrics = await measure(fixture)
        assert normalized(uncached) == normalized(cold) == normalized(warm)
        assert metrics['index_metrics']['cache_hit'] is True
        assert metrics['hits'] > 0
        choices = cold.surface_selection.candidate_surfaces
        assert len(choices) == 2
        for choice in choices:
            cache.CACHE.clear()
            await measure(fixture)
            selected, followup = await measure(fixture, choice.surface_id)
            with patch.dict('os.environ', {'WAJEEZ_ANALYSIS_CACHE_ENABLED': 'false'}):
                baseline, baseline_metrics = await measure(fixture, choice.surface_id)
            selected_warm, _ = await measure(fixture, choice.surface_id)
            assert normalized(selected) == normalized(baseline) == normalized(selected_warm)
            assert followup['hits'] > 0
            assert followup['calls'].get('source', 0) < baseline_metrics['calls']['source']
            other_roots = [c.root + '/' for c in choices if c.surface_id != choice.surface_id]
            assert all(not any(f.path.startswith(root) for root in other_roots)
                       for f in selected.important_files_content if f.path.endswith('.ts'))
    asyncio.run(run())


def test_branch_advance_does_not_reuse_previous_commit():
    fixture = surface_fixture()
    updated = deepcopy(fixture)
    updated['commit'] = 'd' * 40
    async def run():
        await measure(fixture)
        _, after = await measure(updated)
        assert after['index_metrics']['cache_hit'] is False
        assert after['calls']['commit_resolution'] == 1
        assert after['calls']['source'] > 0
    asyncio.run(run())
