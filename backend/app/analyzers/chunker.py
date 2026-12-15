"""Split file contents into overlapping text chunks for RAG indexing."""

from __future__ import annotations

import logging
from typing import TypedDict

logger = logging.getLogger(__name__)

CHUNK_SIZE = 1400
CHUNK_OVERLAP = 200


import os

class Chunk(TypedDict):
    text: str
    repo_full_name: str
    file_path: str
    chunk_index: int
    file_name: str
    file_extension: str
    folder: str
    is_readme: bool
    is_config: bool
    is_package_file: bool


def _legacy_build_chunks(
    raw_contents: list[dict],
    repo_full_name: str,
    chunk_size: int = CHUNK_SIZE,
    overlap: int = CHUNK_OVERLAP,
) -> list[Chunk]:
    """Build chunks from the raw file content dicts returned by the file reader.

    Each dict in *raw_contents* is expected to have at least:
        - ``path``  (str)
        - ``content_preview``  (str)
    """
    chunks: list[Chunk] = []

    for file_entry in raw_contents:
        text = (file_entry.get("content") or file_entry.get("content_preview") or "").strip()
        file_path = file_entry.get("path", "unknown")

        if not text:
            continue

        file_name = os.path.basename(file_path)
        folder = os.path.dirname(file_path)
        _, ext = os.path.splitext(file_name)
        file_extension = ext.lower()

        lower_name = file_name.lower()
        is_readme = lower_name.startswith("readme")
        
        package_files = {"package.json", "pyproject.toml", "requirements.txt", "pom.xml", "build.gradle", "cargo.toml", "go.mod"}
        is_package_file = lower_name in package_files
        
        is_config = ("config" in lower_name or "webpack" in lower_name or "vite" in lower_name or "eslint" in lower_name or lower_name.startswith(".env"))

        # If the text fits in a single chunk, no splitting needed
        if len(text) <= chunk_size:
            chunks.append(
                Chunk(
                    text=text,
                    repo_full_name=repo_full_name,
                    file_path=file_path,
                    chunk_index=0,
                    file_name=file_name,
                    file_extension=file_extension,
                    folder=folder,
                    is_readme=is_readme,
                    is_config=is_config,
                    is_package_file=is_package_file,
                )
            )
            continue

        # Sliding-window split
        start = 0
        idx = 0
        while start < len(text):
            end = start + chunk_size
            chunk_text = text[start:end].strip()
            if chunk_text:
                chunks.append(
                    Chunk(
                        text=chunk_text,
                        repo_full_name=repo_full_name,
                        file_path=file_path,
                        chunk_index=idx,
                        file_name=file_name,
                        file_extension=file_extension,
                        folder=folder,
                        is_readme=is_readme,
                        is_config=is_config,
                        is_package_file=is_package_file,
                    )
                )
                idx += 1
            start += chunk_size - overlap

    logger.info("Built %d chunks from %d files for %s", len(chunks), len(raw_contents), repo_full_name)
    return chunks

# Keep the public import stable while routing indexing through the bounded,
# metadata-rich implementation.
from app.analyzers.grounded_chunker import (  # noqa: E402
    CHUNK_OVERLAP as GROUNDED_CHUNK_OVERLAP,
    CHUNK_SIZE as GROUNDED_CHUNK_SIZE,
    build_grounded_chunks,
)


def build_chunks(
    raw_contents: list[dict],
    repo_full_name: str,
    chunk_size: int = GROUNDED_CHUNK_SIZE,
    overlap: int = GROUNDED_CHUNK_OVERLAP,
) -> list[dict]:
    return build_grounded_chunks(raw_contents, repo_full_name, chunk_size, overlap)
