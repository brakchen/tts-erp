"""Cover empty-success observation reads without indexing response payloads.

Revision ID: 0091_ad_observation_index
Revises: 0090_retire_source_prices

Reuse 0051's concurrent-index/autocommit pattern. Endpoint and kind remain
index keys: a generic prepared plan cannot prove a parameterized partial
predicate for either value. Only literal predicates from the reader are partial.
PostgreSQL 18: https://www.postgresql.org/docs/18/sql-createindex.html
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0091_ad_observation_index"
down_revision = "0090_retire_source_prices"
branch_labels = None
depends_on = None

_INDEX_NAME = "plugin.ix_ad_raw_log_empty_observation"
_CREATE_SQL = """
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_ad_raw_log_empty_observation
ON plugin.ad_raw_log (seller_id, endpoint, kind, day)
INCLUDE (advertiser_id, campaign_id)
WHERE empty_table_success IS TRUE AND campaign_id IS NOT NULL
"""
_DROP_SQL = f"DROP INDEX CONCURRENTLY IF EXISTS {_INDEX_NAME}"


def upgrade() -> None:
    context = op.get_context()
    with context.autocommit_block():
        if not context.as_sql:
            valid = (
                op.get_bind()
                .execute(
                    sa.text(
                        "SELECT indisvalid FROM pg_index "
                        "WHERE indexrelid = to_regclass(:index_name)"
                    ),
                    {"index_name": _INDEX_NAME},
                )
                .scalar_one_or_none()
            )
            # A failed concurrent build leaves an INVALID index. IF NOT EXISTS
            # alone would silently retain it on the deployment retry.
            if valid is False:
                op.execute(sa.text(_DROP_SQL))
        op.execute(sa.text(_CREATE_SQL))


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(sa.text(_DROP_SQL))
