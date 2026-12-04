"""Human-operated, additive import of legacy enum rows into one runtime key.

Default is a read-only dry run. Freeze legacy writers before the final preview
and keep them frozen through application deployment. The transaction's source
table lock only protects the import itself; it cannot stop writers after commit.
No legacy row, schema, draft, or existing publication is overwritten.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import NoResultFound, SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from tts_erp_v2.api.deps import require_destructive_script_guard
from tts_erp_v2.db.models.config import EnumMap, RuntimeConfigItem
from tts_erp_v2.db_safety import is_prod_shaped_db
from tts_erp_v2.runtime_config.enum_map import (
    ENUM_MAP_CONFIG_KEY,
    ENUM_MAP_SCHEMA,
    project_enum_map,
    validate_enum_map_payload,
    validate_enum_map_runtime,
    validate_enum_map_schema,
)
from tts_erp_v2.runtime_config.repository import publish, published_revision
from tts_erp_v2.runtime_config.validation import ConfigValidationError
from tts_erp_v2.runtime_config.workflow import json_values_equal

FREEZE_REQUIREMENT = (
    "Freeze all legacy enum-map writers before the final dry run; keep them "
    "frozen until the runtime-config application deployment is complete. "
    "The source lock ends at transaction completion."
)


class OperatorError(ValueError):
    """A controlled, credential-free operator error."""


class MigrationConflict(OperatorError):
    """The target exists but is not the exact completed import."""


def configured_db_url() -> URL:
    """Keep the shared raw-URL guard and SQLAlchemy on the same DB identity."""
    raw_url = os.environ.get("TTS_ERP_DB_URL", "").strip()
    if not raw_url:
        raise OperatorError("TTS_ERP_DB_URL is required; no implicit database is allowed.")
    try:
        url = make_url(raw_url)
        allowed_query = {"sslmode", "sslrootcert", "sslcert", "sslkey", "connect_timeout"}
        if (url.drivername not in {"postgresql", "postgresql+psycopg"}
                or not url.database or set(url.query) - allowed_query
                or urlsplit(raw_url).path != "/" + url.database):
            # make_url decodes escaped database names; the shared classifier
            # intentionally classifies the raw path. Reject alternate spellings
            # before any guard, prompt, engine creation, or database operation.
            raise ValueError
        return url.set(drivername="postgresql+psycopg")
    except (ValueError, SQLAlchemyError):
        raise OperatorError("Database URL is invalid, noncanonical, or has unsupported connection overrides.") from None


def payload_digest(payload: dict[str, Any]) -> str:
    serialized = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return sha256(serialized.encode("utf-8")).hexdigest()


def check_apply_options(
    *, apply: bool, confirm: bool, expected_source_digest: str | None,
    legacy_writers_frozen: bool,
) -> None:
    if not apply:
        return
    if not confirm or not legacy_writers_frozen:
        raise OperatorError("Apply requires --confirm and --legacy-writers-frozen. " + FREEZE_REQUIREMENT)
    if not expected_source_digest or not re.fullmatch(r"[0-9a-f]{64}", expected_source_digest):
        raise OperatorError("Apply requires --expected-source-digest from the final dry run.")


def read_source(session: Session, *, lock_source: bool) -> dict[str, Any]:
    if lock_source:
        # SHARE blocks INSERT/UPDATE/DELETE while retaining read availability.
        # Static schema/table identifier; no operator input is interpolated.
        session.execute(text("LOCK TABLE config.enum_map IN SHARE MODE"))
    rows = session.execute(
        select(EnumMap).order_by(EnumMap.enum_type, EnumMap.sort_order, EnumMap.id)
    ).scalars().all()
    payload = {
        "entries": [
            {
                "enumType": row.enum_type,
                "enumValue": row.enum_value,
                "labelZh": row.label_zh,
                "sortOrder": row.sort_order,
            }
            for row in rows
        ]
    }
    validate_enum_map_payload(payload)
    # Independently reconstruct the old endpoint's ordered grouped mapping
    # directly from source facts. This must match the validated runtime reader
    # before an operator previews or publishes anything.
    source_projection: dict[str, dict[str, str]] = {}
    for row in rows:
        source_projection.setdefault(row.enum_type, {})[row.enum_value] = row.label_zh
    projection = project_enum_map(payload)
    if list(projection) != list(source_projection) or any(
        list(projection[category].items()) != list(values.items())
        for category, values in source_projection.items()
    ):
        raise OperatorError("Candidate compatibility projection differs from the ordered legacy source.")
    fields = ("enumType", "enumValue", "labelZh", "sortOrder")
    source_facts = [(row.enum_type, row.enum_value, row.label_zh, row.sort_order) for row in rows]
    candidate_facts = [tuple(entry[field] for field in fields) for entry in payload["entries"]]
    if candidate_facts != source_facts:
        raise OperatorError("Candidate fields or ordering differ from the legacy source.")
    return payload


def migrate(
    session: Session,
    *,
    apply: bool = False,
    confirm: bool = False,
    expected_source_digest: str | None = None,
    legacy_writers_frozen: bool = False,
) -> dict[str, Any]:
    """Inspect/import in the caller's transaction; never commit or retry here."""
    check_apply_options(
        apply=apply, confirm=confirm, expected_source_digest=expected_source_digest,
        legacy_writers_frozen=legacy_writers_frozen,
    )
    configured_db_url()
    require_destructive_script_guard(
        script_name="oneoff_migrate_enum_map_runtime", confirmation=confirm,
        dangerous=apply,
    )
    payload = read_source(session, lock_source=apply)
    digest = payload_digest(payload)
    if apply and digest != expected_source_digest:
        raise OperatorError("Source digest changed; stop, verify the writer freeze and repeat the dry run.")
    statement = select(RuntimeConfigItem).where(RuntimeConfigItem.config_key == ENUM_MAP_CONFIG_KEY)
    if apply:
        statement = statement.with_for_update()
    item = session.execute(statement).scalar_one_or_none()
    outcome = "would_publish"
    if item is not None:
        if item.retired_at is not None or item.draft_payload is not None or item.published_version is None:
            raise MigrationConflict("Target is retired, has a draft, or is unpublished; no overwrite is permitted.")
        try:
            validate_enum_map_schema(item.json_schema)
            revision = published_revision(session, item)
            assert revision is not None
            validate_enum_map_runtime(
                item.config_key, payload=revision.payload, rollout=revision.rollout
            )
        except (ConfigValidationError, NoResultFound) as exc:
            raise MigrationConflict("Target publication is invalid; no overwrite is permitted.") from exc
        if not json_values_equal(revision.payload, payload):
            raise MigrationConflict("Target differs from the source; no overwrite is permitted.")
        outcome = "already_published"
    elif apply:
        item = RuntimeConfigItem(
            config_key=ENUM_MAP_CONFIG_KEY, display_name="枚举映射",
            json_schema=deepcopy(ENUM_MAP_SCHEMA), draft_payload=None, draft_version=0,
        )
        session.add(item)
        session.flush()
        publish(
            session, item=item, payload=payload,
            comment=f"Legacy enum-map import; source sha256={digest}",
            actor="oneoff_migrate_enum_map_runtime",
        )
        outcome = "published"
    report: dict[str, Any] = {
        "configKey": ENUM_MAP_CONFIG_KEY,
        "mode": "apply" if apply else "dry_run",
        "outcome": outcome,
        "entryCount": len(payload["entries"]),
        "categoryCount": len({entry["enumType"] for entry in payload["entries"]}),
        "sourceDigest": digest,
        "operatorRequirement": FREEZE_REQUIREMENT,
    }
    if not apply:
        report["candidatePayload"] = payload
        report["compatibilityProjection"] = project_enum_map(payload)
    return report


def run(args: argparse.Namespace) -> dict[str, Any]:
    check_apply_options(
        apply=args.apply, confirm=args.confirm,
        expected_source_digest=args.expected_source_digest,
        legacy_writers_frozen=args.legacy_writers_frozen,
    )
    url = configured_db_url()
    # The shared guard runs before connection creation as well as at the import
    # boundary. Operators must supply their own authorized production override.
    require_destructive_script_guard(
        script_name="oneoff_migrate_enum_map_runtime", confirmation=args.confirm,
        dangerous=args.apply,
    )
    if args.apply and is_prod_shaped_db():
        expected = f"{ENUM_MAP_CONFIG_KEY} {args.expected_source_digest}"
        if not sys.stdin.isatty() or input(f"Human production apply: type {expected}: ") != expected:
            raise OperatorError("Production apply requires interactive human confirmation.")
    engine = create_engine(url, poolclass=NullPool, hide_parameters=True)
    try:
        with Session(engine) as session, session.begin():
            if not args.apply:
                session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            session.execute(text("SET LOCAL statement_timeout = '30s'"))
            session.execute(text("SET LOCAL lock_timeout = '10s'"))
            if session.execute(text("SELECT current_database()")).scalar_one() != url.database:
                raise OperatorError("Connected database identity differs from the explicit URL.")
            return migrate(
                session, apply=args.apply, confirm=args.confirm,
                expected_source_digest=args.expected_source_digest,
                legacy_writers_frozen=args.legacy_writers_frozen,
            )
    finally:
        engine.dispose()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--dry-run", action="store_true", help="Read-only preview (default)")
    parser.add_argument("--confirm", action="store_true", help="Explicitly confirm the additive import")
    parser.add_argument("--expected-source-digest")
    parser.add_argument("--legacy-writers-frozen", action="store_true", help=FREEZE_REQUIREMENT)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    try:
        report = run(parse_args(argv))
    except (OperatorError, ConfigValidationError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except SQLAlchemyError:
        # Driver exceptions may include connection URLs/SQL parameter values.
        print("Database operation failed or result was not confirmed. Verify the target before retrying.", file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
