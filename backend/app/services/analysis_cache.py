"""Bounded, exact-input memoization before validation; never an answer cache.

Only immutable public-repository analysis contexts enable reuse. Source bodies
stay in process memory. Objects are copied on both boundaries and checked for
accidental corruption. Cache errors are optimization misses, never failures of
the underlying operation. No credentials, source, or identity keys are logged.
"""
from __future__ import annotations

from collections import Counter, OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, fields, is_dataclass
from functools import lru_cache, wraps
import hashlib
from importlib.metadata import version
import json
import logging
import os
from pathlib import Path
import re
import sys
from threading import RLock
import time

PIPELINE_VERSION = '16B.1'
_CONTEXT = ContextVar('deterministic_cache_context', default=None)
logger = logging.getLogger(__name__)


def immutable_ref(ref: str) -> bool:
    return bool(re.fullmatch(r'[0-9a-fA-F]{40}|[0-9a-fA-F]{64}', ref))


def enabled() -> bool:
    return os.getenv('WAJEEZ_ANALYSIS_CACHE_ENABLED', 'true').lower() not in {'0', 'false', 'no', 'off'}


@lru_cache(maxsize=1)
def _code_version() -> str:
    digest = hashlib.sha256(sys.version.encode())
    app = Path(__file__).resolve().parents[1]
    for path in sorted(app.rglob('*.py')):
        digest.update(path.relative_to(app).as_posix().encode())
        digest.update(path.read_bytes())
    digest.update((app.parent / 'requirements.txt').read_bytes())
    for package in ('tree-sitter', 'tree-sitter-language-pack'):
        digest.update(f'{package}:{version(package)}'.encode())
    return digest.hexdigest()


def pipeline_version() -> str:
    # Configuration changes cannot reuse incompatible analysis decisions.
    config = sorted((k, v) for k, v in os.environ.items()
                    if k.startswith('WAJEEZ_') and 'CACHE' not in k and k != 'WAJEEZ_CODE_INDEX_DIR')
    return hashlib.sha256(json.dumps([PIPELINE_VERSION, _code_version(), config]).encode()).hexdigest()


def _plain(value):
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (set, frozenset)):
        if all(isinstance(v, str) for v in value):
            return sorted(value)
        return sorted((_plain(v) for v in value), key=lambda v: json.dumps(v, sort_keys=True))
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if is_dataclass(value) and not isinstance(value, type):
        return [type(value).__module__, type(value).__qualname__,
                {field.name: _plain(getattr(value, field.name)) for field in fields(value)}]
    raise TypeError('Unsupported cache value')


def fingerprint(value) -> str:
    return hashlib.sha256(json.dumps(_plain(value), sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _size(value, seen=None) -> int:
    seen = set() if seen is None else seen
    if id(value) in seen:
        return 0
    seen.add(id(value))
    total = sys.getsizeof(value)
    if isinstance(value, dict):
        total += sum(_size(k, seen) + _size(v, seen) for k, v in value.items())
    elif isinstance(value, (list, tuple, set, frozenset)):
        total += sum(_size(v, seen) for v in value)
    elif hasattr(value, '__dict__'):
        total += _size(vars(value), seen)
    return total


@dataclass
class _Entry:
    value: object
    checksum: str
    size: int
    created: float


class BoundedCache:
    def __init__(self, *, max_bytes=64 * 1024 * 1024, max_entries=1024, ttl_seconds=1800):
        self.max_bytes = max(0, max_bytes)
        self.max_entries = max(0, max_entries)
        self.ttl_seconds = max(0, ttl_seconds)
        self._entries = OrderedDict()
        self._bytes = 0
        self._next_expiry = float('inf')
        self._lock = RLock()
        self._stats = Counter()

    def _drop(self, key):
        self._bytes -= self._entries.pop(key).size

    def _expire(self):
        now = time.monotonic()
        if now < self._next_expiry:
            return
        for key, entry in list(self._entries.items()):
            if now - entry.created >= self.ttl_seconds:
                self._drop(key)
                self._stats['expired'] += 1
        self._next_expiry = min((entry.created + self.ttl_seconds for entry in self._entries.values()), default=float('inf'))

    def get(self, key):
        with self._lock:
            self._expire()
            entry = self._entries.get(key)
            if entry is not None:
                try:
                    if fingerprint(entry.value) != entry.checksum:
                        raise ValueError('Cache checksum mismatch')
                    result = deepcopy(entry.value)
                except Exception:
                    self._drop(key)
                    self._stats['corruptions'] += 1
                else:
                    self._entries.move_to_end(key)
                    self._stats['hits'] += 1
                    self._stats[f'{key[0]}_hits'] += 1
                    return result
            self._stats['misses'] += 1
            self._stats[f'{key[0]}_misses'] += 1
            return None

    def put(self, key, value):
        try:
            copied = deepcopy(value)
            checksum = fingerprint(copied)
            size = _size(copied) + _size(key) + 512
        except Exception:
            with self._lock:
                self._stats['errors'] += 1
            return
        with self._lock:
            self._expire()
            if size > self.max_bytes or not self.max_entries:
                self._stats['oversized'] += 1
                return
            if key in self._entries:
                self._drop(key)
            while self._entries and (self._bytes + size > self.max_bytes or len(self._entries) >= self.max_entries):
                self._drop(next(iter(self._entries)))
                self._stats['evictions'] += 1
            created = time.monotonic()
            self._entries[key] = _Entry(copied, checksum, size, created)
            self._next_expiry = min(self._next_expiry, created + self.ttl_seconds)
            self._bytes += size
            self._stats['writes'] += 1

    def snapshot(self):
        with self._lock:
            self._expire()
            stats = dict(self._stats)
            hits, misses = stats.get('hits', 0), stats.get('misses', 0)
            return {**stats, 'entries': len(self._entries), 'storage_bytes': self._bytes,
                    'max_bytes': self.max_bytes, 'max_entries': self.max_entries,
                    'hit_rate': hits / (hits + misses) if hits + misses else 0.0}

    def clear(self):
        with self._lock:
            self._entries.clear()
            self._bytes = 0
            self._next_expiry = float('inf')
            self._stats.clear()


CACHE = BoundedCache()


@contextmanager
def analysis_context(repository, commit, surface):
    token = _CONTEXT.set((repository.casefold(), commit.lower(), surface))
    try:
        yield
    finally:
        _CONTEXT.reset(token)


def _key(namespace, inputs, shared=False):
    context = _CONTEXT.get()
    if not enabled() or context is None or not immutable_ref(context[1]):
        return None
    repository, commit, surface = context
    return (namespace, repository, commit, '*' if shared else surface,
            pipeline_version(), fingerprint(inputs))


def memoize(namespace, *, shared=False):
    """Memoize pure extraction only; all validation callers still execute."""
    def decorate(function):
        @wraps(function)
        def wrapped(*args, **kwargs):
            try:
                key = _key(namespace, (args, kwargs), shared)
                hit = CACHE.get(key) if key else None
            except Exception:
                key, hit = None, None
            if hit is not None:
                return hit
            result = function(*args, **kwargs)
            if key is not None:
                try:
                    CACHE.put(key, result)
                except Exception:
                    pass
            return result
        return wrapped
    return decorate


async def cached_source(path, limit, fetch):
    # Path + exact read limit: a permissive index read cannot bypass a smaller
    # analysis limit. Only successful already-sanitized UTF-8 reads are stored.
    try:
        key = _key('source', (path, limit), shared=True)
        hit = CACHE.get(key) if key else None
    except Exception:
        key, hit = None, None
    if hit is not None:
        return hit
    result = await fetch()
    if (key and isinstance(result, dict) and result.get('ok') is True
            and isinstance(result.get('content'), str)
            and len(result['content'].encode('utf-8')) <= limit):
        try:
            CACHE.put(key, result)
        except Exception:
            pass
    return result


def request_cache_context(function):
    @wraps(function)
    async def wrapped(*args, **kwargs):
        token = _CONTEXT.set(None)
        try:
            return await function(*args, **kwargs)
        finally:
            _CONTEXT.reset(token)
            try:
                from app.analyzers.repository_code_index import _INDEX_CACHE, _index_directory
                from app.services.index_cache_storage import snapshot
                logging.getLogger('app.api.analyze').info('analysis_cache %s', json.dumps({
                    'artifacts': CACHE.snapshot(), 'index_memory': _INDEX_CACHE.snapshot(),
                    'index_disk': snapshot(_index_directory()),
                }, sort_keys=True))
            except Exception:
                pass
    return wrapped


def set_analysis_identity(repository, commit, surface):
    # Called inside request_cache_context, whose finally resets on cancellation.
    _CONTEXT.set((repository.casefold(), commit.lower(), surface))
