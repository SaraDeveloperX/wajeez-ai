import asyncio

from app.services import ask_evidence_bundle as bundles


def test_cleanup_worker_retries_without_analyze_writes_and_stops(monkeypatch):
    from app.services.ask_evidence_cleanup import run_cleanup
    calls = []
    stop = asyncio.Event()
    async def cleanup(**kwargs):
        calls.append(kwargs['limit'])
        if len(calls) == 1:
            raise bundles.AskPersistenceError('fixture unavailable')
        stop.set()
        return 1
    monkeypatch.setattr(bundles, 'cleanup_ask_evidence_bundles', cleanup)
    asyncio.run(run_cleanup(stop, interval_seconds=0.001))
    assert calls == [64, 64]
