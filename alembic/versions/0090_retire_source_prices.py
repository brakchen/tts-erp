"""Remove retired procurement listing-price columns, preserving shared rows.

Only three nullable derived fields are removed. Original API payloads, execution
history, product identities and maintained/verified purchase prices are kept.
The standard destructive-operation guard is enforced by alembic/env.py.

Deploy API and Sync Worker code without the retired readers/writers before
applying this revision. Never run an older worker against the migrated schema.
Downgrade restores empty columns only; restoring values requires a backup.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0090_retire_source_prices"
down_revision = "0089_buy_assistant_suppliers"
branch_labels = None
depends_on = None

COLUMNS = ("source_unit_cost", "source_min_unit_cost", "source_max_unit_cost")


def upgrade() -> None:
    for column in COLUMNS:
        op.drop_column("procurement_products", column, schema="procurement")


def downgrade() -> None:
    # Recreating nullable structure cannot recover values discarded by upgrade.
    for column in COLUMNS:
        op.add_column(
            "procurement_products", sa.Column(column, sa.Numeric(20, 4), nullable=True),
            schema="procurement",
        )
