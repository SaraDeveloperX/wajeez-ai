import re
from urllib.parse import urlsplit


INVALID_GITHUB_URL_MESSAGE = "Invalid GitHub URL. Expected format: https://github.com/owner/repo"
OWNER_PATTERN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
REPO_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
SCHEME_PATTERN = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")


def _invalid_github_url() -> ValueError:
    return ValueError(INVALID_GITHUB_URL_MESSAGE)


def parse_github_url(url: str) -> tuple[str, str]:
    """Extract (owner, repo) from a GitHub URL.

    Supported formats:
        https://github.com/owner/repo
        https://github.com/owner/repo/
        http://github.com/owner/repo
        github.com/owner/repo

    Raises:
        ValueError: If the URL is not a valid GitHub repository URL.
    """
    value = url.strip()
    if not value:
        raise _invalid_github_url()

    if not SCHEME_PATTERN.match(value):
        value = f"https://{value}"

    try:
        parsed = urlsplit(value)
    except ValueError as exc:
        raise _invalid_github_url() from exc

    if (
        parsed.scheme not in {"http", "https"}
        or parsed.hostname != "github.com"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port is not None
    ):
        raise _invalid_github_url()

    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 2:
        raise _invalid_github_url()

    owner, repo = parts[0], parts[1]
    if repo.endswith(".git"):
        repo = repo[:-4]

    if (
        not OWNER_PATTERN.fullmatch(owner)
        or not REPO_PATTERN.fullmatch(repo)
        or repo in {".", ".."}
    ):
        raise _invalid_github_url()

    return owner, repo
