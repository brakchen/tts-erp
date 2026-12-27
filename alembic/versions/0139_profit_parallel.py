"""Store daily experiment seals and aggregate reports separately from forecasts."""

from alembic import op

revision = "0139_profit_parallel"
down_revision = "0138_device_routes_no_shop"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE reporting.profit_parallel_days (
            plan_id TEXT NOT NULL,
            snapshot_date DATE NOT NULL,
            seal JSONB NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (plan_id, snapshot_date),
            CONSTRAINT ck_profit_parallel_days_seal CHECK (jsonb_typeof(seal) = 'object')
        )
    """)
    op.execute("""
        CREATE TABLE reporting.profit_parallel_reports (
            plan_id TEXT NOT NULL,
            observed_on DATE NOT NULL,
            observed_at TIMESTAMPTZ NOT NULL,
            report JSONB NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (plan_id, observed_on),
            CONSTRAINT ck_profit_parallel_reports_report CHECK (jsonb_typeof(report) = 'object')
        )
    """)
    for table in ("profit_parallel_days", "profit_parallel_reports"):
        op.execute(
            f"CREATE TRIGGER trg_{table}_touch BEFORE UPDATE ON reporting.{table} "
            "FOR EACH ROW EXECUTE FUNCTION public.fn_touch_updated_at()"
        )


def downgrade() -> None:
    op.drop_table("profit_parallel_reports", schema="reporting")
    op.drop_table("profit_parallel_days", schema="reporting")
