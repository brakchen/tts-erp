"""Typed access decisions independent of ASGI rendering."""

from __future__ import annotations

from typing import Literal

from anyio.to_thread import run_sync

from tts_erp_v2.access._credentials import authenticate_key, hash_key
from tts_erp_v2.access._policy import required_role
from tts_erp_v2.access._types import (
    AccessDecision,
    AccessEffect,
    AccessGrant,
    AccessRequest,
    Credential,
    Role,
    UserCredential,
)
from tts_erp_v2.accounts.route_pages import page_requirement
from tts_erp_v2.accounts.service import (
    authenticate_git_token,
    authenticate_session_cookie,
)

_MISSING_CREDENTIAL = (
    "missing bearer token (Authorization: Bearer <key> or X-API-Key: <key>)"
)
_INVALID_CREDENTIAL = "invalid, disabled or expired api key"
_STORE_UNAVAILABLE = "auth store unavailable"


def _grant(
    credential: Credential | UserCredential | None = None,
    *,
    auth_method: Literal["cookie", "bearer", "git"] | None = None,
) -> AccessGrant:
    user = credential if isinstance(credential, UserCredential) else None
    return AccessGrant(
        role=credential.role if credential else None,
        key_hash=credential.key_hash if credential else None,
        scopes=credential.scopes if isinstance(credential, Credential) else (),
        auth_method=auth_method,
        user=user,
    )


def authorize_grant(request: AccessRequest, grant: AccessGrant) -> AccessDecision:
    """Check the target route for an already authenticated principal."""
    needed = required_role(request.method, request.route_path)
    detail = None
    if needed is None:
        # Exempt routes never inherit a caller's identity.
        return AccessDecision(effect=AccessEffect.ALLOW, grant=_grant())
    if grant.auth_method == "git" and not request.route_path.startswith("/v2/github-git/"):
        detail = "Git credential is limited to fetch"
    elif not grant.allows(needed):
        detail = f"requires {needed.value}"
    elif grant.user is not None:
        requirement = page_requirement(
            request.method, request.route_path, request.query
        )
        if (
            requirement
            and requirement.pages
            and grant.user.pages.isdisjoint(requirement.pages)
        ):
            detail = f"requires {' or '.join(requirement.pages)}"

    if detail is not None:
        return AccessDecision(
            effect=AccessEffect.DENY,
            grant=grant,
            required_role=needed,
            status=403,
            detail=detail,
        )
    return AccessDecision(effect=AccessEffect.ALLOW, grant=grant, required_role=needed)


async def evaluate_access(
    request: AccessRequest,
) -> AccessDecision:
    """Evaluate one canonical request and return a rendering-neutral decision."""

    needed = required_role(request.method, request.route_path)
    if needed is None:
        return AccessDecision(
            effect=AccessEffect.ALLOW,
            grant=_grant(),
        )

    credential: Credential | UserCredential | None = None
    auth_method: Literal["cookie", "bearer", "git"] | None = None
    auth_state = "none"
    attempted_key = request.bearer_key or request.api_key

    if request.git_token and request.route_path.startswith("/v2/github-git/"):
        try:
            credential = await run_sync(authenticate_git_token, request.git_token)
        except Exception:  # noqa: BLE001 — map auth-store failure to outcome
            return _store_unavailable(needed)
        auth_state = "credential" if credential else "invalid"
        auth_method = "git" if credential else None
    elif request.session_cookie:
        try:
            credential = await run_sync(
                authenticate_session_cookie, request.session_cookie
            )
        except Exception:  # noqa: BLE001 — map auth-store failure to outcome
            return _store_unavailable(needed)
        if credential is not None:
            auth_state = "credential"
            auth_method = "cookie"
        else:
            auth_state = "invalid"

    if credential is None and attempted_key:
        try:
            credential = await run_sync(authenticate_key, attempted_key)
        except Exception:  # noqa: BLE001 — map auth-store failure to outcome
            return _store_unavailable(needed)
        if credential is not None:
            auth_state = "credential"
            auth_method = "bearer"
        elif auth_state == "none":
            auth_state = "invalid"

    grant = _grant(
        credential,
        auth_method=auth_method,
    )
    denied_status: int | None = None
    detail: str | None = None
    if auth_state == "none":
        denied_status = 401
        detail = _MISSING_CREDENTIAL
    elif auth_state == "invalid":
        denied_status = 401
        detail = _INVALID_CREDENTIAL
    else:
        decision = authorize_grant(request, grant)
        if decision.effect is AccessEffect.ALLOW:
            return decision
        denied_status, detail = decision.status, decision.detail

    from tts_erp_v2.middleware import rate_limit

    bucket_id = _denied_bucket(
        request=request,
        credential=credential,
        attempted_key=attempted_key,
    )
    retry_after = rate_limit.shared_hit(bucket_id)
    if retry_after is not None:
        counter = rate_limit.shared_counter()
        return AccessDecision(
            effect=AccessEffect.RATE_LIMITED,
            grant=grant,
            required_role=needed,
            status=429,
            detail="too many requests",
            retry_after=retry_after,
            rate_limit=counter.limit,
        )

    effect = (
        AccessEffect.REDIRECT
        if denied_status == 401
        and request.method.upper() == "GET"
        and request.accepts_html
        else AccessEffect.DENY
    )
    return AccessDecision(
        effect=effect,
        grant=grant,
        required_role=needed,
        status=302 if effect is AccessEffect.REDIRECT else denied_status,
        detail=detail,
        challenge=effect is AccessEffect.DENY and denied_status == 401,
    )


def _store_unavailable(needed: Role) -> AccessDecision:
    return AccessDecision(
        effect=AccessEffect.UNAVAILABLE,
        grant=_grant(),
        required_role=needed,
        status=503,
        detail=_STORE_UNAVAILABLE,
    )


def _denied_bucket(
    *,
    request: AccessRequest,
    credential: Credential | UserCredential | None,
    attempted_key: str | None,
) -> str:
    if credential is not None:
        return credential.key_hash
    if attempted_key:
        return hash_key(attempted_key)
    return f"ip:{request.client_ip}"
