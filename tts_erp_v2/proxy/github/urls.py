"""Port of internal/ghurl/ghurl.go: hostCandidates, ownerRepo and match*.

ERP narrows the accepted release paths and splits off Git discovery/RPC so
a browser download cannot dispatch Git operations. See adjacent MIT LICENSE.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

GITHUB = "github.com"
RAW = "raw.githubusercontent.com"
REPO = re.compile(r"[a-zA-Z0-9-]+/[a-zA-Z0-9_.-]+")
REFS = "info/refs?service=git-upload-pack"
RPC = "git-upload-pack"


@dataclass(frozen=True)
class Target:
    repo: str
    url: str | None = None
    tag: str | None = None


def parse_target(value: str) -> Target:
    """Accept owner/repo, a release listing or an HTTPS public file URL."""
    value = value.strip()
    if REPO.fullmatch(value):
        value = "https://github.com/" + value
    if any(ord(c) < 32 or c == "\\" for c in value):
        raise ValueError
    url = urlsplit(value)
    host = url.netloc.lower()
    if url.scheme != "https" or host not in {GITHUB, RAW} or url.query or url.fragment:
        raise ValueError
    parts = url.path.removeprefix("/").split("/")
    if len(parts) == 3 and not parts[-1]:
        parts.pop()
    for part in parts:
        decoded = unquote(part, errors="strict")
        if decoded in {"", ".", ".."} or any(c in "/\\" or ord(c) < 32 for c in decoded):
            raise ValueError
    repo = "/".join(parts[:2])
    if not REPO.fullmatch(repo) or parts[1] in (".", ".."):
        raise ValueError
    rest = parts[2:]
    if host == RAW:
        if len(rest) < 2:
            raise ValueError
    elif rest in ([], ["releases"], ["releases", "latest"]):
        repo = repo.removesuffix(".git")
        if repo.split("/")[1] in {"", ".", ".."}:
            raise ValueError
        return Target(repo)
    elif rest[:2] == ["releases", "tag"] and len(rest) >= 3:
        return Target(repo, tag="/".join(rest[2:]))
    elif rest[0] in {"blob", "raw"} and len(rest) >= 3:
        parts[2] = "raw"  # rewriteBlobToRaw, preserving escaped filenames
    elif not (
        (rest[0] == "archive" and len(rest) >= 2 and rest[-1].endswith((".zip", ".tar.gz")))
        or (rest[:2] == ["releases", "download"] and len(rest) >= 4)
        or (rest[:3] == ["releases", "latest", "download"] and len(rest) == 4)
    ):
        raise ValueError
    return Target(repo, f"https://{host}/{'/'.join(parts)}")


def git_url(owner: str, repo: str, method: str, query: bytes) -> str:
    """matchGit: strictly read-only, including service discovery."""
    if not REPO.fullmatch(f"{owner}/{repo}") or repo in {".", ".."}:
        raise ValueError
    if method == "GET" and query == b"service=git-upload-pack":
        suffix = REFS
    elif method == "POST" and not query:
        suffix = RPC
    else:
        raise ValueError
    return f"https://github.com/{owner}/{repo}.git/{suffix}"
