"""Persistence contracts against the real HTTP boundary, without a database migration."""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json

import httpx
import pytest

from app.services import ask_evidence_bundle as bundles
from test_phase4_ask_retrieval import fixture_bundle

USER = '11111111-1111-4111-8111-111111111111'
PRINCIPAL = 'user:' + USER


class SharedStore:
    """PostgREST test boundary; lifecycle changes are explicit test fixtures."""
    def __init__(self):
        self.rows = {}
        self.links = {}
        self.history = {}
        self.write_status = 201
        self.read_status = 200
        self.cleanup_status = 200
        self.discard_write = False

    def handle(self, request):
        assert request.headers.get('authorization') == 'Bearer fixture-service-key'
        assert request.headers.get('apikey') == 'fixture-service-key'
        if request.url.path.endswith('/rpc/cleanup_ask_evidence_bundles'):
            if self.cleanup_status != 200:
                return httpx.Response(self.cleanup_status)
            limit = json.loads(request.content)['p_limit']
            assert 1 <= limit <= 256
            now = datetime.now(timezone.utc)
            expired = [key for key, row in self.rows.items()
                       if not self.links.get(key) and row.get('expires_at')
                       and datetime.fromisoformat(row['expires_at']) <= now][:limit]
            for key in expired:
                del self.rows[key]
            return httpx.Response(200, json=len(expired))
        if request.url.path.endswith('/ask_evidence_history_links'):
            key = request.url.params['context_id_hash'].removeprefix('eq.')
            return httpx.Response(200, json=[{'history_id': n, 'history': self.history.get(n)}
                                             for n in self.links.get(key, [])][:64])
        assert request.url.path.endswith('/ask_evidence_bundles')
        if request.method == 'POST':
            if self.write_status != 201:
                return httpx.Response(self.write_status)
            row = json.loads(request.content)
            if not self.discard_write:
                self.rows[row['context_id_hash']] = row
            return httpx.Response(201)
        assert request.method == 'GET'
        if self.read_status != 200:
            return httpx.Response(self.read_status)
        key = request.url.params['context_id_hash'].removeprefix('eq.')
        return httpx.Response(200, json=[self.rows[key]] if key in self.rows else [])

    def retain(self, handle, history='history-one'):
        key = hashlib.sha256(handle.encode()).hexdigest()
        self.links.setdefault(key, []).append(history)
        self.rows[key]['retained'] = True
        self.rows[key]['expires_at'] = None
        row = self.rows[key]
        self.history[history] = {'user_id': row['user_id'], 'context_id': handle,
                                'index': {'repository': row['repository'], 'ref': row['ref']},
                                'selection': row['surface_selection']}

    def delete_history(self, handle, history):
        key = hashlib.sha256(handle.encode()).hexdigest()
        self.links[key].remove(history)
        if not self.links[key]:
            del self.rows[key]
            del self.links[key]


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv('ENVIRONMENT', 'production')
    monkeypatch.setenv('SUPABASE_URL', 'https://fixture.invalid')
    monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY', 'fixture-service-key')
    monkeypatch.setenv('WAJEEZ_ASK_EVIDENCE_DIR', str(tmp_path))
    shared = SharedStore()
    real_client = httpx.AsyncClient
    def client(*args, **kwargs):
        kwargs['transport'] = httpx.MockTransport(shared.handle)
        return real_client(*args, **kwargs)
    monkeypatch.setattr(bundles.httpx, 'AsyncClient', client)
    return shared


def load(handle, principal=PRINCIPAL, ref='a' * 40, **kwargs):
    return bundles.load_ask_evidence_bundle(handle, principal=principal,
                repository='example/library', ref=ref, **kwargs)


def test_retained_history_survives_day_and_independent_local_cache(store, tmp_path, monkeypatch):
    async def run():
        handle = await bundles.save_ask_evidence_bundle(fixture_bundle(), principal=PRINCIPAL)
        store.retain(handle)
        monkeypatch.setattr(bundles.time, 'time', lambda: 10**12)
        monkeypatch.setenv('WAJEEZ_ASK_EVIDENCE_DIR', str(tmp_path / 'second-host'))
        result = await load(handle)
        assert result and result['ref'] == 'a' * 40
    asyncio.run(run())


@pytest.mark.parametrize('failure', ['write', 'discard', 'read', 'unconfigured'])
def test_production_never_issues_local_only_or_unreadable_handle(store, monkeypatch, failure):
    if failure == 'write': store.write_status = 503
    if failure == 'discard': store.discard_write = True
    if failure == 'read': store.read_status = 503
    if failure == 'unconfigured': monkeypatch.setenv('SUPABASE_URL', '')
    async def run():
        with pytest.raises(bundles.AskPersistenceError):
            await bundles.save_ask_evidence_bundle(fixture_bundle(), principal=PRINCIPAL)
    asyncio.run(run())


def test_saved_deletion_is_authoritative_and_multiple_history_links_are_preserved(store):
    async def run():
        handle = await bundles.save_ask_evidence_bundle(fixture_bundle(), principal=PRINCIPAL)
        store.retain(handle, 'one')
        store.retain(handle, 'two')
        store.delete_history(handle, 'one')
        assert await load(handle)
        store.delete_history(handle, 'two')
        assert await load(handle) is None
    asyncio.run(run())


def test_guest_expiry_and_owner_revision_surface_handle_checks(store, monkeypatch):
    async def run():
        b = fixture_bundle()
        b['surface_selection'] = {'analysis_mode': 'selected_product', 'selected_surface_id': 'alpha'}
        guest = 'guest-session:' + 'b' * 64
        handle = await bundles.save_ask_evidence_bundle(b, principal=guest)
        assert await load(handle, principal=guest, surface_selection=b['surface_selection'])
        assert await load(handle, principal=PRINCIPAL) is None
        assert await load(handle, principal=guest, ref='c' * 40) is None
        assert await load(handle, principal=guest, surface_selection={'selected_surface_id': 'beta'}) is None
        assert await load('not-a-handle', principal=guest) is None
        monkeypatch.setattr(bundles.time, 'time', lambda: 10**12)
        assert await load(handle, principal=guest) is None
    asyncio.run(run())


def test_cleanup_is_bounded_preserves_history_and_reports_http_failure(store):
    async def run():
        saved = await bundles.save_ask_evidence_bundle(fixture_bundle(), principal=PRINCIPAL)
        store.retain(saved)
        for n in range(4):
            handle = await bundles.save_ask_evidence_bundle(fixture_bundle(), principal='guest-session:' + str(n))
            store.rows[hashlib.sha256(handle.encode()).hexdigest()]['expires_at'] = '2000-01-01T00:00:00+00:00'
        assert await bundles.cleanup_ask_evidence_bundles(limit=2) == 2
        assert len(store.rows) == 3 and await load(saved)
        store.cleanup_status = 503
        with pytest.raises(bundles.AskPersistenceError):
            await bundles.cleanup_ask_evidence_bundles(limit=2)
    asyncio.run(run())


def test_remote_failure_after_saved_read_never_revives_stale_local_context(store):
    async def run():
        handle = await bundles.save_ask_evidence_bundle(fixture_bundle(), principal=PRINCIPAL)
        store.retain(handle)
        assert await load(handle)
        store.read_status = 503
        with pytest.raises(bundles.AskPersistenceError):
            await load(handle)
    asyncio.run(run())


def test_production_capacity_and_invalid_handoff_never_become_silent_missing_ids(store, monkeypatch):
    monkeypatch.setattr(bundles, 'MAX_BUNDLE_BYTES', 16)
    async def run():
        with pytest.raises(bundles.AskPersistenceError):
            await bundles.save_ask_evidence_bundle(fixture_bundle(), principal=PRINCIPAL)
        with pytest.raises(bundles.AskPersistenceError):
            await bundles.save_ask_evidence_bundle({'repository': 'example/library', 'ref': 'main'}, principal=PRINCIPAL)
    asyncio.run(run())


def test_retention_metadata_cannot_rebind_user_or_revive_unlinked_record(store, monkeypatch):
    async def run():
        handle = await bundles.save_ask_evidence_bundle(fixture_bundle(), principal=PRINCIPAL)
        key = hashlib.sha256(handle.encode()).hexdigest()
        store.rows[key]['retained'] = True
        store.rows[key]['expires_at'] = None
        monkeypatch.setattr(bundles.time, 'time', lambda: 10**12)
        assert await load(handle) is None
        store.links[key] = ['history']
        store.rows[key]['user_id'] = '22222222-2222-4222-8222-222222222222'
        assert await load(handle) is None
    asyncio.run(run())


def test_legacy_retention_uses_actual_history_surface_before_overriding_expiry(store, monkeypatch):
    async def run():
        b = fixture_bundle()
        b['surface_selection'] = {'analysis_mode': 'selected_product', 'selected_surface_id': 'alpha'}
        handle = await bundles.save_ask_evidence_bundle(b, principal=PRINCIPAL)
        store.retain(handle)
        key = hashlib.sha256(handle.encode()).hexdigest()
        store.rows[key]['surface_selection'] = None  # Legacy SQL metadata.
        monkeypatch.setattr(bundles.time, 'time', lambda: 10**12)
        assert await load(handle, surface_selection=b['surface_selection'])
        store.history['history-one']['selection']['selected_surface_id'] = 'beta'
        assert await load(handle) is None
    asyncio.run(run())
