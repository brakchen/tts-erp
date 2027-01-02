"""Execution ownership. A missing pulse never releases a job slot."""

from __future__ import annotations

import logging
import os
import socket
from contextlib import contextmanager, nullcontext
from threading import Event, Thread
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.engine import Engine

from .run_status import RunStatus

log = logging.getLogger(__name__)
INSTANCE = f"{socket.gethostname()}:{os.getpid()}:{uuid4()}"
HEARTBEAT_SECONDS = 15


def claim(factory, name: str) -> tuple[int, str] | None:
    token = str(uuid4())
    with factory() as s, s.begin():
        rid = s.scalar(
            text("""UPDATE integration.sync_runs
            SET status=:running, started_at=now(), worker_instance=:worker,claim_id=:token,
                progress='claimed',progress_at=now()
            WHERE job_name=:name AND status=:queued AND claim_id IS NULL RETURNING id"""),
            {
                "worker": INSTANCE,
                "token": token,
                "name": name,
                "running": RunStatus.RUNNING,
                "queued": RunStatus.QUEUED,
            },
        )
    return (rid, token) if rid is not None else None


def progress(factory, rid: int, token: str, stage: str | None = None) -> bool:
    with factory() as s, s.begin():
        return (
            s.scalar(
                text("""UPDATE integration.sync_runs
            SET heartbeat_at=clock_timestamp(),progress=coalesce(:stage,progress),
                progress_at=CASE WHEN CAST(:stage AS text) IS NULL THEN progress_at ELSE clock_timestamp() END
            WHERE id=:rid AND status=:running AND claim_id=:token AND child_pid=:pid RETURNING id"""),
                {
                    "rid": rid,
                    "token": token,
                    "stage": stage,
                    "pid": os.getpid(),
                    "running": RunStatus.RUNNING,
                },
            )
            is not None
        )


def _pulse(factory, rid: int, token: str, stop: Event) -> None:
    while not stop.wait(HEARTBEAT_SECONDS):
        try:
            if not progress(factory, rid, token):
                return
        except Exception:
            log.exception("Heartbeat unavailable for run %s", rid)


@contextmanager
def execution_guard(factory, rid: int, token: str):
    # A dedicated, transaction-free connection remains pinned through business commits.
    # Test fixtures may already bind their factory to an outer Connection.
    with factory() as session:
        bind = session.get_bind()
    connection = (
        bind.connect().execution_options(isolation_level="AUTOCOMMIT")
        if isinstance(bind, Engine)
        else nullcontext(bind)
    )
    with connection as conn:
        params = {"id": rid}
        if not conn.scalar(
            text("SELECT pg_try_advisory_lock(-CAST(:id AS bigint))"), params
        ):
            raise RuntimeError("Execution already active")
        try:
            with factory() as s, s.begin():
                row = s.execute(
                    text("""UPDATE integration.sync_runs
                    SET child_pid=:pid,heartbeat_at=now(),progress='started',progress_at=now()
                    WHERE id=:id AND status=:running AND claim_id=:token AND child_pid IS NULL
                    RETURNING job_name,targets"""),
                    {
                        "id": rid,
                        "pid": os.getpid(),
                        "token": token,
                        "running": RunStatus.RUNNING,
                    },
                ).one_or_none()
            if row is None:
                raise RuntimeError("Expired or already started claim")
            stop = Event()
            pulse = Thread(target=_pulse, args=(factory, rid, token, stop), daemon=True)
            pulse.start()
            try:
                yield row
            finally:
                stop.set()
                pulse.join(timeout=2)
        finally:
            try:
                conn.scalar(
                    text("SELECT pg_advisory_unlock(-CAST(:id AS bigint))"), params
                )
            except Exception:
                conn.invalidate()
                raise
