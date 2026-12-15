"""Bounded evidence cleanup independent of successful analysis writes."""
import asyncio
from contextlib import asynccontextmanager
import logging

from app.services import ask_evidence_bundle

logger = logging.getLogger(__name__)


async def run_cleanup(stop: asyncio.Event, *, interval_seconds: float = 60.0) -> None:
    while not stop.is_set():
        try:
            await ask_evidence_bundle.cleanup_ask_evidence_bundles(limit=64)
        except ask_evidence_bundle.AskPersistenceError:
            logger.warning('Ask evidence cleanup unavailable; the next bounded pass will retry.')
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval_seconds)
        except asyncio.TimeoutError:
            pass


@asynccontextmanager
async def evidence_lifespan(app):
    stop = asyncio.Event()
    task = asyncio.create_task(run_cleanup(stop))
    try:
        yield
    finally:
        stop.set()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
