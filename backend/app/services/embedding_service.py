"""Create bounded embedding batches via the OpenAI embeddings API."""

from __future__ import annotations

import logging
import os

import httpx

logger = logging.getLogger(__name__)

EMBEDDING_MODEL = "text-embedding-3-small"
EMBEDDING_DIM = 1536
MAX_EMBEDDING_BATCH_SIZE = 64
EMBEDDING_REQUEST_TIMEOUT_SECONDS = 20.0


def _get_api_key() -> str | None:
    return os.environ.get("OPENAI_API_KEY", "") or None


async def embed_texts(texts: list[str]) -> list[list[float]] | None:
    """Embed texts in bounded batches, returning None on provider failure."""
    api_key = _get_api_key()
    if not api_key:
        logger.info("OPENAI_API_KEY not set; skipping embedding.")
        return None

    if not texts:
        return []

    url = "https://api.openai.com/v1/embeddings"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    embeddings: list[list[float]] = []

    try:
        async with httpx.AsyncClient(
            timeout=EMBEDDING_REQUEST_TIMEOUT_SECONDS
        ) as client:
            for start in range(0, len(texts), MAX_EMBEDDING_BATCH_SIZE):
                batch = texts[start : start + MAX_EMBEDDING_BATCH_SIZE]
                response = await client.post(
                    url,
                    headers=headers,
                    json={"model": EMBEDDING_MODEL, "input": batch},
                )
                response.raise_for_status()

                data = response.json()
                sorted_data = sorted(data["data"], key=lambda item: item["index"])
                batch_embeddings = [item["embedding"] for item in sorted_data]
                if len(batch_embeddings) != len(batch):
                    logger.warning(
                        "Embedding response count did not match the request batch."
                    )
                    return None
                embeddings.extend(batch_embeddings)
    except httpx.TimeoutException:
        logger.warning("Embedding request timed out.")
        return None
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
        logger.warning("Embedding call failed: %s", type(exc).__name__)
        return None

    return embeddings
