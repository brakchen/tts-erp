"""Schema contract for ``miaoshou.tiktok_purchase_order_links``.

The table persists the long-lived relationship between a Miaoshou purchase
order (1688 ``purchaseOrderSn``) and TikTok ``platformOrderSn`` values from
``opOrderPackageList``.
"""

from __future__ import annotations

import pytest
from sqlalchemy import Boolean, DateTime, Engine, inspect
from sqlalchemy.engine import Inspector

pytestmark = [pytest.mark.domain_miaoshou, pytest.mark.layer_integration]

SCHEMA = "miaoshou"
TABLE = "tiktok_purchase_order_links"
ORDER_PAIR = {"purchase_order_sn", "platform_order_sn"}


def _require_table(db_engine: Engine) -> Inspector:
    inspector = inspect(db_engine)
    tables = inspector.get_table_names(schema=SCHEMA)
    assert TABLE in tables, f"missing table {SCHEMA}.{TABLE}"
    return inspector


def test_table_exists_in_miaoshou_schema(db_engine: Engine) -> None:
    inspector = inspect(db_engine)
    assert SCHEMA in inspector.get_schema_names()
    assert TABLE in inspector.get_table_names(schema=SCHEMA)


def test_required_columns_exist(db_engine: Engine) -> None:
    inspector = _require_table(db_engine)
    columns = {
        column["name"]: column for column in inspector.get_columns(TABLE, schema=SCHEMA)
    }
    required = {
        "id",
        "credential_id",
        "raw_record_id",
        "purchase_order_sn",
        "platform_order_sn",
        "order_pk",
        "shop_pk",
        "active",
        "removed_at",
        "created_at",
        "updated_at",
    }
    assert required.issubset(columns)
    assert columns["purchase_order_sn"]["nullable"] is False
    assert columns["platform_order_sn"]["nullable"] is False


def test_purchase_and_platform_order_pair_is_globally_unique(db_engine: Engine) -> None:
    inspector = _require_table(db_engine)
    unique_sets: set[frozenset[str]] = set()
    for constraint in inspector.get_unique_constraints(TABLE, schema=SCHEMA):
        unique_sets.add(frozenset(constraint["column_names"]))
    for index in inspector.get_indexes(TABLE, schema=SCHEMA):
        if not index.get("unique"):
            continue
        dialect_options = index.get("dialect_options") or {}
        if dialect_options.get("postgresql_where") is not None:
            continue
        unique_sets.add(frozenset(index["column_names"]))
    assert frozenset(ORDER_PAIR) in unique_sets


def test_foreign_keys_cover_credential_raw_order_and_shop(db_engine: Engine) -> None:
    inspector = _require_table(db_engine)
    by_column = {
        fk["constrained_columns"][0]: (
            fk["referred_schema"],
            fk["referred_table"],
            fk["referred_columns"],
        )
        for fk in inspector.get_foreign_keys(TABLE, schema=SCHEMA)
        if len(fk["constrained_columns"]) == 1
    }
    assert by_column["credential_id"] == ("integration", "credentials", ["id"])
    assert by_column["raw_record_id"] == (
        "miaoshou",
        "purchase_order_raw_records",
        ["id"],
    )
    assert by_column["order_pk"] == ("commerce", "sales_orders", ["id"])
    assert by_column["shop_pk"] == ("commerce", "shops", ["id"])


def test_platform_order_sn_has_reverse_lookup_index(db_engine: Engine) -> None:
    inspector = _require_table(db_engine)
    indexes = inspector.get_indexes(TABLE, schema=SCHEMA)
    assert any(
        index["column_names"] and index["column_names"][0] == "platform_order_sn"
        for index in indexes
    ), "expected an index starting with platform_order_sn for reverse lookups"


def test_raw_record_id_has_lookup_index(db_engine: Engine) -> None:
    inspector = _require_table(db_engine)
    indexes = inspector.get_indexes(TABLE, schema=SCHEMA)
    assert any(
        index["column_names"] and index["column_names"][0] == "raw_record_id"
        for index in indexes
    ), "expected an index starting with raw_record_id for backfill and FK lookups"


def test_active_soft_deactivate_columns(db_engine: Engine) -> None:
    inspector = _require_table(db_engine)
    columns = {
        column["name"]: column for column in inspector.get_columns(TABLE, schema=SCHEMA)
    }
    active = columns["active"]
    assert isinstance(active["type"], Boolean)
    assert active["nullable"] is False
    assert "true" in str(active["default"]).lower()

    removed_at = columns["removed_at"]
    assert isinstance(removed_at["type"], DateTime)
    assert removed_at["nullable"] is True

    for name in ("created_at", "updated_at"):
        column = columns[name]
        assert isinstance(column["type"], DateTime)
        assert column["nullable"] is False
