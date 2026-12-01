"""Add cold-archive pointer columns; make remaining raw payloads nullable.

down_revision is the short-id 0087 from origin/feat/ad-raw-log-empty-table-success
(``0087_ad_raw_empty_success``, 25 chars, fits alembic_version.version_num).
This branch does not copy that migration; merge 0087 to master first.

Pointer columns: cold_object_key, cold_etag, cold_bytes, cold_uploaded_at
on integration.raw_records, plugin.ad_raw_log, plugin.intercepted_requests,
miaoshou.package_raw_records, and miaoshou.purchase_order_raw_records.

payload on raw_records and the two miaoshou raw tables becomes nullable so
a later, default-off purge step can NULL hot bodies after checksum verification.
ad_raw_log / intercepted_requests large JSONB columns are already nullable.

downgrade() restores payload to NOT NULL. Once a later, default-off purge
has NULLed any hot payloads, downgrade is no longer possible.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0088_raw_cold_archive_ptr"
down_revision = "0087_ad_raw_empty_success"
branch_labels = None
depends_on = None

assert len(revision) < 32
assert len(down_revision) < 32

TABLES = (
    ("integration", "raw_records"),
    ("plugin", "ad_raw_log"),
    ("plugin", "intercepted_requests"),
    ("miaoshou", "package_raw_records"),
    ("miaoshou", "purchase_order_raw_records"),
)

PAYLOAD_NULLABLE = (
    ("integration", "raw_records", "payload"),
    ("miaoshou", "package_raw_records", "payload"),
    ("miaoshou", "purchase_order_raw_records", "payload"),
)


def upgrade() -> None:
    for schema, table in TABLES:
        op.add_column(table, sa.Column("cold_object_key", sa.Text(), nullable=True), schema=schema)
        op.add_column(table, sa.Column("cold_etag", sa.Text(), nullable=True), schema=schema)
        op.add_column(table, sa.Column("cold_bytes", sa.BigInteger(), nullable=True), schema=schema)
        op.add_column(
            table,
            sa.Column("cold_uploaded_at", sa.DateTime(timezone=True), nullable=True),
            schema=schema,
        )
    for schema, table, column in PAYLOAD_NULLABLE:
        op.alter_column(
            table,
            column,
            existing_type=postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
            schema=schema,
        )


def downgrade() -> None:
    for schema, table, column in PAYLOAD_NULLABLE:
        op.alter_column(
            table,
            column,
            existing_type=postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            schema=schema,
        )
    for schema, table in TABLES:
        op.drop_column(table, "cold_uploaded_at", schema=schema)
        op.drop_column(table, "cold_bytes", schema=schema)
        op.drop_column(table, "cold_etag", schema=schema)
        op.drop_column(table, "cold_object_key", schema=schema)
