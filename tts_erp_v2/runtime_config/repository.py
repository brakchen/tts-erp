"""Persistence helpers for versioned runtime configuration."""

from __future__ import annotations

from hashlib import sha256
from typing import Any

from sqlalchemy import select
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


class RetiredSecretError(ValueError):
    """A write attempted to use a secret that was deliberately retired."""


def get_item(session: Session, config_key: str) -> RuntimeConfigItem | None:
    """Load one config row without a lock.

    Concurrent publishes to the same key are serialized by the
    ``uq_runtime_config_revision`` unique constraint instead of a row lock;
    the loser surfaces the conflict as 409 and its caller decides whether to
    retry with a fresh read (re-read, re-validate, re-publish).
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


def publish(
    session: Session,
    *,
    item: RuntimeConfigItem,
    payload: dict[str, Any],
    comment: str | None,
    actor: str,
) -> RuntimeConfigRevision:
    """Insert the next immutable revision for ``item``.

    Version assignment is optimistic: the ``uq_runtime_config_revision``
    unique constraint rejects a duplicate version computed by a concurrent
    publisher, and the API layer retries the whole attempt instead of holding
    a row lock across the request. The secret-reference check keeps its row
    lock because it pairs with secret retirement (see
    ``lock_referenced_secrets``); that cross-row pair cannot be optimistic.
    """
    validate_spu_deterioration_alert_runtime_mutation(item.config_key, payload=payload)
    ensure_secret_references_exist(session, payload)
    next_version = (item.published_version or 0) + 1
    revision = RuntimeConfigRevision(
        config_key=item.config_key,
        version=next_version,
        payload=payload,
        comment=comment,
        created_by=actor,
    )
    session.add(revision)
    item.published_version = next_version
    item.draft_payload = None
    item.draft_version += 1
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
