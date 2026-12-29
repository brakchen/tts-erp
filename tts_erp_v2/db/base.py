"""Declarative base + engine/session factory for tts_erp_v2.

Reads TTS_ERP_DB_URL from os.environ (populated from .env at app startup).
Does NOT mutate the existing public.* schema or the legacy tables.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Iterator
from datetime import datetime
from typing import Any, ClassVar

from sqlalchemy import create_engine, event
from sqlalchemy.dialects.postgresql import TIMESTAMP
from sqlalchemy.engine import Dialect, Engine
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

# Schemas we manage. Alembic uses these to create schemas before table create.
SCHEMAS: tuple[str, ...] = (
    "integration",
    "commerce",
    "procurement",
    "fulfillment",
    "after_sales",
    "finance",
    "reporting",
    "security",
    "plugin",
    "config",
    "publishing",
    "media",
    "runninghub",
    "video_search",
)


class Base(DeclarativeBase):
    """Declarative base for all tts_erp_v2 models.

    Forces every ``Mapped[datetime]`` annotation to render as
    ``TIMESTAMP WITH TIME ZONE`` on PostgreSQL. V3 §14 requires this
    (time一律 timestamptz). SQLAlchemy 2.0 supports overriding the
    inferred column type per-declarative-base via ``type_annotation_map``.
    """

    # ClassVar：这是 DeclarativeBase 的类级配置（非映射列），SQLAlchemy 按
    # 名从类 dict 读取，注释类型不影响功能；ruff RUF012 要求显式标注。
    type_annotation_map: ClassVar[dict[Any, type]] = {
        datetime: TIMESTAMP(timezone=True),
    }


log = logging.getLogger("tts_erp_v2.db.base")

_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None

# ─── QueuePool 配置（2026-09-06，见 commit 信息 + 压测基线）────────────
# 背景：默认 QueuePool 5+10=15 + pool_pre_ping 每 checkout 一次 SELECT 往返 +
# checkout 超时 30s，是 09-05 cursor 池耗尽 503（排队 100s+）与单进程吞吐
# 上限 ~200 qps 的共因（实测同查询 pre_ping on 198 qps → off 371 qps，
# SQLAlchemy 8 线程 139 qps < 单线程 371 qps = GIL 后池锁排队）。
#
# 决策：
# - pool_pre_ping=False：去掉每 checkout 一次往返。2026-12-06 生产实测：
#   生产机到云库 RTT 约 129ms，且每个 with session.begin() 都会 checkout
#   一次连接；订单/物流逐行事务若开 pre_ping，每行会多一次 SELECT 往返。
#   新建连接偶发被对端关闭（日志停在 psycopg connect 阶段）改由
#   _connect_with_retry 重试 3 次（0.5s/1.5s）处理；单次建连 5s 超时 +
#   TCP keepalive 降低瞬时断连概率。持续超过约 17s 的网络中断仍会失败，
#   由 job 级 2 次重试和 sync_jobs 审计兜底。
# - size 10 / overflow 20（单进程 30）：API + sync-worker 两进程各 30 = 60，
#   PG max_connections=100 留 40 头；09-05 那种 15 连接被占满的耗尽点后移。
# - pool_timeout 10s（原 30s）：真到耗尽时快速失败（503/错误），不再让请求
#   挂 100s 才报错。
POOL_SIZE = 10
POOL_MAX_OVERFLOW = 20
POOL_TIMEOUT_S = 10.0
POOL_RECYCLE_S = 300

# 建连重试：只覆盖偶发的 connect 阶段断开，不改变池内连接复用策略。
CONNECT_ATTEMPTS = 3
CONNECT_BACKOFF_S = (0.5, 1.5)
CONNECT_TIMEOUT_S = 5
CONNECT_KEEPALIVE_ARGS: dict[str, int] = {
    "keepalives": 1,
    "keepalives_idle": 30,
    "keepalives_interval": 10,
    "keepalives_count": 3,
}


def _connect_with_retry(
    dialect: Dialect,
    connection_record: Any,
    cargs: list[Any],
    cparams: dict[str, Any],
) -> DBAPIConnection:
    """Open a DBAPI connection, retrying transient connect failures.

    ``do_connect`` receives the merged ``connect_args`` and returning a
    connection bypasses SQLAlchemy's default connect, so the pool creator and
    URL parsing stay untouched. Only ``OperationalError`` is retried;
    programming and data errors propagate immediately.
    """
    last_error: Exception | None = None
    for attempt in range(1, CONNECT_ATTEMPTS + 1):
        try:
            return dialect.dbapi.connect(*cargs, **cparams)
        except dialect.dbapi.OperationalError as exc:
            last_error = exc
            if attempt == CONNECT_ATTEMPTS:
                break
            delay = CONNECT_BACKOFF_S[min(attempt - 1, len(CONNECT_BACKOFF_S) - 1)]
            log.warning(
                "database connect attempt %d/%d failed (%s); retrying in %.1fs",
                attempt,
                CONNECT_ATTEMPTS,
                type(exc).__name__,
                delay,
            )
            time.sleep(delay)
    if last_error is None:  # pragma: no cover - the loop always raises first
        raise RuntimeError("connect retry exhausted without an error")
    raise last_error


def _resolve_db_url() -> str:
    url = os.environ.get("TTS_ERP_DB_URL")
    if not url:
        raise RuntimeError(
            "TTS_ERP_DB_URL not configured. Set it in .env or os.environ "
            "before importing tts_erp_v2.db.base."
        )
    return url


def get_engine(url: str | None = None, *, echo: bool = False) -> Engine:
    """Return a process-wide Engine. Idempotent; recreate only if url changes."""
    global _engine
    target = url or _resolve_db_url()
    if _engine is None or _engine.url.render_as_string(hide_password=False) != target:
        engine = create_engine(
            target,
            echo=echo,
            future=True,
            # 池参数见模块顶部注释（pre_ping off + recycle 300 + size 10/
            # overflow 20 + checkout 超时 10s）。
            pool_pre_ping=False,
            pool_recycle=POOL_RECYCLE_S,
            pool_size=POOL_SIZE,
            max_overflow=POOL_MAX_OVERFLOW,
            pool_timeout=POOL_TIMEOUT_S,
            connect_args={
                "connect_timeout": CONNECT_TIMEOUT_S,
                **CONNECT_KEEPALIVE_ARGS,
            },
        )
        event.listen(engine, "do_connect", _connect_with_retry)
        _engine = engine
    return _engine


def get_session_factory(engine: Engine | None = None) -> sessionmaker[Session]:
    """Return a process-wide SessionLocal. Idempotent."""
    global _SessionLocal
    if _SessionLocal is None:
        eng = engine or get_engine()
        _SessionLocal = sessionmaker(bind=eng, expire_on_commit=False, future=True)
    return _SessionLocal


def reset_for_testing() -> None:
    """Drop the cached engine/sessionmaker. Used by conftest fixtures."""
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionLocal = None


def reset_session_factory() -> None:
    """Drop only the cached sessionmaker, keeping the engine (and its pool).

    Tests that rebind a session need the factory cleared between cases, but
    disposing the whole engine forces every following test to pay a fresh
    connection handshake. Splitting the two lets the test suite share one
    connection pool while preserving per-test session isolation.
    """
    global _SessionLocal
    _SessionLocal = None


def session_scope() -> Iterator[Session]:
    """Context manager-style session helper for one-off scripts."""
    SessionLocal = get_session_factory()
    sess = SessionLocal()
    try:
        yield sess
        sess.commit()
    except Exception:
        sess.rollback()
        raise
    finally:
        sess.close()
