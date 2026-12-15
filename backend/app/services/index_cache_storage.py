"""Bounded atomic structural-index persistence; no source-body persistence."""
from contextlib import contextmanager
from collections import Counter
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
from threading import RLock
import time

from app.services.analysis_cache import pipeline_version

MAX_STORAGE_BYTES = 256 * 1024 * 1024
MAX_ENTRY_BYTES = 64 * 1024 * 1024
MAX_ENTRIES = 64
TTL_SECONDS = 24 * 60 * 60
_LOCK = RLock()
_STATS = Counter()


@contextmanager
def _locked(directory):
    directory.mkdir(parents=True, exist_ok=True)
    with _LOCK, (directory / '.cache.lock').open('a+b') as handle:
        handle.seek(0, 2)
        if not handle.tell():
            handle.write(b'0')
            handle.flush()
        handle.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == 'nt':
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


def _entries(directory):
    return [path for path in directory.iterdir()
            if re.fullmatch(r'[0-9a-f]{64}\.json\.gz', path.name) and path.is_file()]


def _prune(directory, reserve=0):
    now = time.time()
    entries = []
    for path in _entries(directory):
        stat = path.stat()
        if now - stat.st_mtime >= TTL_SECONDS or stat.st_size > MAX_ENTRY_BYTES:
            path.unlink()
            _STATS['expired_or_oversized'] += 1
        else:
            entries.append((stat.st_mtime, path, stat.st_size))
    size = sum(item[2] for item in entries)
    entries.sort()
    while entries and (size + reserve > MAX_STORAGE_BYTES or len(entries) + bool(reserve) > MAX_ENTRIES):
        _, path, amount = entries.pop(0)
        path.unlink()
        size -= amount
        _STATS['evictions'] += 1
    # An interrupted writer cannot leave unbounded temporary files behind.
    for path in directory.glob('index-*.tmp'):
        if path.is_file():
            path.unlink()
            _STATS['orphan_temporary_files_removed'] += 1


def save(path: Path, index: dict) -> int:
    payload = json.dumps(index, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if len(payload) > MAX_ENTRY_BYTES:
        _STATS['oversized'] += 1
        return 0
    envelope = json.dumps({'pipeline': pipeline_version(),
                           'sha256': hashlib.sha256(payload).hexdigest(),
                           'payload': payload.decode('utf-8')},
                          ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if len(envelope) > MAX_ENTRY_BYTES:
        _STATS['oversized'] += 1
        return 0
    compressed = gzip.compress(envelope, compresslevel=6, mtime=0)
    if len(compressed) > min(MAX_ENTRY_BYTES, MAX_STORAGE_BYTES) or MAX_ENTRIES < 1:
        _STATS['oversized'] += 1
        return 0
    with _locked(path.parent):
        if path.exists():
            path.unlink()
        _prune(path.parent, len(compressed))
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix='index-', suffix='.tmp', delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(compressed)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
            _STATS['writes'] += 1
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    return len(compressed)


def load(path: Path):
    try:
        with _locked(path.parent):
            _prune(path.parent)
            if not path.is_file():
                _STATS['misses'] += 1
                return None
            size = path.stat().st_size
            with gzip.GzipFile(fileobj=io.BytesIO(path.read_bytes())) as stream:
                raw = stream.read(MAX_ENTRY_BYTES + 1)
            if len(raw) > MAX_ENTRY_BYTES:
                raise ValueError('Oversized expanded cache')
            envelope = json.loads(raw)
            payload = envelope['payload'].encode('utf-8')
            if envelope['pipeline'] != pipeline_version():
                _STATS['version_misses'] += 1
                _STATS['misses'] += 1
                return None
            if hashlib.sha256(payload).hexdigest() != envelope['sha256']:
                raise ValueError('Cache checksum mismatch')
            index = json.loads(payload)
            if not isinstance(index, dict):
                raise ValueError('Invalid cache value')
            _STATS['hits'] += 1
            return index, size
    except (OSError, ValueError, TypeError, KeyError, EOFError, AttributeError):
        _STATS['errors'] += 1
        _STATS['misses'] += 1
        return None


def snapshot(directory: Path):
    try:
        with _locked(directory):
            _prune(directory)
            entries = _entries(directory)
            return {**_STATS, 'entries': len(entries), 'storage_bytes': sum(path.stat().st_size for path in entries),
                    'max_bytes': MAX_STORAGE_BYTES, 'max_entries': MAX_ENTRIES}
    except OSError:
        return {'status': 'unavailable', 'max_bytes': MAX_STORAGE_BYTES, 'max_entries': MAX_ENTRIES}
