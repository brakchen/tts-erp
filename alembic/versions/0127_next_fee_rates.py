"""Keep parallel daily rate snapshots independent during cutover."""

from alembic import op

revision = "0127_next_fee_rates"
down_revision = "0126_retire_buy_refunds"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE finance_next.shop_fee_rate_estimates (
            LIKE reporting.shop_fee_rate_estimates INCLUDING ALL,
            FOREIGN KEY (shop_pk) REFERENCES commerce.shops(id) ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE TRIGGER trg_next_shop_fee_rate_estimates_touch
        BEFORE UPDATE ON finance_next.shop_fee_rate_estimates FOR EACH ROW
        EXECUTE FUNCTION public.fn_touch_updated_at()
    """)


def downgrade() -> None:
    op.drop_table("shop_fee_rate_estimates", schema="finance_next")
