"""One database-clock lease per seller/advertiser. Hold the row lock through writes."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

_SCOPE = "seller_id=:seller AND advertiser_id=:advertiser"
TTL = timedelta(minutes=3)


def _locked(sess: Session, scope: dict) -> Any:
    return sess.execute(
        text(f"SELECT * FROM plugin.ad_collection_leases WHERE {_SCOPE} FOR UPDATE"),
        scope,
    ).first()


def authorized(
    sess: Session, scope: dict, instance: str | None, generation: int | None
) -> bool:
    row = _locked(sess, scope)
    if generation is None:
        return row is None or not row.enforced
    return bool(
        row
        and str(row.instance_id) == instance
        and row.lease_generation == generation
        and row.expires_at
        and row.expires_at > sess.scalar(text("SELECT clock_timestamp()"))
    )


def mark_success(sess: Session, scope: dict, task: str) -> None:
    sess.execute(
        text(f"""
        UPDATE plugin.ad_collection_leases
        SET task_success_at = task_success_at || jsonb_build_object(CAST(:task AS text), clock_timestamp()),
            updated_at = clock_timestamp() WHERE {_SCOPE}
    """),
        {**scope, "task": task},
    )


def heartbeat(
    sess: Session,
    scope: dict,
    *,
    instance: str,
    version: str,
    generation: int | None,
    action: str,
) -> dict[str, Any]:
    sess.execute(
        text("""
        INSERT INTO plugin.ad_collection_leases (seller_id, advertiser_id)
        VALUES (:seller,:advertiser) ON CONFLICT DO NOTHING
    """),
        scope,
    )
    row = _locked(sess, scope)
    now = sess.scalar(text("SELECT clock_timestamp()"))
    live = bool(row.instance_id and row.expires_at and row.expires_at > now)
    mine = (
        live and str(row.instance_id) == instance and generation == row.lease_generation
    )
    # A delayed renew/release can never grant a new lease, even to the same installation.
    grant = action == "acquire" and not live and generation is None
    owned = grant or (mine and action in ("renew", "discovery"))
    params = {**scope, "now": now}
    if grant or (mine and action == "release"):
        sess.execute(
            text(f"""
            UPDATE plugin.ad_sync_runs SET superseded_at=:now, updated_at=:now
            WHERE {_SCOPE} AND completed_at IS NULL AND superseded_at IS NULL
              AND (lease_generation IS NOT NULL OR :enforced)
        """),
            {**params, "enforced": row.enforced},
        )
    if owned:
        if action == "discovery":
            mark_success(sess, scope, "discovery")
        row = sess.execute(
            text(f"""
            UPDATE plugin.ad_collection_leases SET
                instance_id=CAST(:instance AS uuid), plugin_version=:version,
                lease_generation=lease_generation+:increment,
                acquired_at=CASE WHEN :increment=1 THEN :now ELSE acquired_at END,
                heartbeat_at=:now, expires_at=:expires, updated_at=:now
            WHERE {_SCOPE} RETURNING *
        """),
            {
                **params,
                "instance": instance,
                "version": version,
                "increment": int(grant),
                "expires": now + TTL,
            },
        ).one()
    elif mine and action == "release":
        row = sess.execute(
            text(f"""
            UPDATE plugin.ad_collection_leases SET instance_id=NULL, expires_at=:now, updated_at=:now
            WHERE {_SCOPE} RETURNING *
        """),
            params,
        ).one()
    result = {
        "owned": owned,
        "enforced": row.enforced,
        "generation": row.lease_generation if owned else None,
        "serverTime": now.isoformat(),
        "expiresAt": row.expires_at.isoformat() if row.expires_at else None,
        "lastSuccess": row.task_success_at,
    }
    sess.commit()
    return result
