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


class AccessEffect(StrEnum):
    ALLOW = "allow"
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
    git_token: str | None = field(default=None, repr=False)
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
    is_builtin_admin: bool = False  # 自定义角色的 admin 档位不授予内置角色特权

    @property
    def key_hash(self) -> str:
        # 限流/日志桶键复用同一 shape（非 API key 语义）。
        return f"user:{self.user_id}"


@dataclass(frozen=True, slots=True)
class AccessGrant:
    role: Role | None = None
    key_hash: str | None = None
    scopes: tuple[str, ...] = ()
    auth_method: Literal["cookie", "bearer", "git"] | None = None
    user: UserCredential | None = None  # 会话用户凭证（cookie 登录）；API key 为 None

    def allows(self, required: Role) -> bool:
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
