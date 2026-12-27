"""Check the migrated experiment tables against Alembic's ORM metadata."""

import pytest
from sqlalchemy import inspect

from tts_erp_v2.db.models import load_all_metadata

pytestmark = [pytest.mark.domain_finance, pytest.mark.layer_integration]


@pytest.mark.parametrize(
    ("table", "day", "payload"),
    [
        ("profit_parallel_days", "snapshot_date", "seal"),
        ("profit_parallel_reports", "observed_on", "report"),
    ],
)
def test_parallel_storage(db_engine, table, day, payload):
    inspector = inspect(db_engine)
    model = load_all_metadata().tables[f"reporting.{table}"]
    primary = inspector.get_pk_constraint(table, schema="reporting")
    expected_key = ["plan_id", day]
    assert primary["constrained_columns"] == expected_key
    assert model.primary_key.columns.keys() == expected_key
    columns = inspector.get_columns(table, schema="reporting")
    assert {col["name"] for col in columns} == set(model.columns.keys())
    for column in columns:
        mapped = model.columns[column["name"]]
        assert column["nullable"] is mapped.nullable is False
        assert column["type"].compile(db_engine.dialect) == mapped.type.compile(
            db_engine.dialect
        )
    checks = inspector.get_check_constraints(table, schema="reporting")
    assert f"ck_{table}_{payload}" in {constraint["name"] for constraint in checks}
