"""Enum import is additive, digest-bound, guarded, and safe to preview."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session

from scripts import oneoff_migrate_enum_map_runtime as script
from tts_erp_v2.db.models.config import (
    EnumMap,
    RuntimeConfigItem,
    RuntimeConfigRevision,
)
from tts_erp_v2.runtime_config.enum_map import ENUM_MAP_CONFIG_KEY, ENUM_MAP_SCHEMA

pytestmark = [pytest.mark.layer_integration]
ENUM_TYPE = "TEST_ENUM_IMPORT"


@pytest.fixture
def enum_import_state(db_engine):
    def clear() -> None:
        with Session(db_engine) as session:
            session.execute(delete(RuntimeConfigRevision).where(RuntimeConfigRevision.config_key == ENUM_MAP_CONFIG_KEY))
            session.execute(delete(RuntimeConfigItem).where(RuntimeConfigItem.config_key == ENUM_MAP_CONFIG_KEY))
            session.execute(delete(EnumMap).where(EnumMap.enum_type == ENUM_TYPE))
            session.commit()

    clear()
    with Session(db_engine) as session:
        session.add_all([
            EnumMap(enum_type=ENUM_TYPE, enum_value="TEST_later", label_zh=" TEST_later ", sort_order=5),
            EnumMap(enum_type=ENUM_TYPE, enum_value="TEST_first", label_zh="TEST_first", sort_order=0),
            EnumMap(enum_type=ENUM_TYPE, enum_value="TEST_tie", label_zh="TEST_tie", sort_order=5),
        ])
        session.commit()
    yield
    clear()


def _apply(session, digest: str):
    return script.migrate(session, apply=True, confirm=True, expected_source_digest=digest, legacy_writers_frozen=True)


def test_import_default_is_dry_run_and_reports_counts_digest_and_freeze(
    db_engine, enum_import_state,
) -> None:
    assert script.parse_args([]).apply is False
    with Session(db_engine) as session:
        report = script.migrate(session)
        source = script.read_source(session, lock_source=False)
        own_entries = [entry for entry in source["entries"] if entry["enumType"] == ENUM_TYPE]
        assert [entry["enumValue"] for entry in own_entries] == ["TEST_first", "TEST_later", "TEST_tie"]
        assert own_entries[1]["labelZh"] == " TEST_later "
        assert report["sourceDigest"] == script.payload_digest(source)
        assert report["entryCount"] == len(source["entries"])
        assert report["candidatePayload"] == source
        expected_projection = {}
        for row in session.scalars(select(EnumMap).order_by(EnumMap.enum_type, EnumMap.sort_order, EnumMap.id)):
            expected_projection.setdefault(row.enum_type, {})[row.enum_value] = row.label_zh
        assert report["compatibilityProjection"] == expected_projection
        assert list(report["compatibilityProjection"]) == list(expected_projection)
        assert list(report["compatibilityProjection"][ENUM_TYPE].items()) == list(expected_projection[ENUM_TYPE].items())
        assert report["outcome"] == "would_publish"
        assert "until" in report["operatorRequirement"] and "deployment" in report["operatorRequirement"]
        assert session.get(RuntimeConfigItem, ENUM_MAP_CONFIG_KEY) is None
        session.commit()
    with Session(db_engine) as session:
        assert session.get(RuntimeConfigItem, ENUM_MAP_CONFIG_KEY) is None


def test_import_publishes_once_keeps_source_and_exact_repeat_is_noop(
    db_engine, enum_import_state,
) -> None:
    with Session(db_engine) as session:
        source = script.read_source(session, lock_source=False)
        before = session.execute(select(EnumMap.id, EnumMap.enum_type, EnumMap.enum_value, EnumMap.label_zh, EnumMap.sort_order).order_by(EnumMap.id)).all()
        digest = script.payload_digest(source)
        report = _apply(session, digest)
        assert report["outcome"] == "published"
        assert "candidatePayload" not in report and "compatibilityProjection" not in report
        session.commit()
    with Session(db_engine) as session:
        item = session.get(RuntimeConfigItem, ENUM_MAP_CONFIG_KEY)
        revision = script.published_revision(session, item)
        assert item.published_version == 1 and item.draft_payload is None
        assert item.json_schema == ENUM_MAP_SCHEMA
        assert revision.payload == source and revision.rollout == []
        assert _apply(session, digest)["outcome"] == "already_published"
        session.commit()
    with Session(db_engine) as session:
        assert len(session.execute(select(RuntimeConfigRevision).where(RuntimeConfigRevision.config_key == ENUM_MAP_CONFIG_KEY)).all()) == 1
        after = session.execute(select(EnumMap.id, EnumMap.enum_type, EnumMap.enum_value, EnumMap.label_zh, EnumMap.sort_order).order_by(EnumMap.id)).all()
        assert after == before


@pytest.mark.parametrize("condition", ["draft", "unpublished", "retired", "different", "schema", "rollout", "missing_revision"])
def test_import_never_overwrites_any_conflicting_target(
    db_engine, enum_import_state, condition: str,
) -> None:
    with Session(db_engine) as session:
        source = script.read_source(session, lock_source=False)
        digest = script.payload_digest(source)
        item = RuntimeConfigItem(
            config_key=ENUM_MAP_CONFIG_KEY, display_name="TEST_existing_import_target",
            json_schema={"type": "object"} if condition == "schema" else deepcopy(ENUM_MAP_SCHEMA),
            draft_version=7,
            draft_payload=deepcopy(source) if condition == "draft" else None,
            published_version=None if condition == "unpublished" else 3,
            retired_at=datetime.now(UTC) if condition == "retired" else None,
        )
        session.add(item)
        session.flush()
        if condition not in {"unpublished", "missing_revision"}:
            session.add(RuntimeConfigRevision(config_key=ENUM_MAP_CONFIG_KEY, version=3, payload={"entries": []} if condition == "different" else deepcopy(source), rollout=[{"TEST_old": True}] if condition == "rollout" else [], created_by="TEST_existing"))
        session.commit()
    for apply in [False, True]:
        with Session(db_engine) as session:
            with pytest.raises(script.MigrationConflict):
                if apply:
                    _apply(session, digest)
                else:
                    script.migrate(session)
            session.rollback()
    with Session(db_engine) as session:
        item = session.get(RuntimeConfigItem, ENUM_MAP_CONFIG_KEY)
        assert item.display_name == "TEST_existing_import_target" and item.draft_version == 7
        assert item.published_version == (None if condition == "unpublished" else 3)


def test_changed_source_digest_refuses_before_creating_target(db_engine, enum_import_state) -> None:
    with Session(db_engine) as session:
        digest = script.migrate(session)["sourceDigest"]
        row = session.execute(select(EnumMap).where(EnumMap.enum_type == ENUM_TYPE, EnumMap.enum_value == "TEST_first")).scalar_one()
        row.label_zh = "TEST_changed_after_preview"
        session.commit()
    with Session(db_engine) as session:
        with pytest.raises(script.OperatorError, match="digest changed"):
            _apply(session, digest)
        assert session.get(RuntimeConfigItem, ENUM_MAP_CONFIG_KEY) is None


def test_apply_source_lock_blocks_legacy_writes_until_transaction_ends(db_engine, enum_import_state) -> None:
    with Session(db_engine) as holder:
        digest = script.migrate(holder)["sourceDigest"]
        _apply(holder, digest)
        with Session(db_engine) as writer:
            writer.execute(text("SET LOCAL lock_timeout = '250ms'"))
            with pytest.raises(OperationalError) as blocked:
                writer.execute(update(EnumMap).where(EnumMap.enum_type == ENUM_TYPE).values(label_zh="TEST_blocked_writer"))
            assert getattr(blocked.value.orig, "sqlstate", None) == "55P03"
            writer.rollback()
        holder.rollback()
    with Session(db_engine) as session:
        assert session.get(RuntimeConfigItem, ENUM_MAP_CONFIG_KEY) is None
        assert all(row.label_zh != "TEST_blocked_writer" for row in session.scalars(select(EnumMap).where(EnumMap.enum_type == ENUM_TYPE)))


def test_invalid_legacy_source_is_never_published(db_engine, enum_import_state) -> None:
    with Session(db_engine) as session:
        row = session.execute(select(EnumMap).where(EnumMap.enum_type == ENUM_TYPE, EnumMap.enum_value == "TEST_first")).scalar_one()
        row.sort_order = -1
        session.commit()
    with Session(db_engine) as session:
        with pytest.raises(script.ConfigValidationError):
            script.migrate(session)
        assert session.get(RuntimeConfigItem, ENUM_MAP_CONFIG_KEY) is None


def test_projection_mismatch_stops_preview_and_apply(db_engine, enum_import_state, monkeypatch) -> None:
    monkeypatch.setattr(script, "project_enum_map", lambda _: {})
    with Session(db_engine) as session:
        with pytest.raises(script.OperatorError, match="projection differs"):
            script.migrate(session)
        assert session.get(RuntimeConfigItem, ENUM_MAP_CONFIG_KEY) is None


@pytest.mark.parametrize("overrides", [{"confirm": False}, {"legacy_writers_frozen": False}, {"expected_source_digest": None}, {"expected_source_digest": "TEST_bad"}])
def test_incomplete_apply_authorization_refuses_before_database_access(overrides) -> None:
    class NoDatabase:
        def __getattr__(self, name):
            raise AssertionError(f"TEST unexpected database access: {name}")

    options = {"apply": True, "confirm": True, "expected_source_digest": "a" * 64, "legacy_writers_frozen": True, **overrides}
    with pytest.raises(script.OperatorError):
        script.migrate(NoDatabase(), **options)


def test_production_apply_uses_shared_guard_before_any_database_access(monkeypatch) -> None:
    from tts_erp_v2.api import deps

    # Denial only: never establish a real production connection or allow override.
    monkeypatch.setattr(deps, "is_prod_shaped_db", lambda: True)
    monkeypatch.delenv("ALLOW_PROD_DESTRUCTIVE", raising=False)
    with pytest.raises(SystemExit) as caught:
        _apply(None, "a" * 64)
    assert caught.value.code == 2


def test_production_cli_requires_a_human_terminal_after_guard(monkeypatch) -> None:
    monkeypatch.setenv("TTS_ERP_DB_URL", "postgresql://TEST_user:TEST_password@TEST_host/tts_erp")
    monkeypatch.setattr(script, "require_destructive_script_guard", lambda **_: None)
    monkeypatch.setattr(script, "is_prod_shaped_db", lambda: True)
    monkeypatch.setattr(script.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    monkeypatch.setattr(script, "create_engine", lambda *_args, **_kwargs: pytest.fail("TEST no database before human confirmation"))
    args = script.parse_args(["--apply", "--confirm", "--legacy-writers-frozen", "--expected-source-digest", "a" * 64])
    with pytest.raises(script.OperatorError, match="human"):
        script.run(args)


@pytest.mark.parametrize("database", ["tts%5Ferp", "tts_erp%5Fprod", "tts%5ferp%5fprod%5fTEST", "%74ts_erp"])
@pytest.mark.parametrize("scheme", ["postgresql", "postgresql+psycopg"])
def test_encoded_production_path_refuses_before_guard_prompt_or_engine(
    monkeypatch, database: str, scheme: str,
) -> None:
    monkeypatch.setenv("TTS_ERP_DB_URL", f"{scheme}://TEST_user:TEST_password@TEST_host/{database}")
    monkeypatch.setattr(script, "require_destructive_script_guard", lambda **_: pytest.fail("TEST URL must be rejected before guard"))
    monkeypatch.setattr(script, "is_prod_shaped_db", lambda: pytest.fail("TEST URL must be rejected before prompt classification"))
    monkeypatch.setattr(script, "create_engine", lambda *_args, **_kwargs: pytest.fail("TEST no database for encoded production identity"))
    args = script.parse_args(["--apply", "--confirm", "--legacy-writers-frozen", "--expected-source-digest", "a" * 64])
    with pytest.raises(script.OperatorError, match="noncanonical"):
        script.run(args)
    # Importing the helper must not bypass this same raw/effective identity gate.
    with pytest.raises(script.OperatorError, match="noncanonical"):
        _apply(None, "a" * 64)


@pytest.mark.parametrize("database", ["TEST_canonical", "tts_erp_test_TEST_canonical", "tts_erp", "tts_erp_prod", "tts_erp_prod_TEST_canonical"])
@pytest.mark.parametrize("scheme", ["postgresql", "postgresql+psycopg"])
def test_canonical_database_url_keeps_effective_and_guard_identity_aligned(
    monkeypatch, database: str, scheme: str,
) -> None:
    from tts_erp_v2.db_safety import is_prod_shaped_db

    monkeypatch.setenv("TTS_ERP_DB_URL", f"{scheme}://TEST_user:TEST_password@TEST_host/{database}?sslmode=require")
    monkeypatch.setattr(script, "create_engine", lambda *_args, **_kwargs: pytest.fail("TEST URL inspection must never connect"))
    url = script.configured_db_url()
    assert url.database == database and url.drivername == "postgresql+psycopg"
    assert is_prod_shaped_db() is (database in {"tts_erp", "tts_erp_prod"} or database.startswith("tts_erp_prod_"))


@pytest.mark.parametrize("query", ["dbname=tts_erp", "service=TEST_service", "options=-crole%3DTEST_role", "host=TEST_other"])
def test_url_connection_identity_overrides_remain_rejected(monkeypatch, query: str) -> None:
    monkeypatch.setenv("TTS_ERP_DB_URL", f"postgresql://TEST_user:TEST_password@TEST_host/TEST_db?{query}")
    monkeypatch.setattr(script, "create_engine", lambda *_args, **_kwargs: pytest.fail("TEST override URL must never connect"))
    with pytest.raises(script.OperatorError, match="unsupported connection overrides"):
        script.configured_db_url()


def test_cli_does_not_print_secret_urls_from_driver_errors(monkeypatch, capsys) -> None:
    def failed(_):
        raise SQLAlchemyError("postgresql://TEST_user:TEST_secret@TEST_host/TEST_db")

    monkeypatch.setattr(script, "run", failed)
    assert script.main([]) == 2
    output = capsys.readouterr()
    assert output.err == "Database operation failed or result was not confirmed. Verify the target before retrying.\n"
    assert "TEST_secret" not in output.err and "postgresql" not in output.err
