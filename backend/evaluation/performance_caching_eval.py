"""Offline Phase 16B production-workflow replay, with no outbound requests.

Uses immutable Git objects from existing public snapshots, plus a synthetic
two-surface isolation fixture. Timings exclude the network and fixture loading;
they include all production analysis, validation, projection and cache work.
"""
import asyncio
from collections import Counter
from contextlib import ExitStack
from copy import deepcopy
import hashlib
import json
import logging
from pathlib import Path
import statistics
import subprocess
import tempfile
import time
from unittest.mock import patch

import httpx

from app.api import analyze
from app.schemas.analyze_schema import AnalyzeRequest
from app.services import analysis_cache as cache
from app.services import github_service, index_cache_storage
from app.analyzers import repository_code_index as code_index

ROOT = Path(__file__).resolve().parents[2]
DEST = ROOT / '.artifacts' / 'phase16b-performance-caching'


def public_snapshots():
    inputs = json.loads((ROOT / '.artifacts/phase15a-codeql-shadow/evaluation-inputs.json').read_text(encoding='utf-8'))
    output = []
    for name in ('agronholm/anyio', 'ajv-validator/ajv', 'date-fns/date-fns'):
        record = inputs['repositories'][name]
        root, commit = Path(record['source_root']), record['commit']
        tree_bytes = subprocess.check_output(['git', '-C', str(root), 'ls-tree', '-rlz', commit])
        tree, blobs = [], {}
        for entry in tree_bytes.split(b'\0'):
            if not entry:
                continue
            head, raw_path = entry.split(b'\t', 1)
            mode, kind, sha, size = head.split()
            if kind != b'blob':
                continue
            path = raw_path.decode('utf-8')
            tree.append(dict(path=path, type='blob', sha=sha.decode(), size=int(size)))
            blobs[path] = sha.decode()
        process = subprocess.run(['git', '-C', str(root), 'cat-file', '--batch'],
                                 input=('\n'.join(blobs.values()) + '\n').encode(),
                                 stdout=subprocess.PIPE, check=True)
        contents, offset = {}, 0
        for path, expected in blobs.items():
            end = process.stdout.index(b'\n', offset)
            sha, kind, size = process.stdout[offset:end].split()
            assert sha.decode() == expected and kind == b'blob'
            size = int(size)
            body = process.stdout[end + 1:end + 1 + size]
            assert hashlib.sha1(b'blob ' + str(size).encode() + b'\0' + body).hexdigest() == expected
            contents[path] = body
            offset = end + size + 2
        output.append(dict(repository=name, commit=commit, tree=tree, contents=contents, kind='public_git_snapshot'))
    return output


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


async def measure(fixture, directory, surface=None):
    replay = Replay(fixture)
    original_client = httpx.AsyncClient
    def client(*args, **kwargs):
        kwargs['transport'] = httpx.MockTransport(replay.handle)
        return original_client(*args, **kwargs)
    before = cache.CACHE.snapshot()
    with patch.object(github_service.httpx, 'AsyncClient', client):
        started = time.perf_counter()
        response = await analyze.analyze_repo(AnalyzeRequest(
            github_url='https://github.com/' + fixture['repository'], surface_id=surface), user_id=None)
        seconds = time.perf_counter() - started
    after = cache.CACHE.snapshot()
    hits = after.get('hits', 0) - before.get('hits', 0)
    misses = after.get('misses', 0) - before.get('misses', 0)
    return response, dict(seconds=seconds, calls=dict(replay.calls), hits=hits, misses=misses,
                          hit_rate=hits / (hits + misses) if hits + misses else 0,
                          memory=after, disk=index_cache_storage.snapshot(Path(directory)),
                          index_memory=code_index._INDEX_CACHE.snapshot(),
                          index_metrics=response.repository_code_index.get('metrics', {}))


async def evaluate(fixtures, destination=DEST, repeats=3):
    destination.mkdir(parents=True, exist_ok=True)
    rows = []
    with ExitStack() as stack:
        stack.enter_context(patch.dict('os.environ', {'ENABLE_INITIAL_INDEXING': 'false'}))
        stack.enter_context(patch.object(analyze.logger, 'disabled', True))
        stack.enter_context(patch.object(github_service.logger, 'disabled', True))
        for fixture in fixtures:
            with tempfile.TemporaryDirectory(prefix='wajeez-16b-') as directory:
                with patch.dict('os.environ', {'WAJEEZ_CODE_INDEX_DIR': directory}):
                    cache.CACHE.clear()
                    code_index._INDEX_CACHE.clear()
                    with patch.dict('os.environ', {'WAJEEZ_ANALYSIS_CACHE_ENABLED': 'false'}):
                        uncached, baseline = await measure(fixture, directory)
                    with patch.dict('os.environ', {'WAJEEZ_ANALYSIS_CACHE_ENABLED': 'true'}):
                        cold, cold_metrics = await measure(fixture, directory)
                        warm_samples = []
                        responses = [uncached, cold]
                        for _ in range(repeats):
                            warm, warm_metrics = await measure(fixture, directory)
                            warm_samples.append(warm_metrics)
                            responses.append(warm)
                        norm = normalized(uncached)
                        parity = all(normalized(value) == norm for value in responses)
                        row = dict(repository=fixture['repository'], commit=fixture['commit'], kind=fixture['kind'],
                                   files=len(fixture['tree']), uncached=baseline, cold=cold_metrics,
                                   warm_samples=warm_samples, warm_median_seconds=statistics.median(x['seconds'] for x in warm_samples),
                                   correctness_parity=parity, surfaces=[])
                        for choice in cold.surface_selection.candidate_surfaces[:2]:
                            # Recreate preliminary-only state: no selected-surface artifacts warmed.
                            cache.CACHE.clear()
                            await measure(fixture, directory)
                            selected, followup = await measure(fixture, directory, choice.surface_id)
                            with patch.dict('os.environ', {'WAJEEZ_ANALYSIS_CACHE_ENABLED': 'false'}):
                                selected_uncached, selected_baseline = await measure(fixture, directory, choice.surface_id)
                            selected_warm, selected_warm_metrics = await measure(fixture, directory, choice.surface_id)
                            selection_parity = normalized(selected) == normalized(selected_uncached) == normalized(selected_warm)
                            if fixture['kind'] == 'synthetic_surface_fixture':
                                other_roots = [c.root + '/' for c in cold.surface_selection.candidate_surfaces
                                               if c.surface_id != choice.surface_id]
                                assert all(not any(item.path.startswith(root) for root in other_roots)
                                           for item in selected.important_files_content if item.path.endswith('.ts'))
                            row['surfaces'].append(dict(surface=choice.surface_id, uncached=selected_baseline,
                                followup=followup, warm=selected_warm_metrics, correctness_parity=selection_parity))
                            for label, response in [('uncached', selected_uncached), ('followup', selected), ('warm', selected_warm)]:
                                name = fixture['repository'].replace('/', '__') + '-' + hashlib.sha256(choice.surface_id.encode()).hexdigest()[:12]
                                (destination / f'{name}-{label}.json').write_text(json.dumps(
                                    response.model_dump(mode='json'), ensure_ascii=False, indent=2), encoding='utf-8')
                            parity = parity and selection_parity
                        if fixture['kind'] == 'synthetic_surface_fixture':
                            assert len(row['surfaces']) == 2, 'Surface fixture must exercise real ambiguity and both choices'
                        for label, response in zip(['uncached', 'cold'] + [f'warm-{i}' for i in range(repeats)], responses):
                            (destination / (fixture['repository'].replace('/', '__') + f'-{label}.json')).write_text(
                                json.dumps(response.model_dump(mode='json'), ensure_ascii=False, indent=2), encoding='utf-8')
                        rows.append(row)
                        (destination / 'metrics.json').write_text(json.dumps(rows, indent=2), encoding='utf-8')
                        assert parity, f'Cached/uncached result mismatch: {fixture["repository"]}'
    return rows


if __name__ == '__main__':
    logging.disable(logging.CRITICAL)
    results = asyncio.run(evaluate(public_snapshots() + [surface_fixture()]))
    print(json.dumps([dict(repository=x['repository'], cold=x['cold']['seconds'],
                          warm=x['warm_median_seconds'], parity=x['correctness_parity'],
                          surface_choices=len(x['surfaces'])) for x in results], indent=2))
