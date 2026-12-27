"""Port of gh-proxy internal/proxy/{redirect,proxy}.go (see MIT LICENSE).

HTTPX's transport gives us raw streaming without a cookie jar, automatic
redirects or client-level logging of signed GitHub Location URLs.
"""
from __future__ import annotations

import ipaddress
import re
import socket
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from urllib.parse import quote, unquote

import anyio
import httpx
from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse

from .urls import GITHUB, RAW

CDN = {GITHUB, RAW, "codeload.github.com", "release-assets.githubusercontent.com",
       "objects.githubusercontent.com"}
FILE_LIMIT = 512 * 1024**2
GIT_LIMIT = 2 * 1024**3
TIMEOUT = httpx.Timeout(90, connect=10).as_dict()
_downloads = anyio.Semaphore(1)
_git = anyio.Semaphore(2)


async def _public_ip(host: str) -> str:
    with anyio.fail_after(10):
        records = await anyio.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    ips = [ipaddress.ip_address(row[4][0]) for row in records]
    if not ips or any(not ip.is_global or ip.is_multicast for ip in ips):
        raise HTTPException(502, "GitHub 地址不可用")
    return str(min(ips, key=lambda ip: ip.version))


async def upstream() -> AsyncIterator[AsyncExitStack]:
    """FastAPI request-scoped dependency closes on EOF, error and disconnect."""
    async with AsyncExitStack() as stack:
        yield stack


async def round_trip(
    stack: AsyncExitStack, url: str, *, method: str = "GET",
    headers: dict[str, str] | None = None, body: AsyncIterator[bytes] | None = None,
    follow: bool = False,
) -> httpx.Response:
    """followingTransport.RoundTrip + nextRequest: only replay file GET/HEAD."""
    try:
        target = httpx.URL(url)
        for hop in range(6):
            host = target.host
            if (target.scheme != "https" or target.port is not None or target.userinfo
                    or host not in (CDN if follow else {GITHUB, "api.github.com"})):
                break
            # Pin the validated address while keeping Host, SNI and certificate
            # validation on the original name. Never reuse TLS across hosts.
            ip = await _public_ip(host)
            transport = await stack.enter_async_context(httpx.AsyncHTTPTransport(trust_env=False))
            outgoing = httpx.Request(
                method, target.copy_with(host=ip), content=body,
                headers={"Host": host, "User-Agent": "tts-erp-github/1.0",
                         "Accept-Encoding": "identity", **(headers or {})},
                extensions={"sni_hostname": host, "timeout": TIMEOUT},
            )
            response = await transport.handle_async_request(outgoing)
            stack.push_async_callback(response.aclose)
            if not response.is_redirect:
                return response
            location = response.headers.get("location")
            if not follow or method not in {"GET", "HEAD"} or not location or hop == 5:
                break
            await response.aclose()
            target = target.join(location)
    except (httpx.HTTPError, httpx.InvalidURL, OSError, TimeoutError, ValueError):
        raise HTTPException(502, "GitHub 连接失败") from None
    raise HTTPException(502, "GitHub 跳转地址不可用")


async def bounded(chunks: AsyncIterator[bytes], limit: int, *, started: bool = False) -> AsyncIterator[bytes]:
    async for chunk in chunks:
        limit -= len(chunk)
        if limit < 0:
            if started:
                raise RuntimeError("GitHub stream exceeded its size limit")
            raise HTTPException(413, "超过传输上限")
        yield chunk


def _filename(name: str) -> str:
    safe = re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|]', "_", unquote(name)).strip(" .")
    return "attachment; filename*=UTF-8''" + quote(safe or "download", safe="")


async def relay(
    stack: AsyncExitStack, request: Request, url: str, *, git: bool = False
) -> StreamingResponse:
    """rewrite + modifyResponse: pass only required protocol headers in both directions."""
    limiter = _git if git else _downloads
    try:
        limiter.acquire_nowait()
    except anyio.WouldBlock:
        raise HTTPException(429, "已有下载进行中，请稍后重试") from None
    stack.callback(limiter.release)
    post = request.method == "POST"
    headers: dict[str, str] = {}
    if git:
        if proto := request.headers.get("git-protocol"):
            headers["Git-Protocol"] = proto
        if post:
            mime = "application/x-git-upload-pack-request"
            if request.headers.get("content-type") != mime:
                raise HTTPException(415, "Invalid Git request")
            headers["Content-Type"] = mime
            if encoding := request.headers.get("content-encoding"):
                if encoding != "gzip":
                    raise HTTPException(415, "Invalid Git encoding")
                headers["Content-Encoding"] = encoding
    elif byte_range := request.headers.get("range"):
        if not re.fullmatch(r"bytes=(?:[0-9]{1,18}-[0-9]{0,18}|-[0-9]{1,18})", byte_range):
            raise HTTPException(416, "仅支持单段续传")
        headers["Range"] = byte_range
        if validator := request.headers.get("if-range"):
            headers["If-Range"] = validator
    response = await round_trip(
        stack, url, method=request.method, headers=headers, follow=not git,
        body=bounded(request.stream(), 16 * 1024**2) if post else None,
    )
    status = response.status_code
    if status not in ({200} if git else {200, 206}):
        raise HTTPException(status if status in {404, 416, 429} else 502, "GitHub 资源不可用")
    limit = GIT_LIMIT if git else FILE_LIMIT
    src = response.headers
    size = src.get("content-length", "0")
    if not size.isdigit() or len(size) > 18 or int(size) > limit:
        raise HTTPException(413, "超过传输上限")
    if src.get("content-encoding", "identity") != "identity":
        raise HTTPException(502, "GitHub 返回了意外编码")
    out = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
           "X-Accel-Buffering": "no"}
    if "content-length" in src:
        out["Content-Length"] = size
    if git:
        media = "application/x-git-upload-pack-" + ("result" if post else "advertisement")
        if src.get("content-type") != media:
            raise HTTPException(502, "GitHub 未返回 Git 数据")
    else:
        if status == 206:
            match = re.fullmatch(r"bytes (\d{1,18})-(\d{1,18})/(\d{1,18})", src.get("content-range", ""))
            if not match or "Range" not in headers:
                raise HTTPException(502, "GitHub 返回了无效的续传范围")
            start, end, total = map(int, match.groups())
            first, last = headers["Range"][6:].split("-")
            expected = int(first) if first else max(0, total - int(last))
            final = min(total - 1, int(last)) if first and last else total - 1
            if (start, end) != (expected, final):
                raise HTTPException(502, "GitHub 返回了不匹配的续传范围")
            if total > limit or not start <= end < total or end - start + 1 != int(size):
                raise HTTPException(416, "续传范围不可用")
        media = "application/octet-stream"
        out["Content-Disposition"] = _filename(url.rsplit("/", 1)[-1])
        for name in ("accept-ranges", "content-range", "etag", "last-modified"):
            if name in src:
                out[name] = src[name]
    return StreamingResponse(
        bounded(response.aiter_raw(), limit, started=True), status_code=status, media_type=media, headers=out,
    )
