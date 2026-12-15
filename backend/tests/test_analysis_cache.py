import asyncio

from app.services import analysis_cache as cache


COMMIT = 'a' * 40


def test_input_fingerprint_is_order_independent_and_content_sensitive():
    assert cache.fingerprint({'paths': {'a.py', 'b.py'}}) == cache.fingerprint({'paths': {'b.py', 'a.py'}})
    assert cache.fingerprint({'paths': {'a.py'}}) != cache.fingerprint({'paths': {'b.py'}})
    assert cache.fingerprint({'content': 'return 1'}) != cache.fingerprint({'content': 'return 2'})


def test_identity_scope_inputs_version_and_mutation_isolation():
    store = cache.BoundedCache(max_bytes=100_000, max_entries=4)
    key = ('repo', COMMIT, 'alpha', 'v1', 'inputs')
    original = {'nested': [1]}
    store.put(key, original)
    original['nested'].append(2)
    hit = store.get(key)
    assert hit == {'nested': [1]}
    hit['nested'].append(3)
    assert store.get(key) == {'nested': [1]}
    for position in range(len(key)):
        other = list(key)
        other[position] += '-different'
        assert store.get(tuple(other)) is None


def test_corruption_recomputes_and_lru_storage_is_bounded():
    store = cache.BoundedCache(max_bytes=20_000, max_entries=2)
    store.put(('a',), {'items': [1]})
    store._entries[('a',)].value['items'].append(99)
    assert store.get(('a',)) is None
    for name in ('a', 'b', 'c'):
        store.put((name,), {'items': [name]})
    assert store.get(('a',)) is None
    store.put(('huge',), {'body': 'x' * 30_000})
    stats = store.snapshot()
    assert stats['entries'] <= 2 and stats['storage_bytes'] <= 20_000
    assert stats['corruptions'] == 1 and stats['evictions'] >= 1
    assert stats['oversized'] == 1


def test_memoization_requires_commit_and_preserves_scope_and_validation(monkeypatch):
    monkeypatch.setattr(cache, 'CACHE', cache.BoundedCache())
    calls = []

    @cache.memoize('test')
    def extract(value):
        calls.append(value)
        return {'value': value}

    for _ in range(2):
        with cache.analysis_context('owner/repo', 'main', 'alpha'):
            extract(1)
    assert len(calls) == 2
    for scope in ('alpha', 'alpha', 'beta'):
        with cache.analysis_context('owner/repo', COMMIT, scope):
            assert extract(1) == {'value': 1}
    assert len(calls) == 4
    with cache.analysis_context('owner/repo', 'b' * 40, 'alpha'):
        extract(1)
    assert len(calls) == 5
    monkeypatch.setattr(cache, 'PIPELINE_VERSION', 'incompatible')
    with cache.analysis_context('owner/repo', COMMIT, 'alpha'):
        extract(1)
    assert len(calls) == 6


def test_acquisition_failures_are_not_cached(monkeypatch):
    monkeypatch.setattr(cache, 'CACHE', cache.BoundedCache())
    calls = []

    async def fetch():
        calls.append(1)
        return {'ok': len(calls) > 1, 'content': 'hello', 'size': 5}

    async def run():
        with cache.analysis_context('owner/repo', COMMIT, None):
            assert not (await cache.cached_source('a.py', 10, fetch))['ok']
            assert (await cache.cached_source('a.py', 10, fetch))['ok']
            assert (await cache.cached_source('a.py', 10, fetch))['ok']
            await cache.cached_source('a.py', 4, fetch)
    asyncio.run(run())
    assert len(calls) == 3


def test_disabled_cache_never_reuses(monkeypatch):
    monkeypatch.setenv('WAJEEZ_ANALYSIS_CACHE_ENABLED', 'false')
    calls = []
    @cache.memoize('disabled')
    def compute():
        calls.append(1)
        return {'ok': True}
    with cache.analysis_context('owner/repo', COMMIT, None):
        compute()
        compute()
    assert len(calls) == 2


def test_ttl_and_cache_backend_failure_fall_back(monkeypatch):
    store = cache.BoundedCache(ttl_seconds=0)
    store.put(('test',), {'value': 1})
    assert store.get(('test',)) is None
    assert store.snapshot()['expired'] == 1
    monkeypatch.setattr(cache, 'CACHE', cache.BoundedCache())
    def broken(*args):
        raise OSError('cache unavailable')
    monkeypatch.setattr(cache.CACHE, 'put', broken)
    @cache.memoize('test')
    def compute():
        return {'value': 1}
    with cache.analysis_context('o/r', COMMIT, None):
        assert compute() == {'value': 1}
        monkeypatch.setattr(cache.CACHE, 'get', broken)
        assert compute() == {'value': 1}


def test_warm_extraction_reexecutes_evidence_and_semantic_validators(monkeypatch):
    from app.analyzers import evidence_ir
    monkeypatch.setattr(cache, 'CACHE', cache.BoundedCache())
    counts = {'evidence': 0, 'semantic': 0}
    original_evidence = evidence_ir.validate_evidence_ir
    original_semantic = evidence_ir._apply_semantic_contracts
    def validate(*args, **kwargs):
        counts['evidence'] += 1
        return original_evidence(*args, **kwargs)
    def semantic(*args, **kwargs):
        counts['semantic'] += 1
        return original_semantic(*args, **kwargs)
    monkeypatch.setattr(evidence_ir, 'validate_evidence_ir', validate)
    monkeypatch.setattr(evidence_ir, '_apply_semantic_contracts', semantic)
    content = [{'path': 'a.py', 'content': 'def run():\n    return 1\n'}]
    with cache.analysis_context('o/r', COMMIT, 'alpha'):
        first = evidence_ir.build_evidence_ir(content, known_paths={'a.py'})
        second = evidence_ir.build_evidence_ir(content, known_paths={'a.py'})
    assert first.to_dict() == second.to_dict()
    assert counts == {'evidence': 2, 'semantic': 2}
    assert cache.CACHE.snapshot()['python_extraction_hits'] == 1


def test_concurrent_request_scopes_and_cancellation_are_isolated(monkeypatch):
    monkeypatch.setattr(cache, 'CACHE', cache.BoundedCache())
    @cache.memoize('scope')
    def compute():
        return {'scope': cache._CONTEXT.get()[2]}
    @cache.request_cache_context
    async def request(scope):
        cache.set_analysis_identity('o/r', COMMIT, scope)
        await asyncio.sleep(0)
        return compute()
    async def run():
        values = await asyncio.gather(request('alpha'), request('beta'))
        assert values == [{'scope': 'alpha'}, {'scope': 'beta'}]
        assert cache._CONTEXT.get() is None
        task = asyncio.create_task(request('cancelled'))
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        assert cache._CONTEXT.get() is None
    asyncio.run(run())


def test_full_index_acquisition_does_not_duplicate_the_persistent_catalog_cache(monkeypatch):
    from app.services import github_service
    monkeypatch.setattr(cache, 'CACHE', cache.BoundedCache())
    calls = []
    async def fetch(*args, **kwargs):
        calls.append(1)
        return {'ok': True, 'content': 'def run(): pass', 'size': 15}
    monkeypatch.setattr(github_service, '_fetch_file_content_uncached', fetch)
    async def run():
        with cache.analysis_context('o/r', COMMIT, None):
            for _ in range(2):
                await github_service.fetch_code_index_source_content('o', 'r', COMMIT, 'a.py')
            for _ in range(2):
                await github_service.fetch_file_content('o', 'r', COMMIT, 'a.py')
    asyncio.run(run())
    assert len(calls) == 3
    assert cache.CACHE.snapshot()['entries'] == 1
