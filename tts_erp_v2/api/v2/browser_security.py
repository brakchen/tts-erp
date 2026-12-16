from __future__ import annotations

import json
import logging
import re
import secrets
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from fastapi import APIRouter, Request
from fastapi.responses import Response

from tts_erp_v2.middleware.rate_limit import shared_hit

logger = logging.getLogger("tts_erp_v2.browser_security")
router = APIRouter(tags=["browser-security"])

_MAX_REPORT_BYTES = 16 * 1024
_MAX_REPORTS = 20
_REPORT_PATH = "/v2/browser-security/reports"


def new_nonce() -> str:
    return secrets.token_urlsafe(18)


def security_headers(root_path: str, nonce: str) -> dict[str, str]:
    report_url = f"{root_path.rstrip('/')}{_REPORT_PATH}"
    policy = "; ".join([
        "default-src 'self'",
        f"script-src 'nonce-{nonce}' 'strict-dynamic' 'report-sample'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob: https: http://127.0.0.1:* http://localhost:*",
        "media-src 'self' blob: https: http://127.0.0.1:* http://localhost:*",
        "font-src 'self' data:",
        "connect-src 'self' https: wss: http://127.0.0.1:* http://localhost:* ws://127.0.0.1:* ws://localhost:*",
        "worker-src 'self' blob:",
        "object-src 'none'",
        "base-uri 'none'",
        "frame-ancestors 'none'",
        "form-action 'self'",
        "report-to default",
        f"report-uri {report_url}",
    ])
    return {
        "Content-Security-Policy": policy,
        "Content-Security-Policy-Report-Only": "require-trusted-types-for 'script'; report-to default",
        "Reporting-Endpoints": f'default="{report_url}"',
        "X-Frame-Options": "DENY",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=(), fullscreen=(self)",
    }


def nonce_tags(html: str, nonce: str) -> str:
    def script_tag(match: re.Match[str]) -> str:
        attributes = match.group(1)
        if 'id="frontend-bootstrap"' in attributes:
            return match.group(0)
        return f'<script{attributes} nonce="{nonce}">'

    return re.sub(r"<script\b([^>]*)>", script_tag, html.replace("<style>", f'<style nonce="{nonce}">'))


def _safe_source(value: Any) -> str:
    if not isinstance(value, str) or not value:
        return "unknown"
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        if parsed.port:
            host = f"{host}:{parsed.port}"
    except ValueError:
        return "invalid"
    return urlunsplit((parsed.scheme, host, parsed.path[:240], "", ""))


def _report_bodies(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict) and isinstance(payload.get("csp-report"), dict):
        return [payload["csp-report"]]
    if isinstance(payload, list):
        bodies = []
        for item in payload[:_MAX_REPORTS]:
            if isinstance(item, dict) and isinstance(item.get("body"), dict):
                bodies.append(item["body"])
        return bodies
    return []


@router.post(_REPORT_PATH, status_code=204)
async def receive_report(request: Request) -> Response:
    client_host = request.client.host if request.client else "unknown"
    retry_after = shared_hit(f"browser-security:{client_host}")
    if retry_after is not None:
        return Response(status_code=429, headers={"Retry-After": str(retry_after)})
    content_type = request.headers.get("content-type", "").split(";", 1)[0]
    if content_type not in {"application/reports+json", "application/csp-report"}:
        return Response(status_code=415)
    raw = await request.body()
    if len(raw) > _MAX_REPORT_BYTES:
        return Response(status_code=413)
    try:
        bodies = _report_bodies(json.loads(raw))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return Response(status_code=400)
    if not bodies:
        return Response(status_code=400)
    for body in bodies:
        directive = body.get("effective-directive") or body.get("violated-directive") or "unknown"
        source = _safe_source(body.get("blocked-uri") or body.get("blockedURI"))
        logger.info("csp violation directive=%s source=%s", directive, source)
    return Response(status_code=204)
