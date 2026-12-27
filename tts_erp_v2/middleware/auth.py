"""Thin ASGI adapter for the access policy module.

The adapter translates ASGI scope values into the public access interface,
publishes the resulting grant for downstream callers, and renders typed
access decisions. Route policy, credential lookup, caching, and decision
ordering live in :mod:`tts_erp_v2.access`.
"""

from __future__ import annotations

import base64
import json
import sys
from urllib.parse import parse_qsl

from tts_erp_v2.access import (
    AccessEffect,
    AccessGrant,
    AccessRequest,
    DeploymentPathInput,
    Role,
    authenticate_hash,
    authenticate_key,
    authorize_grant,
    canonicalize_path,
    clear_credential_cache,
    evaluate_access,
)
from tts_erp_v2.access import required_role as _required_role
from tts_erp_v2.access._context import user_label_var, user_pages_var

# Compatibility exports for existing handler helpers and test fixtures.
ROLE_LEVEL = {role.value: role.level for role in Role}
_LEVEL_NAME = {value: name for name, value in ROLE_LEVEL.items()}


def clear_cache() -> None:
    clear_credential_cache()


def required_role(method: str, path: str) -> int | None:
    role = _required_role(method, path)
    return role.level if role is not None else None


def lookup_role_by_hash(key_hash: str) -> tuple[int, tuple[str, ...]] | None:
    credential = authenticate_hash(key_hash)
    if credential is None:
        return None
    return credential.role.level, credential.scopes


def lookup_role(key: str) -> tuple[int, tuple[str, ...]] | None:
    credential = authenticate_key(key)
    if credential is None:
        return None
    return credential.role.level, credential.scopes


def _git_token(scope: dict) -> str | None:
    for name, value in scope.get("headers", []):
        if name.lower() == b"authorization" and value[:6].lower() == b"basic ":
            try:
                user, _, token = base64.b64decode(value[6:], validate=True).partition(b":")
                return token.decode("ascii") if user == b"git" else None
            except ValueError:
                return None
    return None


def _extract_keys(scope: dict) -> tuple[str | None, str | None]:
    """Return Bearer and X-API-Key values with deterministic precedence."""

    bearer: str | None = None
    api_key: str | None = None
    for header_name, header_value in scope.get("headers") or []:
        name = header_name.decode("latin-1").lower()
        value = header_value.decode("latin-1")
        if name == "authorization" and bearer is None:
            scheme, _, token = value.partition(" ")
            if scheme.lower() == "bearer" and token.strip():
                bearer = token.strip()
        elif name == "x-api-key" and api_key is None and value.strip():
            api_key = value.strip()
    return bearer, api_key


def _extract_cookie(scope: dict, name: str) -> str | None:
    target = name.encode("latin-1")
    for header_name, header_value in scope.get("headers") or []:
        if header_name.lower() != b"cookie":
            continue
        for segment in header_value.decode("latin-1").split(";"):
            key, separator, value = segment.strip().partition("=")
            if separator and key.encode("latin-1") == target:
                return value.strip()
    return None


def _accept_text_html(scope: dict) -> bool:
    for header_name, header_value in scope.get("headers") or []:
        if header_name.lower() == b"accept":
            return "text/html" in header_value.decode("latin-1").lower()
    return False


def _prefix_of(key: str | None) -> str:
    from tts_erp_v2.middleware.access_log import key_prefix

    return key_prefix(key) if key else "-"


def _query_params(scope: dict) -> dict[str, str]:
    """First value per key; the page gate only needs presence + value."""

    raw = scope.get("query_string", b"")
    if not raw:
        return {}
    params: dict[str, str] = {}
    for key, value in parse_qsl(raw.decode("latin-1"), keep_blank_values=True):
        params.setdefault(key, value)
    return params


def _deny_response(
    status: int, message: str, *, accepts_html: bool = False, root_path: str = ""
) -> tuple[int, list[tuple[bytes, bytes]], bytes]:
    if accepts_html and status == 403:
        # Lazy import keeps the access adapter independent during initialization.
        # The renderer preserves 403 and readable facts even without a JS release.
        from tts_erp_v2.api.v2.frontend_pages import render_message_page

        response = render_message_page(root_path, title="无权访问该页面",
            message=message, tone="danger", status_code=403, action="login")
        return status, list(response.raw_headers), bytes(response.body)
    body = json.dumps({"detail": message}).encode()
    headers = [(b"content-type", b"application/json")]
    if status == 401:
        headers.append((b"www-authenticate", b"Bearer"))
    return status, headers, body


class AuthMiddleware:
    """Translate ASGI requests and typed access decisions."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        canonical = canonicalize_path(
            DeploymentPathInput(
                path=scope.get("path", ""),
                raw_path=scope.get("raw_path"),
                root_path=scope.get("root_path", ""),
            )
        )
        scope["path"] = canonical.downstream_path
        if canonical.downstream_raw_path is not None:
            scope["raw_path"] = canonical.downstream_raw_path

        from tts_erp_v2.middleware import rate_limit, session_auth

        git = canonical.route_path.startswith("/v2/github-git/")
        bearer_key, api_key = (None, None) if git else _extract_keys(scope)
        client = str((scope.get("client") or ("?",))[0])
        request = AccessRequest(
            method=scope["method"],
            route_path=canonical.route_path,
            accepts_html=not git and _accept_text_html(scope),
            client_ip=client,
            session_cookie=None if git else _extract_cookie(scope, session_auth.SESSION_COOKIE_NAME),
            git_token=_git_token(scope) if git else None,
            bearer_key=bearer_key,
            api_key=api_key,
            query=_query_params(scope),
        )
        # Only an in-process ASGI subrequest can carry this object. Never
        # derive it from a header, cookie, query parameter or MCP argument.
        parent = scope.pop("erp.parent_grant", None)
        if (
            isinstance(parent, AccessGrant)
            and parent.key_hash
            and request.method == "GET"
            and request.route_path.startswith("/v2/")
        ):
            decision = authorize_grant(request, parent)
            scope["erp.rate_counted"] = True
        else:
            decision = await evaluate_access(request)

        grant = decision.grant
        scope["access_grant"] = grant
        scope["api_key_hash"] = grant.key_hash
        scope["api_key_role"] = grant.role.value if grant.role else None
        scope["api_key_scopes"] = grant.scopes
        scope["auth_method"] = grant.auth_method
        # 会话用户上下文（设计 §5.2）：user_id / username / pages 供 handler、
        # 侧边栏渲染（ContextVar）与审计使用。
        if grant.user is not None:
            scope["user_id"] = grant.user.user_id
            scope["username"] = grant.user.username
            scope["user_pages"] = grant.user.pages
            user_pages_var.set(grant.user.pages)
            user_label_var.set(
                grant.user.display_name or grant.user.username
            )
        else:
            scope["user_id"] = None
            scope["username"] = None
            scope["user_pages"] = None
            user_pages_var.set(None)
            user_label_var.set(None)

        attempted_key = bearer_key or api_key
        if decision.effect is AccessEffect.ALLOW:
            await self.app(scope, receive, send)
            return

        if decision.effect is AccessEffect.RATE_LIMITED:
            retry_after = decision.retry_after or 1
            limit = decision.rate_limit or rate_limit.shared_counter().limit
            sys.stderr.write(
                f"[rate-limit] 429 (auth-denied) path={scope['path']} "
                f"retry_after={retry_after}s\n"
            )
            status, headers, body = rate_limit.too_many_response(
                limit, retry_after
            )
            await send(
                {"type": "http.response.start", "status": status, "headers": headers}
            )
            await send({"type": "http.response.body", "body": body})
            return

        if decision.effect is AccessEffect.REDIRECT:
            query = scope.get("query_string", b"").decode("latin-1")
            next_value = canonical.route_path + (("?" + query) if query else "")
            location = f"{canonical.root_path}/v2/auth/login?next={next_value}"
            await send(
                {
                    "type": "http.response.start",
                    "status": 302,
                    "headers": [
                        (b"location", location.encode("latin-1")),
                        (b"content-type", b"text/plain; charset=utf-8"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": b""})
            return

        status = decision.status or 503
        detail = decision.detail or "auth store unavailable"
        sys.stderr.write(
            f"[auth] denied {status} {scope['method']} {scope['path']} "
            f"from {client} key_prefix={_prefix_of(attempted_key)}\n"
        )
        response_status, headers, body = _deny_response(
            status, detail, accepts_html=_accept_text_html(scope), root_path=canonical.root_path
        )
        if git and status == 401:
            headers = [(b"www-authenticate", b'Basic realm="ERP Git"'),
                       (b"content-type", b"text/plain")]
            body = b"Git read token required"
        await send(
            {
                "type": "http.response.start",
                "status": response_status,
                "headers": headers,
            }
        )
        await send({"type": "http.response.body", "body": body})
