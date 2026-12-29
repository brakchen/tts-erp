"""Outbound-only ERP transport. Do not attach the API key to media requests."""

from __future__ import annotations

import ctypes
import json
import urllib.parse
import urllib.request
from ctypes import wintypes
from pathlib import Path


class Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def dpapi(value: bytes, *, decode: bool = False) -> bytes:
    block = ctypes.create_string_buffer(value)
    src = Blob(len(value), ctypes.cast(block, ctypes.c_void_p))
    out = Blob()
    crypt = ctypes.windll.crypt32
    fn = crypt.CryptUnprotectData if decode else crypt.CryptProtectData
    if not fn(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(out)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(out.data))


def checked(url: str) -> str:
    u = urllib.parse.urlsplit(url)
    if not u.hostname or u.username or u.password or u.fragment or "\\" in url:
        raise ValueError("ERP 地址无效")
    if u.scheme != "https" and not (
        u.scheme == "http" and u.hostname in {"localhost", "127.0.0.1", "::1"}
    ):
        raise ValueError("仅支持 HTTPS 和本机回环测试")
    return url


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Transport:
    def __init__(self, root: str, token: str, media_host: str = ""):
        self.base = checked(root.rstrip("/"))
        if "?" in root:
            raise ValueError("ERP 地址不允许查询串")
        self.token = token
        self.allowed = {urllib.parse.urlsplit(self.base).netloc, media_host}
        self.opener = urllib.request.build_opener(NoRedirect)

    def post(self, path: str, body: dict) -> dict:
        url = self.base + "/v2/video-qc/" + path
        req = urllib.request.Request(
            url,
            json.dumps(body, ensure_ascii=False).encode(),
            headers={
                "Authorization": "Bearer " + self.token,
                "Content-Type": "application/json",
            },
        )
        with self.opener.open(req, timeout=15) as r:
            return json.loads(r.read(512 * 1024))

    def media(self, url: str) -> str:
        if urllib.parse.urlsplit(checked(url)).netloc not in self.allowed:
            raise ValueError("未授权的素材存储地址")
        return url

    def download(self, url: str, dest: Path, limit: int) -> None:
        if dest.is_file() and 0 < dest.stat().st_size <= limit:
            return
        tmp = dest.with_suffix(".part")
        try:
            with (
                self.opener.open(self.media(url), timeout=60) as r,
                tmp.open("wb") as f,
            ):
                size = int(r.headers.get("Content-Length", "0"))
                if size > limit:
                    raise ValueError("素材超过大小限制")
                while chunk := r.read(1024 * 256):
                    if f.tell() + len(chunk) > limit:
                        raise ValueError("下载过大")
                    f.write(chunk)
                if not f.tell() or (size and f.tell() != size):
                    raise OSError("下载不完整")
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)

    def upload(self, url: str, path: Path, mime: str) -> None:
        limit = 8 if mime == "image/jpeg" else 200
        if not 0 < path.stat().st_size <= limit * 1024 * 1024:
            raise ValueError("回传文件过大")
        with path.open("rb") as f:
            req = urllib.request.Request(
                self.media(url),
                data=f,
                method="PUT",
                headers={
                    "Content-Type": mime,
                    "Content-Length": str(path.stat().st_size),
                },
            )
            with self.opener.open(req, timeout=90) as r:
                r.read(4096)
