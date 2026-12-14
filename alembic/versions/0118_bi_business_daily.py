"""One atomic history of daily operating components per shop."""
from alembic import op

revision = "0118_bi_business_daily"
down_revision = "0117_forecast_intraday"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE analytics.bi_business_history (
            shop_pk bigint PRIMARY KEY,
            calculated_at timestamptz NOT NULL,
            basis text NOT NULL,
            daily jsonb NOT NULL
        )
    """)


def downgrade() -> None:
    op.drop_table("bi_business_history", schema="analytics")
