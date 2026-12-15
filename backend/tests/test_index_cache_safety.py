import asyncio
import gzip
import json

from app.analyzers import repository_code_index as index
from app.services import analysis_cache as cache
from app.services import index_cache_storage as disk

SHA = 'b' * 40


def test_mutable_refs_and_failed_builds_never_reused(tmp_path, monkeypatch):
    monkeypatch.setenv('WAJEEZ_CODE_INDEX_DIR', str(tmp_path))
    calls = []
    async def fetch(*args, **kwargs):
        calls.append(1)
        return {'ok': False}
    async def run(ref):
        return await index.build_repository_code_index(owner='o', repo='r', ref=ref,
            raw_tree=[{'path': 'a.py', 'type': 'blob', 'sha': 's'}], fetcher=fetch)
    for ref in ('main', 'main', SHA, SHA):
        result = asyncio.run(run(ref))
        assert not result['metrics']['cache_hit']
    assert len(calls) == 4


def test_disk_integrity_version_limits_and_recovery(tmp_path, monkeypatch):
    monkeypatch.setattr(disk, 'MAX_ENTRIES', 2)
    monkeypatch.setattr(disk, 'MAX_STORAGE_BYTES', 2000)
    for number in range(5):
        disk.save(tmp_path / (f'{number:064x}' + '.json.gz'), {'value': number})
    stats = disk.snapshot(tmp_path)
    assert stats['entries'] == 2 and stats['storage_bytes'] <= 2000
    path = tmp_path / (f'{4:064x}' + '.json.gz')
    assert disk.load(path)[0] == {'value': 4}
    raw = json.loads(gzip.decompress(path.read_bytes()))
    raw['payload'] = '{"value":99}'
    path.write_bytes(gzip.compress(json.dumps(raw).encode()))
    assert disk.load(path) is None
    disk.save(path, {'value': 4})
    monkeypatch.setattr(cache, 'PIPELINE_VERSION', 'future')
    assert disk.load(path) is None
    path.write_bytes(b'broken')
    assert disk.load(path) is None


def test_no_latest_commit_fallback():
    assert index.cached_repository_code_index('o/r', '') is None


def test_chat_descriptor_uses_immutable_index_commit(monkeypatch):
    from app.api import chat
    from app.schemas.analyze_schema import ChatRequest
    observed = []
    real = index.build_repository_code_index_from_contents(
        [{'path': 'a.py', 'content': 'def run():\n    return 1\n'}],
        known_paths={'a.py'}, repository='o/r', ref=SHA, lazy_relationships=True)
    def lookup(repository, ref):
        observed.append((repository, ref))
        return real if ref == SHA else None
    monkeypatch.setattr(chat, 'cached_repository_code_index', lookup)
    response = asyncio.run(chat.chat_with_repo(ChatRequest(
        question='Where is `run` defined in `a.py`?',
        analysis_context={'repository': {'owner': 'o', 'name': 'r', 'full_name': 'o/r'},
                          'metadata': {'default_branch': 'main'},
                          'repository_code_index': index.repository_code_index_descriptor(real),
                          'rag_indexing': {'status': 'not_started'}}), user_id=None))
    assert observed == [('o/r', SHA)]
    assert response.sources and response.sources[0].file_path == 'a.py'


def test_client_inline_index_cannot_overwrite_shared_index(monkeypatch):
    from app.api import chat
    from app.schemas.analyze_schema import ChatRequest
    real = index.build_repository_code_index_from_contents(
        [{'path': 'a.py', 'content': 'def run():\n    return 1\n'}],
        known_paths={'a.py'}, repository='o/r', ref=SHA, lazy_relationships=True)
    index.register_repository_code_index(real)
    supplied = {**real, 'client_marker': 'must not persist'}
    asyncio.run(chat.chat_with_repo(ChatRequest(
        question='Where is `run` defined in `a.py`?',
        analysis_context={'repository': {'owner': 'o', 'name': 'r', 'full_name': 'o/r'},
                          'metadata': {'default_branch': SHA},
                          'repository_code_index': supplied,
                          'rag_indexing': {'status': 'not_started'}}), user_id=None))
    assert 'client_marker' not in index.cached_repository_code_index('o/r', SHA)


def test_build_recomputes_after_corruption_commit_or_pipeline_change(tmp_path, monkeypatch):
    monkeypatch.setenv('WAJEEZ_CODE_INDEX_DIR', str(tmp_path))
    calls = []
    async def fetch(*args, **kwargs):
        calls.append(1)
        return {'ok': True, 'content': 'def run():\n    return 1\n'}
    def build(ref=SHA, truncated=False):
        return asyncio.run(index.build_repository_code_index(owner='o', repo='r', ref=ref,
            raw_tree=[{'path': 'a.py', 'type': 'blob', 'sha': 'x'}],
            fetcher=fetch, tree_truncated=truncated))
    build()
    assert build()['metrics']['cache_hit'] is True
    index._index_path('o/r', SHA).write_bytes(b'corrupt')
    assert not build()['metrics']['cache_hit']
    assert not build('c' * 40)['metrics']['cache_hit']
    monkeypatch.setattr(cache, 'PIPELINE_VERSION', 'incompatible')
    assert not build()['metrics']['cache_hit']
    assert not build(truncated=True)['metrics']['cache_hit']
    assert len(calls) == 5


def test_persistence_failure_does_not_fail_analysis(monkeypatch):
    def broken(*args):
        raise OSError('read-only volume')
    monkeypatch.setattr(index, '_persist_repository_code_index', broken)
    monkeypatch.setattr(index, '_load_persisted_repository_code_index', lambda *a: None)
    result = asyncio.run(index.build_repository_code_index(owner='o', repo='r', ref=SHA,
        raw_tree=[{'path': 'a.py', 'type': 'blob'}],
        preloaded_contents=[{'path': 'a.py', 'content': 'def run():\n    return 1\n'}]))
    assert result['complete']
    assert result['metrics']['persistent_size_bytes'] == 0
    assert result['metrics']['persistence_status'] == 'unavailable'


def test_expanded_disk_payload_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(disk, 'MAX_ENTRY_BYTES', 1000)
    path = tmp_path / ('a' * 64 + '.json.gz')
    path.write_bytes(gzip.compress(b'x' * 5000))
    assert disk.load(path) is None


def test_concurrent_disk_writes_keep_count_and_byte_bounds(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    monkeypatch.setattr(disk, 'MAX_ENTRIES', 3)
    monkeypatch.setattr(disk, 'MAX_STORAGE_BYTES', 2000)
    def write(number):
        return disk.save(tmp_path / (f'{number:064x}' + '.json.gz'), {'number': number})
    with ThreadPoolExecutor(max_workers=4) as executor:
        assert all(executor.map(write, range(12)))
    stats = disk.snapshot(tmp_path)
    assert stats['entries'] == 3 and stats['storage_bytes'] <= 2000
    assert not list(tmp_path.glob('index-*.tmp'))
