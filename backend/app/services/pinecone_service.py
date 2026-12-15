"""Pinecone REST interactions via httpx — no pinecone dependency."""

from __future__ import annotations

import asyncio
import logging
import os
import uuid

logger = logging.getLogger(__name__)

PINECONE_MAX_ATTEMPTS = 2
PINECONE_BACKOFF_SECONDS = 0.25


class RetrievalUnavailableError(RuntimeError):
    """Raised when indexed repository retrieval cannot be attempted reliably."""


def _get_api_key() -> str:
    return os.environ.get("PINECONE_API_KEY", "")


def _get_pinecone_host() -> str:
    return os.environ.get("PINECONE_HOST", "")


def _make_point_id(repo_full_name: str, file_path: str, chunk_index: int) -> str:
    """Deterministic UUID-5 so re-indexing the same chunk overwrites the old point."""
    seed = f"{repo_full_name}/{file_path}/{chunk_index}"
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, seed))


async def _post_with_retry(client, httpx_module, url: str, **kwargs):
    """Retry one transient Pinecone failure with bounded exponential backoff."""
    for attempt in range(PINECONE_MAX_ATTEMPTS):
        try:
            response = await client.post(url, **kwargs)
            response.raise_for_status()
            return response
        except httpx_module.HTTPStatusError as exc:
            status = exc.response.status_code
            transient = status == 429 or status >= 500
            if not transient or attempt + 1 >= PINECONE_MAX_ATTEMPTS:
                raise
        except httpx_module.TransportError:
            if attempt + 1 >= PINECONE_MAX_ATTEMPTS:
                raise
        delay = PINECONE_BACKOFF_SECONDS * (2 ** attempt)
        logger.info('Retrying transient Pinecone request after %.2fs', delay)
        await asyncio.sleep(delay)
    raise RetrievalUnavailableError('Pinecone request attempts were exhausted')


async def upsert_chunks(
    chunks: list[dict],
    embeddings: list[list[float]],
) -> int:
    """Upsert chunk vectors into Pinecone. Returns the number of points upserted.

    *chunks* — list of Chunk dicts from chunker.py
    *embeddings* — matching list of float vectors
    """
    if not chunks or not embeddings:
        return 0

    api_key = _get_api_key()
    host = _get_pinecone_host()
    if not api_key or not host:
        logger.warning("Pinecone env vars missing. Skipping upsert.")
        return 0

    try:
        import httpx
    except ImportError:
        logger.warning("httpx not available for Pinecone upsert.")
        return 0

    # Ensure host doesn't have protocol if it's just a hostname, but support full URLs
    base_url = f"https://{host}" if not host.startswith("http") else host
    url = f"{base_url}/vectors/upsert"
    
    headers = {
        "Api-Key": api_key,
        "Content-Type": "application/json",
        "X-Pinecone-Api-Version": "2024-07",
    }

    vectors = []
    for chunk, vector in zip(chunks, embeddings):
        point_id = _make_point_id(
            chunk["repo_full_name"],
            chunk["file_path"],
            chunk["chunk_index"],
        )
        vectors.append(
            {
                "id": point_id,
                "values": vector,
                "metadata": {
                    "text": chunk.get("text", ""),
                    "repo_full_name": chunk.get("repo_full_name", ""),
                    "file_path": chunk.get("file_path", ""),
                    "chunk_index": chunk.get("chunk_index", 0),
                    "file_name": chunk.get("file_name", ""),
                    "file_extension": chunk.get("file_extension", ""),
                    "folder": chunk.get("folder", ""),
                    "is_readme": chunk.get("is_readme", False),
                    "is_config": chunk.get("is_config", False),
                    "is_package_file": chunk.get("is_package_file", False),
                    "repo_owner": chunk.get("repo_owner", ""),
                    "repo_name": chunk.get("repo_name", ""),
                    "file_type": chunk.get("file_type", ""),
                    "language": chunk.get("language", "text"),
                    "source_type": chunk.get("source_type", "implementation"),
                    "chunk_position": chunk.get("chunk_position", ""),
                    "line_start": chunk.get("line_start", 0),
                    "line_end": chunk.get("line_end", 0),
                    "symbol": chunk.get("symbol", ""),
                    "symbols": chunk.get("symbols", []),
                    "symbol_kinds": chunk.get("symbol_kinds", []),
                    "content_sha256": chunk.get("content_sha256", ""),
                    "analysis_version": chunk.get("analysis_version", ""),
                    "was_read": True,
                },
            }
        )

    upserted_count = 0
    batch_size = 100
    
    try:
        timeout = httpx.Timeout(connect=5.0, read=25.0, write=25.0, pool=5.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            for i in range(0, len(vectors), batch_size):
                batch = vectors[i : i + batch_size]
                resp = await _post_with_retry(
                    client,
                    httpx,
                    url,
                    headers=headers,
                    json={"vectors": batch},
                )
                resp.raise_for_status()
                data = resp.json()
                upserted_count += data.get("upsertedCount", len(batch))
                
        logger.info("Upserted %d points into Pinecone", upserted_count)
        return upserted_count

    except Exception as exc:
        error_msg = str(exc)
        if hasattr(exc, "response") and exc.response is not None:
            try:
                error_msg += f" - Response: {exc.response.text}"
            except Exception:
                pass
        logger.warning("Pinecone upsert failed: %s", error_msg)
        return 0


async def delete_repo_chunks(repo_full_name: str) -> bool:
    """Delete the previous index snapshot for a repository before re-indexing."""
    api_key = _get_api_key()
    host = _get_pinecone_host()
    if not api_key or not host:
        logger.warning("Pinecone env vars missing. Cannot clear stale chunks.")
        return False

    try:
        import httpx
    except ImportError:
        logger.warning("httpx not available for Pinecone delete.")
        return False

    base_url = f"https://{host}" if not host.startswith("http") else host
    url = f"{base_url}/vectors/delete"
    headers = {
        "Api-Key": api_key,
        "Content-Type": "application/json",
        "X-Pinecone-Api-Version": "2024-07",
    }
    body = {
        "deleteAll": False,
        "filter": {"repo_full_name": {"$eq": repo_full_name}},
    }

    try:
        timeout = httpx.Timeout(connect=4.0, read=8.0, write=8.0, pool=4.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            await _post_with_retry(
                client,
                httpx,
                url,
                headers=headers,
                json=body,
            )
        logger.info("Cleared previous Pinecone chunks for '%s'", repo_full_name)
        return True
    except Exception as exc:
        logger.warning(
            "Pinecone delete failed for '%s'; re-indexing was stopped: %s",
            repo_full_name,
            exc,
        )
        return False


async def search_chunks(
    query_vector: list[float],
    repo_full_name: str,
    limit: int = 5,
    file_path: str | None = None,
    symbol: str | None = None,
) -> list[dict]:
    """Search for the most relevant chunks for a repo.

    Returns a list of payload dicts, each containing:
        text, repo_full_name, file_path, chunk_index, score
    Returns an empty list when the query succeeds with no matches.
    Raises RetrievalUnavailableError when the search could not run reliably.
    """
    api_key = _get_api_key()
    host = _get_pinecone_host()
    if not api_key or not host:
        raise RetrievalUnavailableError("Pinecone is not configured")

    try:
        import httpx
    except ImportError as exc:
        raise RetrievalUnavailableError("httpx is unavailable") from exc

    base_url = f"https://{host}" if not host.startswith("http") else host
    url = f"{base_url}/query"
    
    headers = {
        "Api-Key": api_key,
        "Content-Type": "application/json",
        "X-Pinecone-Api-Version": "2024-07",
    }

    filter_clauses: list[dict] = [
        {"repo_full_name": {"$eq": repo_full_name}}
    ]
    if file_path:
        filter_clauses.append({"file_path": {"$eq": file_path}})
    if symbol:
        filter_clauses.append({"symbols": {"$in": [symbol]}})
    metadata_filter = (
        filter_clauses[0]
        if len(filter_clauses) == 1
        else {"$and": filter_clauses}
    )

    body = {
        "vector": query_vector,
        "topK": limit,
        "includeMetadata": True,
        "filter": metadata_filter,
    }

    try:
        timeout = httpx.Timeout(connect=4.0, read=8.0, write=8.0, pool=4.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await _post_with_retry(
                client,
                httpx,
                url,
                headers=headers,
                json=body,
            )
        data = resp.json()
        results = []
        for hit in data.get("matches", []):
            metadata = hit.get("metadata", {})
            metadata["score"] = hit.get("score", 0.0)
            results.append(metadata)

        logger.info(
            "Pinecone search returned %d results for '%s'",
            len(results),
            repo_full_name,
        )
        return results

    except Exception as exc:
        error_msg = str(exc)
        if hasattr(exc, "response") and exc.response is not None:
            try:
                error_msg += f" - Response: {exc.response.text}"
            except Exception:
                pass
        logger.warning("Pinecone search failed: %s", error_msg)
        raise RetrievalUnavailableError("Pinecone search failed") from exc
