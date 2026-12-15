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
from tts_erp_v2.db.optimistic import OptimisticConflictError
from tts_erp_v2.proxy.token_service import encrypt
from tts_erp_v2.runtime_config.enum_map import ENUM_MAP_CONFIG_KEY
from tts_erp_v2.runtime_config.validation import (
    ConfigValidationError,
    iter_secret_references,
    validate_runtime_mutation,
)


class RetiredSecretError(ValueError):
    """A write attempted to use a secret that was deliberately retired."""


def get_item(session: Session, config_key: str) -> RuntimeConfigItem | None:
    """Load one config row without a lock.

    Writers must use a conditional database update; a Python-side comparison
    of this observation alone does not protect against concurrent writes.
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


def _update_active_item(
    session: Session,
    *,
    item: RuntimeConfigItem,
    values: dict[str, Any],
    action: str,
) -> None:
    """Write only if the observed draft, publication and active state still hold.

    Reuse the project's conditional-UPDATE optimistic locking pattern. The
    database checks these predicates after any competing writer commits; no
    automatic retry may replace the operator's observed versions.

    SQLAlchemy 2 public UPDATE/RETURNING API (MIT), no additional dependency:
    https://docs.sqlalchemy.org/en/20/tutorial/data_update.html
    """
    changed_key = session.execute(
        update(RuntimeConfigItem)
        .where(
            RuntimeConfigItem.config_key == item.config_key,
            RuntimeConfigItem.draft_version == item.draft_version,
            RuntimeConfigItem.published_version.is_not_distinct_from(
                item.published_version
            ),
            RuntimeConfigItem.retired_at.is_(None),
        )
        .values(**values)
        .returning(RuntimeConfigItem.config_key)
        .execution_options(synchronize_session="fetch")
    ).scalar_one_or_none()
    if changed_key is None:
        raise OptimisticConflictError(
            f"draft version conflict; reload before {action}"
        )


def save_draft(
    session: Session, *, item: RuntimeConfigItem, payload: dict[str, Any]
) -> None:
    """Persist a validated draft without overwriting an intervening writer."""
    validate_runtime_mutation(item.config_key, json_schema=item.json_schema, payload=payload)
    _update_active_item(
        session,
        item=item,
        values={
            "draft_payload": payload,
            "draft_version": RuntimeConfigItem.draft_version + 1,
        },
        action="saving",
    )


def publish(
    session: Session,
    *,
    item: RuntimeConfigItem,
    payload: dict[str, Any],
    comment: str | None,
    actor: str,
) -> RuntimeConfigRevision:
    """Insert the next immutable revision for ``item``.

    A conditional item update rejects any intervening draft save, publication
    or retirement. The immutable revision and pointer update commit together;
    the unique revision constraint remains a final integrity guard. Conflict
    recovery belongs to the caller and never automatically retries old input.
    Secret-reference locks still serialize publication with secret retirement.
    """
    validate_runtime_mutation(item.config_key, json_schema=item.json_schema, payload=payload)
    if item.config_key != ENUM_MAP_CONFIG_KEY:
        ensure_secret_references_exist(session, payload)
    next_version = (item.published_version or 0) + 1
    _update_active_item(
        session,
        item=item,
        values={
            "published_version": next_version,
            "draft_payload": None,
            "draft_version": RuntimeConfigItem.draft_version + 1,
        },
        action="publishing",
    )
    revision = RuntimeConfigRevision(
        config_key=item.config_key,
        version=next_version,
        payload=payload,
        comment=comment,
        created_by=actor,
    )
    from tts_erp_v2.device_agents.policy import invalidate

    invalidate(session, item.config_key)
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
        # Enum values and labels are literal strings, never credential references.
        if item.config_key == ENUM_MAP_CONFIG_KEY:
            continue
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
