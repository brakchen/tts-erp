"""Add the Miaoshou 1688-to-TikTok purchase-order link table."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op  # pyright: ignore[reportAttributeAccessIssue]

revision: str = "0136_tiktok_purchase_order_links"
down_revision: str | Sequence[str] | None = "0135_mcp_sync_jobs_index"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tiktok_purchase_order_links",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), nullable=False),
        sa.Column("credential_id", sa.BigInteger),
        sa.Column("raw_record_id", sa.BigInteger, nullable=False),
        sa.Column("purchase_order_sn", sa.Text, nullable=False),
        sa.Column("platform_order_sn", sa.Text, nullable=False),
        sa.Column("order_pk", sa.BigInteger),
        sa.Column("shop_pk", sa.BigInteger),
        sa.Column("purchase_platform", sa.Text),
        sa.Column("purchase_order_status", sa.Text),
        sa.Column("relate_status", sa.Text),
        sa.Column("shop_name", sa.Text),
        sa.Column("source_purchase_at", sa.TIMESTAMP(timezone=True)),
        sa.Column("source_endpoint", sa.Text),
        sa.Column("payload_hash", sa.Text),
        sa.Column("active", sa.Boolean, server_default=sa.text("true"), nullable=False),
        sa.Column("removed_at", sa.TIMESTAMP(timezone=True)),
        sa.Column(
            "first_seen_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "last_seen_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "synced_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(
            ["credential_id"],
            ["integration.credentials.id"],
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["raw_record_id"],
            ["miaoshou.purchase_order_raw_records.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["order_pk"],
            ["commerce.sales_orders.id"],
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["shop_pk"],
            ["commerce.shops.id"],
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint(
            "purchase_order_sn",
            "platform_order_sn",
            name="uq_miaoshou_tiktok_purchase_order_links_pair",
        ),
        sa.CheckConstraint(
            "length(btrim(purchase_order_sn)) > 0",
            name="ck_miaoshou_tiktok_po_links_purchase_sn_nonempty",
        ),
        sa.CheckConstraint(
            "length(btrim(platform_order_sn)) > 0",
            name="ck_miaoshou_tiktok_po_links_platform_sn_nonempty",
        ),
        schema="miaoshou",
    )
    op.create_index(
        "ix_miaoshou_tiktok_purchase_order_links_platform_order_sn",
        "tiktok_purchase_order_links",
        ["platform_order_sn"],
        schema="miaoshou",
    )
    op.create_index(
        "ix_miaoshou_tiktok_purchase_order_links_raw_record_id",
        "tiktok_purchase_order_links",
        ["raw_record_id"],
        schema="miaoshou",
    )
    op.create_index(
        "ix_miaoshou_tiktok_purchase_order_links_active",
        "tiktok_purchase_order_links",
        ["active"],
        schema="miaoshou",
    )
    op.execute(
        "CREATE OR REPLACE TRIGGER trg_miaoshou_tiktok_purchase_order_links_touch "
        "BEFORE UPDATE ON miaoshou.tiktok_purchase_order_links FOR EACH ROW "
        "EXECUTE FUNCTION public.fn_touch_updated_at()"
    )


def downgrade() -> None:
    op.drop_table("tiktok_purchase_order_links", schema="miaoshou")
