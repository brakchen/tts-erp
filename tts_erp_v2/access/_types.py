"""Immutable public values for access and deployment decisions."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal


@dataclass(frozen=True, slots=True)
class DeploymentPathInput:
    """Raw deployment-path facts extracted by an HTTP adapter."""

    path: str
    raw_path: bytes | None
    root_path: str


@dataclass(frozen=True, slots=True)
class CanonicalPath:
    """Canonical downstream and route-relative forms of one request path."""

    downstream_path: str
    downstream_raw_path: bytes | None
    route_path: str
    root_path: str


class Role(StrEnum):
    READONLY = "readonly"
    READWRITE = "readwrite"
    ADMIN = "admin"

    @property
    def level(self) -> int:
        return {
            Role.READONLY: 1,
            Role.READWRITE: 2,
            Role.ADMIN: 3,
        }[self]


class AuthMode(StrEnum):
    OFF = "off"
    SHADOW = "shadow"
    ENFORCE = "enforce"


class PageGateMode(StrEnum):
    """P1 页面门开关（方案 §4.5）。

    刻意与 :class:`AuthMode` 分开：复用 auth mode 会连带关掉鉴权本身。
    只作用于本阶段**新增**的页面门；复刻既有门（legacy_parity）的规则始终强制。

    默认 `ENFORCE`（2026-12-07 拍板：不要影子期）；`SHADOW` 保留为紧急回退开关
    （新增门放行 + would_deny 日志），非法值 fail-closed 为 `ENFORCE`。
    """

    SHADOW = "shadow"
    ENFORCE = "enforce"


class AccessEffect(StrEnum):
    ALLOW = "allow"
    SHADOW_ALLOW = "shadow_allow"
    DENY = "deny"
    REDIRECT = "redirect"
    UNAVAILABLE = "unavailable"
    RATE_LIMITED = "rate_limited"


@dataclass(frozen=True, slots=True)
class AccessRequest:
    method: str
    route_path: str
    accepts_html: bool
    client_ip: str
    session_cookie: str | None = None
    bearer_key: str | None = None
    api_key: str | None = None
    # 页面门的 query 变体需要（view=management / scope=focused 等）。
    query: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Credential:
    key_hash: str
    role: Role
    scopes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class UserCredential:
    """会话用户凭证（设计 §7.2）：api_tier 代入路由角色矩阵，pages 控页面入口."""

    user_id: int
    username: str
    display_name: str
    role: Role  # api_tier 映射（readonly/readwrite/admin）
    pages: frozenset[str]  # 有效页面权限点 {"page:dashboard", …}
    session_id: int | None = None

    @property
    def key_hash(self) -> str:
        # 限流/日志桶键复用同一 shape（非 API key 语义）。
        return f"user:{self.user_id}"


@dataclass(frozen=True, slots=True)
class AccessGrant:
    mode: AuthMode
    role: Role | None = None
    key_hash: str | None = None
    scopes: tuple[str, ...] = ()
    auth_method: Literal["cookie", "bearer"] | None = None
    bypass: bool = False
    user: UserCredential | None = None  # 会话用户凭证（cookie 登录）；API key 为 None

    def allows(self, required: Role) -> bool:
        if self.bypass:
            return True
        return self.role is not None and self.role.level >= required.level


@dataclass(frozen=True, slots=True)
class AccessDecision:
    effect: AccessEffect
    grant: AccessGrant
    required_role: Role | None = None
    status: int | None = None
    detail: str | None = None
    challenge: bool = False
    retry_after: int | None = None
    rate_limit: int | None = None
