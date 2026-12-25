"""Add the MCP sync-job filter and cursor pagination index."""

from __future__ import annotations

from sqlalchemy import text

from alembic import op  # pyright: ignore[reportAttributeAccessIssue]

revision = "0135_mcp_sync_jobs_index"
down_revision = "0134_drop_enum_map"
branch_labels = None
depends_on = None

_INDEX_NAME = "integration.ix_sync_jobs_name_status_started_id"
_VALIDITY_SQL = (
    "SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:index_name)"
)


def upgrade() -> None:
    ctx = op.get_context()
    with ctx.autocommit_block():
        if not ctx.as_sql:
            valid = (
                op.get_bind()
                .execute(text(_VALIDITY_SQL), {"index_name": _INDEX_NAME})
                .scalar_one_or_none()
            )
            if valid is False:
                op.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {_INDEX_NAME}"))
        op.execute(
            text(
                "CREATE INDEX CONCURRENTLY IF NOT EXISTS "
                "ix_sync_jobs_name_status_started_id "
                "ON integration.sync_jobs "
                "(job_name, status, started_at DESC, id DESC)"
            )
        )


def downgrade() -> None:
    ctx = op.get_context()
    with ctx.autocommit_block():
        op.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {_INDEX_NAME}"))
