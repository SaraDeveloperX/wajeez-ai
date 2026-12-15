import json
import logging
import os
import re
import sys
import httpx
from contextlib import asynccontextmanager
from contextvars import ContextVar
from fastapi import HTTPException
from urllib.parse import quote, urljoin, urlsplit, urlunsplit
from app.services.analysis_cache import cached_source, immutable_ref
from app.analyzers.url_parser import OWNER_PATTERN, REPO_PATTERN

MAX_FILE_SIZE_BYTES = 100_000
MAX_QUERY_SOURCE_SIZE_BYTES = 16 * 1024 * 1024
MAX_CODE_INDEX_SOURCE_SIZE_BYTES = 16 * 1024 * 1024
MAX_METADATA_REDIRECTS = 3
GITHUB_API_HOST = "api.github.com"
GITHUB_REDIRECT_STATUSES = {301, 302, 307, 308}
GITHUB_REPOSITORY_IDENTITY = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?/"
    r"[A-Za-z0-9_.-]+$"
)

logger = logging.getLogger(__name__)
_RAW_FILE_CLIENT: ContextVar[httpx.AsyncClient | None] = ContextVar(
    "github_raw_file_client", default=None
)


@asynccontextmanager
async def shared_file_content_client():
    """Reuse one request-local connection pool for bounded raw file reads."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        token = _RAW_FILE_CLIENT.set(client)
        try:
            yield
        finally:
            _RAW_FILE_CLIENT.reset(token)


@asynccontextmanager
async def _file_content_client():
    shared = _RAW_FILE_CLIENT.get()
    if shared is not None:
        yield shared
        return
    async with httpx.AsyncClient(timeout=10.0) as client:
        yield client


def _configure_github_logger() -> None:
    logger.setLevel(logging.INFO)
    logger.disabled = False
    if not any(
        getattr(handler, "_wajeez_github_handler", False)
        for handler in logger.handlers
    ):
        handler = logging.StreamHandler(sys.stdout)
        handler.setLevel(logging.INFO)
        handler.setFormatter(logging.Formatter("%(message)s"))
        handler._wajeez_github_handler = True  # type: ignore[attr-defined]
        logger.addHandler(handler)
    logger.propagate = False


_configure_github_logger()


class GitHubAPIError(HTTPException):
    def __init__(
        self,
        *,
        status_code: int,
        detail: str,
        error_type: str,
        safe_log_fields: dict[str, object],
    ) -> None:
        super().__init__(status_code=status_code, detail=detail)
        self.safe_error_type = error_type
        self.safe_log_fields = safe_log_fields


def _safe_header_value(headers: object, name: str) -> str | None:
    if not hasattr(headers, "get"):
        return None
    value = headers.get(name)  # type: ignore[attr-defined]
    if value is None:
        return None
    return str(value).replace("\\r", "").replace("\\n", "")[:128]


def _failure_fields(
    *,
    endpoint_type: str,
    authenticated: bool,
    upstream_status_code: int | None = None,
    headers: object | None = None,
    safe_context: dict[str, object] | None = None,
) -> dict[str, object]:
    fields: dict[str, object] = {
        "endpoint_type": endpoint_type,
        "authenticated": authenticated,
    }
    if upstream_status_code is not None:
        fields["upstream_status_code"] = upstream_status_code
    if safe_context:
        fields.update(safe_context)

    for header_name, field_name in (
        ("x-ratelimit-remaining", "rate_limit_remaining"),
        ("x-ratelimit-reset", "rate_limit_reset"),
        ("retry-after", "retry_after"),
    ):
        value = _safe_header_value(headers, header_name)
        if value is not None:
            fields[field_name] = value
    return fields


def _raise_github_error(
    *,
    endpoint_type: str,
    authenticated: bool,
    internal_status_code: int,
    detail: str,
    error_type: str,
    upstream_status_code: int | None = None,
    headers: object | None = None,
    safe_context: dict[str, object] | None = None,
) -> None:
    fields = _failure_fields(
        endpoint_type=endpoint_type,
        authenticated=authenticated,
        upstream_status_code=upstream_status_code,
        headers=headers,
        safe_context=safe_context,
    )
    logger.warning(
        "github_api_event %s",
        json.dumps(
            {**fields, "error_type": error_type},
            sort_keys=True,
            separators=(",", ":"),
        ),
    )
    raise GitHubAPIError(
        status_code=internal_status_code,
        detail=detail,
        error_type=error_type,
        safe_log_fields=fields,
    )


def _has_rate_limit_evidence(status_code: int, headers: object) -> bool:
    return (
        status_code == 429
        or _safe_header_value(headers, "x-ratelimit-remaining") == "0"
        or _safe_header_value(headers, "retry-after") is not None
    )


def _raise_for_github_status(
    *,
    endpoint_type: str,
    authenticated: bool,
    response: httpx.Response,
    safe_context: dict[str, object] | None = None,
) -> None:
    status_code = response.status_code
    headers = response.headers

    if status_code == 401:
        _raise_github_error(
            endpoint_type=endpoint_type,
            authenticated=authenticated,
            internal_status_code=502,
            detail=(
                "GitHub authentication failed. Please verify the configured "
                "GitHub credentials."
            ),
            error_type="GitHubAuthenticationError",
            upstream_status_code=status_code,
            headers=headers,
            safe_context=safe_context,
        )
    if status_code == 404:
        detail = (
            "Repository tree not found on GitHub."
            if endpoint_type == "repository_tree"
            else (
                "Repository not found or it is private. "
                "Wajeez supports public GitHub repositories only."
            )
        )
        _raise_github_error(
            endpoint_type=endpoint_type,
            authenticated=authenticated,
            internal_status_code=404,
            detail=detail,
            error_type="GitHubRepositoryNotFound",
            upstream_status_code=status_code,
            headers=headers,
            safe_context=safe_context,
        )
    if status_code in {403, 429} and _has_rate_limit_evidence(
        status_code,
        headers,
    ):
        _raise_github_error(
            endpoint_type=endpoint_type,
            authenticated=authenticated,
            internal_status_code=503,
            detail="GitHub API rate limit reached. Please try again later.",
            error_type="GitHubRateLimitError",
            upstream_status_code=status_code,
            headers=headers,
            safe_context=safe_context,
        )
    if status_code == 403:
        _raise_github_error(
            endpoint_type=endpoint_type,
            authenticated=authenticated,
            internal_status_code=502,
            detail=(
                "GitHub denied access to this repository. Please verify "
                "GitHub access permissions."
            ),
            error_type="GitHubPermissionError",
            upstream_status_code=status_code,
            headers=headers,
            safe_context=safe_context,
        )
    if 500 <= status_code <= 599:
        _raise_github_error(
            endpoint_type=endpoint_type,
            authenticated=authenticated,
            internal_status_code=503,
            detail="GitHub is temporarily unavailable. Please try again later.",
            error_type="GitHubUpstreamError",
            upstream_status_code=status_code,
            headers=headers,
            safe_context=safe_context,
        )

    _raise_github_error(
        endpoint_type=endpoint_type,
        authenticated=authenticated,
        internal_status_code=502,
        detail="GitHub returned an unexpected response. Please try again later.",
        error_type="GitHubUnexpectedStatusError",
        upstream_status_code=status_code,
        headers=headers,
        safe_context=safe_context,
    )


def _safe_metadata_context(
    *,
    original_owner: str,
    original_repo: str,
    redirect_count: int,
    canonical_owner: str | None = None,
    canonical_repo: str | None = None,
) -> dict[str, object]:
    context: dict[str, object] = {
        "original_owner": original_owner,
        "original_repo": original_repo,
        "redirect_count": redirect_count,
    }
    if canonical_owner and canonical_repo:
        context["canonical_owner"] = canonical_owner
        context["canonical_repo"] = canonical_repo
    return context


def _approved_redirect_target(current_url: str, location: str | None) -> str | None:
    if not location or not location.strip():
        return None
    try:
        target = urlsplit(urljoin(current_url, location.strip()))
        port = target.port
    except ValueError:
        return None

    if (
        target.scheme.lower() != "https"
        or (target.hostname or "").lower() != GITHUB_API_HOST
        or target.username is not None
        or target.password is not None
        or port not in {None, 443}
    ):
        return None

    return urlunsplit(
        (
            "https",
            GITHUB_API_HOST,
            target.path or "/",
            target.query,
            "",
        )
    )


def _canonical_repository_identity(data: dict) -> tuple[str, str] | None:
    full_name = data.get("full_name")
    if not isinstance(full_name, str) or not GITHUB_REPOSITORY_IDENTITY.fullmatch(
        full_name
    ):
        return None
    owner, repo = full_name.split("/", 1)
    return owner, repo

def _validate_repository_parts(owner: str, repo: str) -> None:
    if (not OWNER_PATTERN.fullmatch(owner) or not REPO_PATTERN.fullmatch(repo)
            or repo in {".", ".."}):
        raise HTTPException(status_code=400, detail="Invalid GitHub repository identity.")


def _get_github_headers() -> dict:
    headers = {"Accept": "application/vnd.github.v3+json"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


async def fetch_github_metadata(owner: str, repo: str) -> dict:
    """Fetch repository metadata from the GitHub REST API."""
    _validate_repository_parts(owner, repo)
    endpoint_type = "repository_metadata"
    current_url = f"https://api.github.com/repos/{owner}/{repo}"
    request_headers = _get_github_headers()
    authenticated = "Authorization" in request_headers
    redirect_count = 0
    visited_urls = {current_url}

    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            while True:
                response = await client.get(
                    current_url,
                    headers=request_headers,
                )
                if response.status_code not in GITHUB_REDIRECT_STATUSES:
                    response.raise_for_status()
                    break

                safe_context = _safe_metadata_context(
                    original_owner=owner,
                    original_repo=repo,
                    redirect_count=redirect_count,
                )
                if redirect_count >= MAX_METADATA_REDIRECTS:
                    _raise_github_error(
                        endpoint_type=endpoint_type,
                        authenticated=authenticated,
                        internal_status_code=502,
                        detail=(
                            "GitHub returned too many repository redirects. "
                            "Please try again later."
                        ),
                        error_type="GitHubRedirectLimitError",
                        upstream_status_code=response.status_code,
                        headers=response.headers,
                        safe_context=safe_context,
                    )

                location = response.headers.get("location")
                redirect_target = _approved_redirect_target(
                    current_url,
                    location,
                )
                if redirect_target is None:
                    _raise_github_error(
                        endpoint_type=endpoint_type,
                        authenticated=authenticated,
                        internal_status_code=502,
                        detail=(
                            "GitHub returned an invalid repository redirect. "
                            "Please try again later."
                        ),
                        error_type="GitHubInvalidRedirectError",
                        upstream_status_code=response.status_code,
                        headers=response.headers,
                        safe_context=safe_context,
                    )
                if redirect_target in visited_urls:
                    _raise_github_error(
                        endpoint_type=endpoint_type,
                        authenticated=authenticated,
                        internal_status_code=502,
                        detail=(
                            "GitHub returned a repository redirect loop. "
                            "Please try again later."
                        ),
                        error_type="GitHubRedirectLoopError",
                        upstream_status_code=response.status_code,
                        headers=response.headers,
                        safe_context=safe_context,
                    )

                redirect_count += 1
                visited_urls.add(redirect_target)
                logger.info(
                    "github_api_event %s",
                    json.dumps(
                        {
                            "authenticated": authenticated,
                            "endpoint_type": endpoint_type,
                            "error_type": "GitHubRepositoryRedirect",
                            "original_owner": owner,
                            "original_repo": repo,
                            "redirect_count": redirect_count,
                            "upstream_status_code": response.status_code,
                        },
                        sort_keys=True,
                        separators=(",", ":"),
                    ),
                )
                current_url = redirect_target
        except httpx.HTTPStatusError as e:
            _raise_for_github_status(
                endpoint_type=endpoint_type,
                authenticated=authenticated,
                response=e.response,
                safe_context=_safe_metadata_context(
                    original_owner=owner,
                    original_repo=repo,
                    redirect_count=redirect_count,
                ),
            )
        except httpx.TimeoutException:
            _raise_github_error(
                endpoint_type=endpoint_type,
                authenticated=authenticated,
                internal_status_code=503,
                detail="The GitHub request timed out. Please try again later.",
                error_type="GitHubTimeoutError",
                safe_context=_safe_metadata_context(
                    original_owner=owner,
                    original_repo=repo,
                    redirect_count=redirect_count,
                ),
            )
        except httpx.RequestError:
            _raise_github_error(
                endpoint_type=endpoint_type,
                authenticated=authenticated,
                internal_status_code=503,
                detail="Wajeez could not connect to GitHub. Please try again later.",
                error_type="GitHubConnectionError",
                safe_context=_safe_metadata_context(
                    original_owner=owner,
                    original_repo=repo,
                    redirect_count=redirect_count,
                ),
            )

    try:
        data = response.json()
    except ValueError:
        _raise_github_error(
            endpoint_type=endpoint_type,
            authenticated=authenticated,
            internal_status_code=502,
            detail="GitHub returned an invalid response. Please try again later.",
            error_type="GitHubInvalidResponseError",
            upstream_status_code=response.status_code,
            headers=response.headers,
            safe_context=_safe_metadata_context(
                original_owner=owner,
                original_repo=repo,
                redirect_count=redirect_count,
            ),
        )

    canonical_identity = _canonical_repository_identity(data)
    if canonical_identity is None:
        _raise_github_error(
            endpoint_type=endpoint_type,
            authenticated=authenticated,
            internal_status_code=502,
            detail="GitHub returned an invalid repository identity.",
            error_type="GitHubInvalidRepositoryIdentityError",
            upstream_status_code=response.status_code,
            headers=response.headers,
            safe_context=_safe_metadata_context(
                original_owner=owner,
                original_repo=repo,
                redirect_count=redirect_count,
            ),
        )
    canonical_owner, canonical_repo = canonical_identity
    success_fields = _failure_fields(
        endpoint_type=endpoint_type,
        authenticated=authenticated,
        upstream_status_code=response.status_code,
        headers=response.headers,
        safe_context=_safe_metadata_context(
            original_owner=owner,
            original_repo=repo,
            redirect_count=redirect_count,
            canonical_owner=canonical_owner,
            canonical_repo=canonical_repo,
        ),
    )
    logger.info(
        "github_api_event %s",
        json.dumps(
            {**success_fields, "event": "completed"},
            sort_keys=True,
            separators=(",", ":"),
        ),
    )

    return {
        "name": data.get("name"),
        "full_name": data.get("full_name"),
        "description": data.get("description"),
        "language": data.get("language"),
        "private": (data.get("private") is not False
                    or data.get("visibility", "public") != "public"),
        "stars": data.get("stargazers_count", 0),
        "forks": data.get("forks_count", 0),
        "open_issues_count": data.get("open_issues_count", 0),
        "default_branch": data.get("default_branch"),
        "html_url": data.get("html_url"),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
        "canonical_owner": canonical_owner,
        "canonical_repo": canonical_repo,
        "redirect_count": redirect_count,
    }


async def fetch_file_tree(owner: str, repo: str, branch: str) -> dict:
    """Resolve the commit once, then acquire its immutable recursive tree."""
    _validate_repository_parts(owner, repo)
    # A server token may see private repositories. Never let a caller-supplied
    # repository identity turn that privilege into a tree-reading capability.
    if os.environ.get("GITHUB_TOKEN"):
        metadata = await fetch_github_metadata(owner, repo)
        if (metadata.get("private") is not False
                or str(metadata.get("canonical_owner") or "").casefold() != owner.casefold()
                or str(metadata.get("canonical_repo") or "").casefold() != repo.casefold()):
            raise HTTPException(status_code=404, detail="Public GitHub repository not found.")
    endpoint_type = "repository_tree"
    url = (
        f"https://api.github.com/repos/{owner}/{repo}"
        f"/git/trees/{branch}?recursive=1"
    )
    request_headers = _get_github_headers()
    authenticated = "Authorization" in request_headers

    async with httpx.AsyncClient(timeout=15.0) as client:
        try:
            if not immutable_ref(branch):
                commit_response = await client.get(
                    f"https://api.github.com/repos/{owner}/{repo}/commits/{quote(branch, safe='')}",
                    headers=request_headers,
                )
                commit_response.raise_for_status()
                try:
                    resolved_commit = commit_response.json().get("sha", "")
                except (ValueError, AttributeError):
                    resolved_commit = ""
                if not isinstance(resolved_commit, str) or not immutable_ref(resolved_commit):
                    _raise_github_error(
                        endpoint_type=endpoint_type, authenticated=authenticated,
                        internal_status_code=502, detail="GitHub returned an invalid commit response.",
                        error_type="GitHubInvalidResponseError",
                    )
                branch = resolved_commit
                url = f"https://api.github.com/repos/{owner}/{repo}/git/trees/{branch}?recursive=1"
            response = await client.get(
                url,
                headers=request_headers,
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            _raise_for_github_status(
                endpoint_type=endpoint_type,
                authenticated=authenticated,
                response=e.response,
            )
        except httpx.TimeoutException:
            _raise_github_error(
                endpoint_type=endpoint_type,
                authenticated=authenticated,
                internal_status_code=503,
                detail="The GitHub request timed out. Please try again later.",
                error_type="GitHubTimeoutError",
            )
        except httpx.RequestError:
            _raise_github_error(
                endpoint_type=endpoint_type,
                authenticated=authenticated,
                internal_status_code=503,
                detail="Wajeez could not connect to GitHub. Please try again later.",
                error_type="GitHubConnectionError",
            )

    try:
        data = response.json()
    except ValueError:
        _raise_github_error(
            endpoint_type=endpoint_type,
            authenticated=authenticated,
            internal_status_code=502,
            detail="GitHub returned an invalid response. Please try again later.",
            error_type="GitHubInvalidResponseError",
            upstream_status_code=response.status_code,
            headers=response.headers,
        )
    return {
        "tree": data.get("tree", []),
        "truncated": bool(data.get("truncated", False)),
        "commit_sha": branch,
    }


async def fetch_file_content(
    owner: str,
    repo: str,
    branch: str,
    path: str,
    max_size: int = MAX_FILE_SIZE_BYTES,
) -> dict | None:
    """Fetch a single file from GitHub without buffering oversized responses."""
    return await _fetch_file_content_with_limit(
        owner,
        repo,
        branch,
        path,
        requested_max_size=max_size,
        hard_max_size=MAX_FILE_SIZE_BYTES,
    )


async def fetch_query_source_content(
    owner: str,
    repo: str,
    branch: str,
    path: str,
    max_size: int = MAX_QUERY_SOURCE_SIZE_BYTES,
) -> dict | None:
    """Fetch source solely for bounded, question-time symbol slicing.

    The repository-analysis reader keeps its historical 100 KB ceiling.
    Query-time retrieval may inspect one larger source file, but only the exact
    bounded symbol slice is placed in a prompt.
    """
    return await _fetch_file_content_with_limit(
        owner,
        repo,
        branch,
        path,
        requested_max_size=max_size,
        hard_max_size=MAX_QUERY_SOURCE_SIZE_BYTES,
    )


async def fetch_code_index_source_content(
    owner: str,
    repo: str,
    branch: str,
    path: str,
    max_size: int = MAX_CODE_INDEX_SOURCE_SIZE_BYTES,
) -> dict | None:
    """Fetch one complete source file for deterministic structural indexing.

    The larger ceiling is independent of question-time acquisition. Files are
    rejected whole when oversized; content is never first-N-byte truncated.
    """
    return await _fetch_file_content_with_limit(
        owner,
        repo,
        branch,
        path,
        requested_max_size=max_size,
        hard_max_size=MAX_CODE_INDEX_SOURCE_SIZE_BYTES,
    )


async def _fetch_file_content_with_limit(
    owner: str,
    repo: str,
    branch: str,
    path: str,
    *,
    requested_max_size: int,
    hard_max_size: int,
) -> dict | None:
    _validate_repository_parts(owner, repo)
    if not path or any(part in {"", ".", ".."} for part in path.split("/")):
        raise HTTPException(status_code=400, detail="Invalid GitHub file path.")

    async def fetch():
        return await _fetch_file_content_uncached(
            owner, repo, branch, path,
            requested_max_size=requested_max_size, hard_max_size=hard_max_size,
        )
    # Whole-index acquisition is cached as one compact verified catalog. Do
    # not also retain every source body; that duplicates storage and cold work.
    if not immutable_ref(branch) or hard_max_size != MAX_FILE_SIZE_BYTES:
        return await fetch()
    return await cached_source(
        (owner.casefold(), repo.casefold(), branch, path),
        min(max(requested_max_size, 0), hard_max_size), fetch,
    )


async def _fetch_file_content_uncached(
    owner: str,
    repo: str,
    branch: str,
    path: str,
    *,
    requested_max_size: int,
    hard_max_size: int,
) -> dict | None:
    encoded_branch = quote(branch, safe="")
    encoded_path = quote(path, safe="/")
    url = (
        f"https://raw.githubusercontent.com/{owner}/{repo}/"
        f"{encoded_branch}/{encoded_path}"
    )
    effective_max_size = min(max(requested_max_size, 0), hard_max_size)

    try:
        async with _file_content_client() as client:
            async with client.stream(
                # Public raw content needs no server credential. Keep the API
                # token out of this independent, caller-influenced read path.
                "GET", url, headers={"Accept": "application/vnd.github.v3+json"}
            ) as response:
                if response.status_code != 200:
                    return {
                        "content": "",
                        "size": 0,
                        "ok": False,
                        "skip_reason": "non_200",
                        "status_code": response.status_code,
                    }

                declared_size = None
                content_length = response.headers.get("content-length")
                if content_length:
                    try:
                        declared_size = int(content_length)
                    except (TypeError, ValueError):
                        declared_size = None

                if (
                    declared_size is not None
                    and declared_size > effective_max_size
                ):
                    return {
                        "content": "",
                        "size": declared_size,
                        "ok": False,
                        "skip_reason": "oversized",
                    }

                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > effective_max_size:
                        return {
                            "content": "",
                            "size": total,
                            "ok": False,
                            "skip_reason": "oversized",
                        }
                    chunks.append(chunk)

                raw = b"".join(chunks)
    except httpx.TimeoutException:
        return {
            "content": "",
            "size": 0,
            "ok": False,
            "skip_reason": "timeout",
        }
    except httpx.RequestError:
        return {
            "content": "",
            "size": 0,
            "ok": False,
            "skip_reason": "non_200",
        }

    if b"\x00" in raw[:8192]:
        return {
            "content": "",
            "size": len(raw),
            "ok": False,
            "skip_reason": "binary_or_unsupported",
        }

    try:
        content = raw.decode("utf-8")
    except UnicodeDecodeError:
        return {
            "content": "",
            "size": len(raw),
            "ok": False,
            "skip_reason": "binary_or_unsupported",
        }

    return {
        "content": content,
        "size": len(raw),
        "ok": True,
        "skip_reason": None,
    }
