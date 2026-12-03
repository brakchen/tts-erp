"""Persistence helpers for versioned runtime configuration."""

from __future__ import annotations

from hashlib import sha256
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.config import (
    RuntimeConfigItem,
    RuntimeConfigRevision,
    RuntimeConfigSecret,
)
from tts_erp_v2.proxy.token_service import encrypt
from tts_erp_v2.runtime_config.validation import (
    ConfigValidationError,
    iter_secret_references,
    validate_spu_deterioration_alert_runtime_mutation,
)


class ConfigVersionConflict(ValueError):
    """The operator's item snapshot lost an atomic version claim."""


class RetiredSecretError(ValueError):
    """A write attempted to use a secret that was deliberately retired."""


def get_item(session: Session, config_key: str) -> RuntimeConfigItem | None:
    """Load one config row without a lock.

    Writers atomically claim the observed draft/published versions in
    ``_write_item``; reading this row alone is not a concurrency guard.
    """
    return session.execute(
        select(RuntimeConfigItem)
        .where(RuntimeConfigItem.config_key == config_key)
    ).scalar_one_or_none()


def published_revision(
    session: Session, item: RuntimeConfigItem
) -> RuntimeConfigRevision | None:
    if item.published_version is None:
        return None
    return session.execute(
        select(RuntimeConfigRevision).where(
            RuntimeConfigRevision.config_key == item.config_key,
            RuntimeConfigRevision.version == item.published_version,
        )
    ).scalar_one()


def _write_item(session: Session, item: RuntimeConfigItem, **values: Any) -> None:
    """CAS both counters and active state, including a concurrent ERP draft save.

    SQLAlchemy 2 UPDATE/RETURNING, not a SELECT-then-unconditional ORM flush:
    https://docs.sqlalchemy.org/en/20/orm/queryguide/dml.html
    The caller owns the transaction; revision insertion and this claim roll back
    together. No lock is held across a user's editing/network round trip.
    """
    with session.no_autoflush:
        claimed = session.execute(
            update(RuntimeConfigItem)
            .where(
                RuntimeConfigItem.config_key == item.config_key,
                RuntimeConfigItem.draft_version == item.draft_version,
                RuntimeConfigItem.published_version == item.published_version,
                RuntimeConfigItem.retired_at.is_(None),
            )
            .values(draft_version=item.draft_version + 1, **values)
            .returning(RuntimeConfigItem.config_key)
            .execution_options(synchronize_session=False)
        ).scalar_one_or_none()
    if claimed is None:
        raise ConfigVersionConflict("runtime config changed; reload before writing")
    session.refresh(item)


def save_draft(session: Session, *, item: RuntimeConfigItem, payload: dict[str, Any]) -> None:
    """Persist a validated draft without clobbering a concurrent publication."""
    _write_item(session, item, draft_payload=payload)


def publish(
    session: Session,
    *,
    item: RuntimeConfigItem,
    payload: dict[str, Any],
    comment: str | None,
    actor: str,
) -> RuntimeConfigRevision:
    """Insert the next immutable revision for ``item``.

    Both draft and published versions are claimed atomically. The revision
    unique constraint remains a defensive backstop. The secret-reference check
    keeps its row lock because it pairs with secret retirement.
    """
    validate_spu_deterioration_alert_runtime_mutation(item.config_key, payload=payload)
    ensure_secret_references_exist(session, payload)
    next_version = (item.published_version or 0) + 1
    _write_item(session, item, published_version=next_version, draft_payload=None)
    revision = RuntimeConfigRevision(
        config_key=item.config_key,
        version=next_version,
        payload=payload,
        comment=comment,
        created_by=actor,
    )
    session.add(revision)
    session.flush()
    return revision


def lock_referenced_secrets(session: Session, value: Any) -> set[str]:
    """Lock every active secret ``value`` references; return the unusable names.

    Taking the row lock is what serializes this check against
    ``retire_runtime_config_secret``, which locks the same row before scanning
    active configs. Without it an interleaving could publish a revision that
    points at a secret retired a moment later.
    """
    names = set(iter_secret_references(value))
    if not names:
        return set()
    rows = session.execute(
        select(RuntimeConfigSecret.name)
        .where(
            RuntimeConfigSecret.name.in_(names),
            RuntimeConfigSecret.retired_at.is_(None),
        )
        .order_by(RuntimeConfigSecret.name)
        .with_for_update()
    ).scalars()
    return names - set(rows)


def ensure_secret_references_exist(session: Session, value: Any) -> None:
    missing = lock_referenced_secrets(session, value)
    if missing:
        raise KeyError(
            f"referenced active secrets do not exist: {', '.join(sorted(missing))}"
        )


def secret_is_referenced_by_active_config(session: Session, name: str) -> bool:
    """Whether retiring ``name`` would break a current active config or draft."""
    items = session.execute(
        select(RuntimeConfigItem).where(RuntimeConfigItem.retired_at.is_(None))
    ).scalars()
    for item in items:
        values: list[Any] = [item.draft_payload]
        revision = published_revision(session, item)
        if revision is not None:
            values.append(revision.payload)
        for value in values:
            if value is None:
                continue
            try:
                if name in set(iter_secret_references(value)):
                    return True
            except ConfigValidationError:
                # Invalid historical data must never make secret retirement safer.
                return True
    return False


def upsert_secret(session: Session, *, name: str, value: str) -> RuntimeConfigSecret:
    """Atomically create/update an active secret without reviving retired names."""
    fingerprint = sha256(value.encode()).hexdigest()[:16]
    encrypted_value = encrypt(value)
    stmt = (
        insert(RuntimeConfigSecret)
        .values(
            name=name,
            encrypted_value=encrypted_value,
            fingerprint=fingerprint,
        )
        .on_conflict_do_update(
            index_elements=[RuntimeConfigSecret.name],
            set_={
                "encrypted_value": encrypted_value,
                "fingerprint": fingerprint,
            },
            where=RuntimeConfigSecret.retired_at.is_(None),
        )
        .returning(RuntimeConfigSecret)
    )
    row = session.execute(stmt).scalar_one_or_none()
    if row is None:
        raise RetiredSecretError("secret is retired; restore it before updating")
    return row
