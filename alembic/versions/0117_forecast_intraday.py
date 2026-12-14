"""Keep close-only validation except for tagged V15 intraday snapshots."""

from alembic import op

revision = "0117_forecast_intraday"
down_revision = "0116_ad_collection_leases"
branch_labels = None
depends_on = None


def _replace(condition: str) -> None:
    op.drop_constraint(
        "ck_pf_run_cutoff", "profit_forecast_runs", schema="reporting", type_="check"
    )
    op.create_check_constraint(
        "ck_pf_run_cutoff", "profit_forecast_runs", condition, schema="reporting"
    )


def upgrade() -> None:
    _replace("""CASE WHEN (manifest->'data_flags') ? 'production_intraday' THEN
            valuation_basis = 'as_of' AND model_version = 'stage-eb-v15'
            AND strategy = 'age_half' AND NOT ((manifest->'data_flags') ? 'production_daily')
            AND cutoff_at > (CAST(as_of_date AS timestamp) AT TIME ZONE 'Asia/Ho_Chi_Minh')
            AND cutoff_at < (CAST(as_of_date + 1 AS timestamp) AT TIME ZONE 'Asia/Ho_Chi_Minh')
            ELSE cutoff_at = (CAST(as_of_date + 1 AS timestamp) AT TIME ZONE 'Asia/Ho_Chi_Minh') END""")


def downgrade() -> None:
    # Refuse rollback if it would invalidate archived observations.
    _replace(
        "cutoff_at = (CAST(as_of_date + 1 AS timestamp) AT TIME ZONE 'Asia/Ho_Chi_Minh')"
    )
