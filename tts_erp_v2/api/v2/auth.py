"""/v2/auth/* — browser login flow（用户名 + 密码 + 服务端会话）.

设计：docs/design/user-account-authz-design.md

Routes:
- ``GET  /v2/auth/login``           — login page (HTML, public)
- ``POST /v2/auth/login``           — username+password → session cookie（公开，限流）
- ``POST /v2/auth/logout``          — 吊销服务端会话 + 清 cookie（公开，幂等）
- ``GET  /v2/auth/me``              — 会话状态（公开；自校验 cookie）
- ``POST /v2/auth/change-password`` — 改密（登录用户；吊销其他会话）

Security notes:
- 会话凭证 = 不透明随机 token，库 ``security.user_sessions`` 只存 sha256；
  登出/禁用/改密走 ``revoked_at`` 即时生效。
- 登录失败信息统一（防用户枚举）；用户不存在也跑一次 argon2 校验。
- 登录限流（IP 滑动窗口，``TTS_ERP_LOGIN_RATE_LIMIT``，默认 10 次/分）；
  端点免 auth，共享限流跳过匿名请求，不设防就是免费暴力破解入口。
- ``next`` 校验（仅同源绝对路径）防 open redirect。
- 同域多服务部署：cookie 专属名 tts_erp_session + Path=root_path 严格隔离（§5.2）。
"""

from __future__ import annotations

import logging
import re
import sys
from urllib.parse import unquote

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from tts_erp_v2.accounts import service
from tts_erp_v2.accounts.passwords import PasswordPolicyError
from tts_erp_v2.api.v2 import frontend_pages
from tts_erp_v2.middleware import session_auth
from tts_erp_v2.middleware.access_log import key_prefix

router = APIRouter(prefix="/v2/auth", tags=["auth"])

# Dedicated logger for login-flow business events. Operators grep this
# to answer "what key did the user just try?" without scraping the
# access log (which has the key hash for SUCCESSFUL logins only —
# the request body never reaches the access log, so failed-attempt
# key correlation is impossible there).
login_logger = logging.getLogger("tts_erp_v2.auth.login")

# Same uvicorn-root-has-no-handler problem documented in
# tts_erp_v2/middleware/access_log.py. Attach a stdout handler
# explicitly so the structured event reaches logs/stdout.log
# (via systemd's StandardOutput=append:). ``propagate=False`` keeps
# the same line from also being emitted to stderr through the
# lastResort handler. setLevel(INFO) for the same reason: without
# it the default WARNING drops info-level records before the
# handler runs.
login_logger.setLevel(logging.INFO)
if not any(
  isinstance(h, logging.StreamHandler) and h.stream is sys.stdout
  for h in login_logger.handlers
):
  _stdout = logging.StreamHandler(sys.stdout)
  _stdout.setFormatter(logging.Formatter("%(message)s"))
  login_logger.addHandler(_stdout)
  login_logger.propagate = False

DEFAULT_NEXT = "/v2/pages/dashboard"


class LoginBody(BaseModel):
  username: str = Field(min_length=1, max_length=64)
  password: str = Field(min_length=1, max_length=128)
  next: str | None = None


class ChangePasswordBody(BaseModel):
  oldPassword: str = Field(min_length=1, max_length=128)
  newPassword: str = Field(min_length=1, max_length=128)


def _valid_next(raw: str | None) -> str:
  """Open-redirect guard: only same-origin absolute paths are allowed."""
  if not raw:
    return DEFAULT_NEXT
  if not raw.startswith("/") or raw.startswith("//") or "\\" in raw:
    return DEFAULT_NEXT
  # Match the existing shared pathFor boundary; do not normalize destinations.
  path = raw.split("?", 1)[0].split("#", 1)[0]
  if re.search(r"%(?![0-9a-fA-F]{2})", path):
    return DEFAULT_NEXT
  try:
    decoded = unquote(path, errors="strict")
  except UnicodeError:
    return DEFAULT_NEXT
  if (decoded.startswith("//") or "\\" in decoded
      or re.search(r"[\x00-\x1f\x7f]", decoded)
      or any(segment in {".", ".."} for segment in decoded.split("/"))):
    return DEFAULT_NEXT
  return raw


def _client_bucket(request: Request) -> str:
  """Throttle bucket for one login client.

  Uses the direct peer IP (the NAT proxy in production). X-Forwarded-For
  is deliberately NOT trusted — it is client-spoofable, while a shared
  proxy bucket is acceptable for a single-operator tool.
  """
  return request.client.host if request.client else "?"


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request) -> Response:
  """Render the login form (public). Injects the validated ``next``
  (prepended with the NGINX prefix so the post-login redirect lands
  on a path NGINX actually serves)."""
  raw_next = _valid_next(request.query_params.get("next"))
  # root_path (set once from TTS_ERP_EXTERNAL_PREFIX in app.py) is the
  # single source of truth for the external mount prefix.
  prefix = request.scope.get("root_path", "").rstrip("/")
  # Middleware redirects keep ``next`` route-relative, but page JS from older
  # deployments may already include root_path (for example /tts/v2/pages/...).
  # Prefix idempotently so either caller lands on exactly one external prefix;
  # a duplicated /tts/tts/... path is unknown to the policy and falls back to
  # readwrite, producing a misleading readonly 403.
  already_prefixed = bool(prefix) and (
    raw_next == prefix or raw_next.startswith(f"{prefix}/")
  )
  next_url = raw_next if already_prefixed else f"{prefix}{raw_next}"
  raw_cookie = request.cookies.get(session_auth.SESSION_COOKIE_NAME)
  if raw_cookie:
    try:
      from tts_erp_v2.db.base import get_session_factory

      with get_session_factory()() as db:
        credential = service.authenticate_session_token(db, raw_cookie)
      if credential is not None:
        return RedirectResponse(url=next_url, status_code=status.HTTP_302_FOUND)
    except Exception:  # noqa: BLE001 — public page stays renderable
      login_logger.warning("result=login_page_store_unavailable")
  return frontend_pages.render_frontend_page(request, "login", login_next_path=next_url)


@router.post("/login")
def login(body: LoginBody, request: Request) -> Response:
  """用户名+密码认证并签发服务端会话 cookie。"""
  username = body.username.strip().lower()
  retry_after = session_auth.login_throttle_hit(_client_bucket(request))
  if retry_after is not None:
    login_logger.info(
      "result=throttled user=%s retry_after=%d",
      key_prefix(username),
      retry_after,
    )
    return JSONResponse(
      status_code=status.HTTP_429_TOO_MANY_REQUESTS,
      headers={"Retry-After": str(retry_after)},
      content={
        "detail": "too many login attempts",
        "retry_after_s": retry_after,
      },
    )
  from tts_erp_v2.db.base import get_session_factory

  try:
    with get_session_factory()() as db:
      user = service.authenticate(db, username, body.password)
      if user is None:
        # 统一错误文案（防用户枚举）；用户名前缀仅供运维日志排查。
        login_logger.info("result=invalid user=%s", key_prefix(username))
        return JSONResponse(
          status_code=status.HTTP_401_UNAUTHORIZED,
          content={"detail": "用户名或密码错误"},
        )
      token = service.sessions.create_session(
        db,
        user_id=user.id,
        ttl_seconds=session_auth.session_ttl_seconds(),
        ip=request.client.host if request.client else None,
        user_agent=(request.headers.get("user-agent") or "")[:256] or None,
      )
      service.touch_login(db, user)
      context = service.load_user_context(db, user.id)
  except Exception as exc:  # noqa: BLE001 — auth store unreachable → fail closed
    login_logger.warning(
      "result=store_unavailable user=%s error=%s",
      key_prefix(username),
      type(exc).__name__,
    )
    return JSONResponse(
      status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
      content={"detail": f"auth store unavailable: {type(exc).__name__}"},
    )

  login_logger.info(
    "result=ok user=%s uid=%d", key_prefix(username), user.id
  )
  resp = JSONResponse(
    content={
      "ok": True,
      "username": user.username,
      "displayName": user.display_name,
      "role": context.api_tier if context else "readonly",
      "pages": sorted(context.session_pages) if context else [],
    }
  )
  # Path=root_path（生产 /tts）：同域其他路径的服务收不到本 cookie。
  resp.set_cookie(
    key=session_auth.SESSION_COOKIE_NAME,
    value=token,
    max_age=session_auth.session_ttl_seconds(),
    httponly=True,
    secure=session_auth.session_secure_flag(),
    samesite="lax",
    path=session_auth.cookie_path(request.scope.get("root_path", "")),
  )
  return resp


@router.post("/logout")
def logout(request: Request) -> Response:
  """吊销当前会话并清 cookie（幂等，公开）。"""
  raw = request.cookies.get(session_auth.SESSION_COOKIE_NAME)
  if raw:
    try:
      from tts_erp_v2.db.base import get_session_factory

      with get_session_factory()() as db:
        service.sessions.revoke_session(db, raw)
    except Exception:  # noqa: BLE001 — 登出尽力而为：cookie 仍会清除
      login_logger.warning("result=revoke_failed")
  resp = Response(status_code=status.HTTP_204_NO_CONTENT)
  resp.delete_cookie(
    session_auth.SESSION_COOKIE_NAME,
    path=session_auth.cookie_path(request.scope.get("root_path", "")),
  )
  return resp


@router.get("/me")
def me(request: Request) -> dict:
  """会话状态（公开；自校验 cookie + 回库复查，吊销/禁用即时反映）."""
  raw = request.cookies.get(session_auth.SESSION_COOKIE_NAME)
  if not raw:
    return {"authenticated": False}
  try:
    from tts_erp_v2.db.base import get_session_factory

    with get_session_factory()() as db:
      credential = service.authenticate_session_token(db, raw)
  except Exception as exc:
    login_logger.warning("result=me_store_unavailable error=%s", type(exc).__name__)
    raise HTTPException(
      status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
      detail="服务暂不可用",
    ) from exc
  if credential is None:
    return {"authenticated": False}
  return {
    "authenticated": True,
    "username": credential.username,
    "displayName": credential.display_name,
    # role 字段保留 = api_tier 文本（页面 JS 现用字段，兼容不破）。
    "role": credential.role.value,
    "roles": [],  # 页面暂不消费；需要时用 /v2/users/{id} 查
    "pages": sorted(credential.pages),
  }


@router.post("/change-password")
def change_password(body: ChangePasswordBody, request: Request) -> Response:
  """登录用户改自己的密码；成功后吊销其他会话。"""
  raw = request.cookies.get(session_auth.SESSION_COOKIE_NAME)
  credential = None
  if raw:
    try:
      from tts_erp_v2.db.base import get_session_factory

      with get_session_factory()() as db:
        credential = service.authenticate_session_token(db, raw)
        if credential is None:
          return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"detail": "未登录"},
          )
        try:
          service.change_password(
            db,
            user_id=credential.user_id,
            old_password=body.oldPassword,
            new_password=body.newPassword,
            keep_session_id=credential.session_id,
          )
        except (service.AccountError, PasswordPolicyError) as exc:
          return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST, content={"detail": str(exc)}
          )
    except Exception as exc:  # noqa: BLE001 — fail closed
      login_logger.warning("result=pw_change_store_error error=%s", type(exc).__name__)
      return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": f"auth store unavailable: {type(exc).__name__}"},
      )
  else:
    return JSONResponse(
      status_code=status.HTTP_401_UNAUTHORIZED, content={"detail": "未登录"}
    )
  login_logger.info("result=pw_changed uid=%d", credential.user_id)
  return JSONResponse(content={"ok": True})
