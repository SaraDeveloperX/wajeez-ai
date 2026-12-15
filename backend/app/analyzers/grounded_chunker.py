"""Bounded, metadata-rich chunking for repository retrieval."""

from __future__ import annotations

import os

from app.analyzers.evidence import (
    contains_private_key,
    content_sha256,
    extract_symbol_records,
    is_secret_path,
    normalize_repo_path,
    redact_secret_values,
    source_type,
)

CHUNK_SIZE = 1400
CHUNK_OVERLAP = 200
MAX_CHUNKS_PER_FILE = 12
MAX_TOTAL_CHUNKS = 240
ANALYSIS_INDEX_VERSION = "repository-evidence-v2"
PACKAGE_FILES = {
    "package.json", "pyproject.toml", "requirements.txt", "pom.xml",
    "build.gradle", "cargo.toml", "go.mod",
}
EXCLUDED_INDEX_PARTS = {
    ".cache", ".git", ".next", ".nuxt", "build", "coverage", "dist",
    "node_modules", "target", "vendor", "venv", ".venv", "__pycache__",
}
EXCLUDED_INDEX_NAMES = {
    "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "poetry.lock",
}


def _is_indexable_path(path: str) -> bool:
    parts = path.lower().split("/")
    basename = parts[-1]
    return not (
        any(part in EXCLUDED_INDEX_PARTS for part in parts)
        or basename in EXCLUDED_INDEX_NAMES
        or basename.endswith((".min.js", ".min.css", ".map"))
    )


def _line_number(text: str, offset: int) -> int:
    return text.count("\n", 0, max(0, offset)) + 1


def _chunk_windows(text: str, chunk_size: int, overlap: int) -> list[tuple[int, int, str]]:
    windows: list[tuple[int, int, str]] = []
    step = max(1, chunk_size - overlap)
    start = 0
    while start < len(text) and len(windows) < MAX_CHUNKS_PER_FILE:
        end = min(len(text), start + chunk_size)
        if end < len(text):
            newline = text.rfind("\n", start + max(1, chunk_size // 2), end)
            if newline > start:
                end = newline + 1
        value = text[start:end].strip()
        if value:
            windows.append((start, end, value))
        if end >= len(text):
            break
        start = max(start + 1, end - overlap)
        if start < len(text):
            next_newline = text.find("\n", start, min(len(text), start + 120))
            if next_newline >= 0:
                start = next_newline + 1
    return windows


def build_grounded_chunks(
    raw_contents: list[dict],
    repo_full_name: str,
    chunk_size: int = CHUNK_SIZE,
    overlap: int = CHUNK_OVERLAP,
) -> list[dict]:
    owner, _, repo_name = repo_full_name.partition("/")
    chunks: list[dict] = []
    seen_paths: set[str] = set()
    seen_hashes: set[tuple[str, str]] = set()

    for file_entry in raw_contents:
        path = normalize_repo_path(file_entry.get("path"))
        if not path or path in seen_paths or is_secret_path(path) or not _is_indexable_path(path):
            continue
        seen_paths.add(path)
        text = str(file_entry.get("content") or file_entry.get("content_preview") or "").strip()
        if not text or contains_private_key(text):
            continue
        text = redact_secret_values(text)

        file_name = os.path.basename(path)
        folder = os.path.dirname(path).replace("\\", "/")
        extension = os.path.splitext(file_name)[1].lower()
        lower_name = file_name.lower()
        kind = source_type(path)
        windows = _chunk_windows(text, chunk_size, overlap)
        for index, (start, end, chunk_text) in enumerate(windows):
            digest = content_sha256(chunk_text)
            dedupe_key = (path, digest)
            if dedupe_key in seen_hashes:
                continue
            seen_hashes.add(dedupe_key)
            symbol_records = extract_symbol_records(chunk_text, limit=12)
            symbols = [record["name"] for record in symbol_records]
            chunks.append(
                {
                    "text": chunk_text,
                    "repo_full_name": repo_full_name,
                    "repo_owner": owner,
                    "repo_name": repo_name,
                    "file_path": path,
                    "file_name": file_name,
                    "file_extension": extension,
                    "file_type": extension.lstrip(".") or "text",
                    "language": str(file_entry.get("language_hint") or "text"),
                    "folder": folder,
                    "source_type": kind,
                    "chunk_index": index,
                    "chunk_position": f"{index + 1}/{len(windows)}",
                    "line_start": _line_number(text, start),
                    "line_end": _line_number(text, end),
                    "symbol": symbols[0] if symbols else "",
                    "symbols": symbols,
                    "symbol_kinds": [record["kind"] for record in symbol_records],
                    "content_sha256": digest,
                    "analysis_version": ANALYSIS_INDEX_VERSION,
                    "is_readme": lower_name.startswith("readme"),
                    "is_config": kind == "configuration",
                    "is_package_file": lower_name in PACKAGE_FILES,
                }
            )
            if len(chunks) >= MAX_TOTAL_CHUNKS:
                return chunks
    return chunks
