"""Admin downloads, GitHub release metadata and read-only Git Smart HTTP."""
from __future__ import annotations

import json
import secrets
import time
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from typing import Annotated
from urllib.parse import quote, unquote

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select

from tts_erp_v2.accounts import sessions
from tts_erp_v2.accounts.models import UserSession
from tts_erp_v2.api.deps import SessionDep, require_cookie_csrf, require_role_at_least
from tts_erp_v2.proxy import token_service
from tts_erp_v2.proxy.errors import DecryptionError
from tts_erp_v2.proxy.github.transport import bounded, relay, round_trip, upstream
from tts_erp_v2.proxy.github.urls import Target, git_url, parse_target

Stack = Annotated[AsyncExitStack, Depends(upstream)]


def require_admin_session(request: Request, response: Response) -> None:
    require_role_at_least(request, "admin")
    grant = request.scope["access_grant"]
    if grant.auth_method != "cookie" or not grant.user or not grant.user.session_id:
        raise HTTPException(403, "请用管理员账号登录")
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "请从 ERP 页面访问")
    if request.method == "POST":
        require_cookie_csrf(request)
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(prefix="/v2/github-downloads", tags=["GitHub"],
                   dependencies=[Depends(require_admin_session)])
git_router = APIRouter(prefix="/v2/github-git", tags=["GitHub"])


class Resolve(BaseModel):
    source: str = Field(min_length=1, max_length=2048)


class File(BaseModel):
    name: str
    size: int | None = None
    ticket: str


class Result(BaseModel):
    repository: str
    tag: str | None
    files: list[File]


class Asset(BaseModel):
    browser_download_url: str
    size: int = Field(ge=0)


class Release(BaseModel):
    tag_name: str = Field(min_length=1)
    assets: list[Asset]


async def _metadata(stack: AsyncExitStack, path: str) -> dict:
    response = await round_trip(stack, "https://api.github.com/repos/" + path)
    if response.status_code == 404:
        raise HTTPException(404, "找不到公开仓库或版本")
    if response.status_code in {403, 429}:
        raise HTTPException(429, "GitHub 查询受限，请稍后重试或使用文件直链")
    if response.status_code != 200:
        raise HTTPException(502, "无法查询 GitHub")
    try:
        data = json.loads(b"".join([part async for part in bounded(response.aiter_raw(), 2**21)]))
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise HTTPException(502, "GitHub 响应格式错误")
    return data


async def _files(stack: AsyncExitStack, target: Target) -> tuple[str | None, list[tuple[str, int | None]]]:
    if target.url:
        return None, [(target.url, None)]
    repo = target.repo
    version = f"tags/{target.tag}" if target.tag else "latest"
    files: list[tuple[str, int | None]] = []
    try:
        release = Release.model_validate(await _metadata(stack, f"{repo}/releases/{version}"))
        tag = release.tag_name
        ref = "tags/" + quote(tag)
        files.extend((item.browser_download_url, item.size) for item in release.assets)
    except HTTPException as exc:
        if exc.status_code != 404 or target.tag:
            raise
        branch = (await _metadata(stack, repo)).get("default_branch")
        if not isinstance(branch, str) or not branch:
            raise HTTPException(502, "GitHub 未返回默认分支") from None
        tag, ref = None, "heads/" + quote(branch)
    except ValidationError:
        raise HTTPException(502, "GitHub 版本格式错误") from None
    files.extend((f"https://github.com/{repo}/archive/refs/{ref}.{ext}", None)
                 for ext in ("zip", "tar.gz"))
    return tag, files


@router.post("/resolve")
async def resolve(request: Request, data: Resolve, stack: Stack) -> Result:
    try:
        target = parse_target(data.source)
    except ValueError:
        raise HTTPException(422, "请输入公开仓库名或 GitHub 文件链接") from None
    tag, entries = await _files(stack, target)
    sid = request.scope["access_grant"].user.session_id
    expires = int(time.time()) + 3600
    files = []
    for url, size in entries:
        try:
            if not parse_target(url).url:
                raise ValueError
        except ValueError:
            raise HTTPException(502, "GitHub 返回了无效文件地址") from None
        ticket = token_service.encrypt(json.dumps(["github", sid, expires, url])).decode()
        files.append(File(name=unquote(url.rsplit("/", 1)[-1]), size=size, ticket=ticket))
    return Result(repository=target.repo, tag=tag, files=files)


@router.head("/files/{ticket}")
@router.get("/files/{ticket}")
async def download(request: Request, ticket: str, stack: Stack) -> StreamingResponse:
    try:
        kind, sid, expires, url = json.loads(token_service.decrypt(ticket.encode()))
        if (kind != "github" or sid != request.scope["access_grant"].user.session_id
                or expires <= time.time() or not parse_target(url).url):
            raise ValueError
    except (DecryptionError, ValueError, TypeError):
        raise HTTPException(403, "链接无效或已过期，请重新解析") from None
    return await relay(stack, request, url)


@router.get("/tokens")
def tokens(request: Request, db: SessionDep) -> list[dict]:
    rows = db.scalars(select(UserSession).where(
        UserSession.is_git, UserSession.user_id == request.scope["user_id"],
        UserSession.revoked_at.is_(None), UserSession.expires_at > datetime.now(UTC),
    ).order_by(UserSession.id.desc()))
    return [{"id": row.id, "expiresAt": row.expires_at} for row in rows]


@router.post("/tokens")
def issue(request: Request, db: SessionDep) -> dict:
    token = "git." + secrets.token_urlsafe(32)
    row = UserSession(user_id=request.scope["user_id"], token_hash=sessions.token_hash(token),
                      user_agent="ERP Git", is_git=True, expires_at=datetime.now(UTC) + timedelta(days=90))
    db.add(row)
    db.flush()
    result = {"id": row.id, "token": token, "expiresAt": row.expires_at}
    db.commit()
    return result


@router.post("/tokens/{token_id}/revoke", status_code=204)
def revoke(request: Request, token_id: int, db: SessionDep) -> None:
    row = db.get(UserSession, token_id)
    if not row or not row.is_git or row.user_id != request.scope["user_id"]:
        raise HTTPException(404, "令牌不存在")
    sessions.revoke_session_by_id(db, user_id=row.user_id, session_id=token_id)


@git_router.get("/{owner}/{repo}.git/info/refs")
@git_router.post("/{owner}/{repo}.git/git-upload-pack")
async def git_fetch(owner: str, repo: str, request: Request, stack: Stack) -> StreamingResponse:
    if request.scope.get("auth_method") != "git":
        raise HTTPException(403, "Git token required")
    try:
        url = git_url(owner, repo, request.method, request.scope["query_string"])
    except ValueError:
        raise HTTPException(403, "Only git-upload-pack is supported") from None
    return await relay(stack, request, url, git=True)
