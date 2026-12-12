"""The destructive-migration gate must actually catch an unauthorized drop.

A gate that cannot go red is worse than no gate: it reports "checked"
while the drop walks through. These tests pin both directions — a planted
destructive ``upgrade()`` is found, a ``downgrade()`` that undoes things is
not, and an allowlist entry without an authorization note is rejected.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from check_destructive_migrations import (
    destructive_ops,
    load_allowlist,
    main,
    revision_of,
)


def test_drop_column_in_upgrade_is_reported() -> None:
    source = (
        "revision = \"0114_x\"\n"
        "\n"
        "\n"
        "def upgrade():\n"
        '    op.execute("ALTER TABLE procurement.procurement_accounts "'
        '"DROP COLUMN IF EXISTS source_updated_at")\n'
    )
    found = destructive_ops(source, "planted.py")
    assert [kind for _, kind in found] == ["DROP COLUMN"]


def test_drop_column_in_downgrade_is_not_reported() -> None:
    source = (
        "revision = \"0114_x\"\n"
        "\n"
        "\n"
        "def upgrade():\n"
        '    op.add_column("t", sa.Column("c", sa.Integer))\n'
        "\n"
        "\n"
        "def downgrade():\n"
        '    op.execute("ALTER TABLE t DROP COLUMN c")\n'
    )
    assert destructive_ops(source, "downgrade_only.py") == []


def test_alembic_drop_helpers_are_reported() -> None:
    source = (
        "def upgrade():\n"
        '    op.drop_column("procurement.procurement_accounts", "synced_at")\n'
        '    op.drop_table("procurement.procurement_accounts")\n'
    )
    kinds = sorted({kind for _, kind in destructive_ops(source, "ops.py")})
    assert kinds == ["op.drop_column()", "op.drop_table()"]


def test_delete_and_truncate_are_reported() -> None:
    source = (
        "def upgrade():\n"
        '    op.execute("DELETE FROM security.permissions WHERE code = 1")\n'
        '    op.execute("TRUNCATE integration.raw_records")\n'
    )
    kinds = sorted({kind for _, kind in destructive_ops(source, "data.py")})
    assert kinds == ["DELETE FROM", "TRUNCATE"]


def test_harmless_upgrade_is_not_reported() -> None:
    source = (
        "def upgrade():\n"
        '    op.add_column("t", sa.Column("c", sa.Integer))\n'
        '    op.execute("CREATE INDEX ix_t_c ON t (c)")\n'
    )
    assert destructive_ops(source, "harmless.py") == []


def test_upgrade_docstring_is_not_scanned() -> None:
    source = (
        "def upgrade():\n"
        '    """Replaces the old table; the previous DROP TABLE lives in history."""\n'
        "    return None\n"
    )
    assert destructive_ops(source, "docstring.py") == []


def test_revision_is_read_from_module_level() -> None:
    tree = ast.parse('revision: str = "0114_drop_acct_source_upd"\n')
    assert revision_of(tree) == "0114_drop_acct_source_upd"


def test_allowlist_entry_without_note_is_rejected(tmp_path: Path) -> None:
    allowlist = tmp_path / "allow.txt"
    allowlist.write_text("0114_x\n", encoding="utf-8")
    entries, problems = load_allowlist(allowlist)
    assert entries == {}
    assert len(problems) == 1


def test_allowlist_entry_with_note_is_accepted(tmp_path: Path) -> None:
    allowlist = tmp_path / "allow.txt"
    allowlist.write_text("# header\n0114_x  # 用户 2026-12-13 授权\n", encoding="utf-8")
    entries, problems = load_allowlist(allowlist)
    assert problems == []
    assert entries == {"0114_x": "用户 2026-12-13 授权"}


def test_repository_migrations_are_all_authorized() -> None:
    """The checked-in allowlist must cover every destructive migration on master."""
    assert main([]) == 0
