"""Retired ORM mappings must not turn retained history into autogenerate DROP."""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest


def _include_object():
    # env.py connects/runs migrations at import time. Load only its actual pure
    # filter and schema constant, never its configuration or execution path.
    path = Path(__file__).resolve().parents[1] / "alembic" / "env.py"
    tree = ast.parse(path.read_text())
    definitions: list[ast.stmt] = [
        node
        for node in tree.body
        if (
            isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "OWNED_SCHEMAS"
                for target in node.targets
            )
        )
        or (isinstance(node, ast.FunctionDef) and node.name == "include_object")
    ]
    namespace = {}
    # pi-lens-ignore: S102
    exec(  # noqa: S102 -- trusted repository AST; excludes migration bootstrap
        compile(ast.Module(body=definitions, type_ignores=[]), str(path), "exec"),
        namespace,
    )
    return namespace["include_object"]


@pytest.mark.parametrize("name", ["product_cost_snapshots", "product_profit_daily"])
def test_retained_reporting_tables_are_excluded_from_autogenerate_drops(name):
    include_object = _include_object()
    assert (
        include_object(SimpleNamespace(schema="reporting"), name, "table", True, None)
        is False
    )


@pytest.mark.parametrize(
    ("schema", "name", "expected"),
    [
        ("reporting", "shop_fee_rate_estimates", True),
        ("reporting", "focused_spus", True),
        ("procurement", "manual_product_costs", True),
        ("TEST_external_schema", "TEST_unowned", False),
    ],
)
def test_other_table_ownership_is_unchanged(schema, name, expected):
    include_object = _include_object()
    assert (
        include_object(SimpleNamespace(schema=schema), name, "table", True, None)
        is expected
    )
