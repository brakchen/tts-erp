"""运行日志事件上下文与脱敏：连接串、SQL 参数与凭据不进 journal。"""


from __future__ import annotations

import re
import traceback
from dataclasses import dataclass
from datetime import date


@dataclass(slots=True)
class _JobContext:
    """Where the job was when it failed, so the journal can point at it.

    The failure output carries this context: the stage says which phase ran
    (lock / read / write / stale repair) and the shop and window say which
    unit of work was in flight.
    """

    stage: str = "start"
    shop_pk: int | None = None
    start: date | None = None
    end: date | None = None


#: 连接串（任何 scheme://... 形式）与凭据不进 journal。
_URL_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://[^\s'\"<>]+")


#: SQLAlchemy 的参数回显整体丢弃：参数里可能有凭据。
_PARAMS_RE = re.compile(r"\[parameters:[^\]]*\]")


#: 形如 password=... / token: ... 的键值对。
#: 值必须整段吃掉，否则凭据会残留在 journal 里。三种形态都要覆盖：引号成对的
#: 值（值里可能有空格）、带认证方案的值（Authorization: Bearer <token>）、
#: 以及不含空白的裸值。键后面的引号（JSON 形状的 "password": "..."）也一并吃掉。
_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|authorization)\b"
    r"['\"]?\s*[:=]\s*"
    r"(?:"
    r'"[^"]*"'                             # 双引号值（可能有空格）
    r"|'[^']*'"                             # 单引号值（可能有空格）
    r"|(?:bearer|basic|digest|token)\s+\S+"  # 认证方案 + 空格 + 凭据
    r"|\S+"                                   # 裸值（不含空白）
    r")"
)


#: 单条 journal 事件的 traceback 长度上限。
_MAX_TRACEBACK_CHARS = 4000


#: 单条 journal 事件的异常消息长度上限。
_MAX_MESSAGE_CHARS = 1000


def _sanitize(value: str) -> str:
    """Strip connection strings and credentials out of a journal message."""
    text = _URL_RE.sub("<redacted-url>", value)
    text = _PARAMS_RE.sub("[parameters redacted]", text)
    text = _SECRET_RE.sub(lambda m: f"{m.group(1)}=<redacted>", text)
    return text


def _format_traceback(error: BaseException) -> str:
    """The traceback of one failure, sanitized and length-capped."""
    rendered = "".join(
        traceback.format_exception(type(error), error, error.__traceback__)
    )
    return _sanitize(rendered)[:_MAX_TRACEBACK_CHARS]
