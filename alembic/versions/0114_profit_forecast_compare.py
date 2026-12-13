"""Compare frozen production and shadow forecasts against current settlements."""

from __future__ import annotations

from alembic import op

revision: str = "0114_profit_forecast_compare"
down_revision: str = "0113_profit_forecast_audit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE VIEW reporting.profit_forecast_comparison_daily AS
        WITH runs AS (
            SELECT b.as_of_date, b.run_id AS baseline_run_id, s.run_id AS shadow_run_id,
                   b.cutoff_at, b.order_count, b.manifest -> 'shop_pks' AS shops,
                   (s.manifest -> 'data_flags') ? 'shadow_backfill' AS is_backfill
              FROM reporting.profit_forecast_runs b
              JOIN reporting.profit_forecast_runs s
                ON s.as_of_date = b.as_of_date AND s.cutoff_at = b.cutoff_at
               AND s.cost_as_of = b.cost_as_of AND s.order_count = b.order_count
               AND s.manifest -> 'shop_pks' = b.manifest -> 'shop_pks'
               AND (s.manifest -> 'data_flags') ? ('baseline:' || b.run_id::text)
             WHERE b.model_version = 'stage-eb-v15' AND b.strategy = 'age_half'
               AND b.valuation_basis = 'as_of'
               AND (b.manifest -> 'data_flags') ? 'production_daily'
               AND s.model_version = 'stage-eb-v16' AND s.strategy = 'fresh_guard'
               AND s.valuation_basis = 'as_of'
               AND (s.manifest -> 'data_flags') ? 'shadow_v16'
               AND b.cutoff_at <= CURRENT_TIMESTAMP
        ), totals AS (
            SELECT r.as_of_date, r.baseline_run_id, r.shadow_run_id, r.is_backfill, d.*
              FROM runs r
              CROSS JOIN LATERAL (
                -- Bound this working set to a single pair. A full join makes
                -- missing, extra or differently classified orders detectable.
                WITH paired AS (
                    SELECT b.order_pk, b.shop_pk, b.bucket, b.signed_age,
                           b.expected_cny AS v15, s.expected_cny AS v16,
                           b.stress_cny AS stress15, s.stress_cny AS stress16,
                           latest.actual
                      FROM (SELECT * FROM reporting.profit_forecast_orders
                             WHERE run_id = r.baseline_run_id) b
                      FULL JOIN (SELECT * FROM reporting.profit_forecast_orders
                                  WHERE run_id = r.shadow_run_id) s
                        USING (order_pk, shop_pk, stage, bucket, signed_age,
                               gmv_cny, cost_cny, fx_vnd_per_cny)
                      LEFT JOIN LATERAL (
                          -- Reopened bills supersede earlier confirmations.
                          -- Match review._explain, including recovered cost.
                          SELECT CASE WHEN o.status = 'confirmed' THEN
                                   o.net_vnd / o.fx_vnd_per_cny
                                   - CASE WHEN o.outcome = 'recovered' THEN 0 ELSE o.cost_cny END
                                 END AS actual
                            FROM reporting.profit_forecast_outcomes o
                           WHERE o.order_pk = b.order_pk AND o.shop_pk = b.shop_pk
                             AND o.observed_at >= r.cutoff_at
                             AND o.observed_at <= CURRENT_TIMESTAMP
                           ORDER BY o.observed_at DESC LIMIT 1
                      ) latest ON true
                )
                SELECT shop.pk::bigint AS shop_pk, sc.scope,
                       count(p.order_pk) AS order_count, count(p.actual) AS confirmed_count,
                       count(p.actual) > 0 AND count(p.actual) = count(p.order_pk) AS complete,
                       coalesce(sum(p.v15), 0) AS v15_expected_cny,
                       coalesce(sum(p.v16), 0) AS v16_expected_cny,
                       coalesce(sum(p.stress15), 0) AS v15_stress_cny,
                       coalesce(sum(p.stress16), 0) AS v16_stress_cny,
                       CASE WHEN count(p.actual) = count(p.order_pk)
                            THEN sum(p.actual) END AS actual_cny,
                       sum(p.actual) AS matched_actual_cny,
                       sum(p.v15) FILTER (WHERE p.actual IS NOT NULL) AS matched_v15_expected_cny,
                       sum(p.v16) FILTER (WHERE p.actual IS NOT NULL) AS matched_v16_expected_cny,
                       sum(p.stress15) FILTER (WHERE p.actual IS NOT NULL) AS matched_v15_stress_cny,
                       sum(p.stress16) FILTER (WHERE p.actual IS NOT NULL) AS matched_v16_stress_cny
                  FROM jsonb_array_elements_text(r.shops) AS shop(pk)
                  CROSS JOIN (VALUES ('whole'), ('signed_all'), ('signed_unbilled'),
                                     ('signed_d14')) AS sc(scope)
                  LEFT JOIN paired p ON p.shop_pk = shop.pk::bigint AND CASE sc.scope
                      WHEN 'whole' THEN true
                      WHEN 'signed_all' THEN p.signed_age >= 0
                      WHEN 'signed_unbilled' THEN p.bucket = 'unbilled' AND p.signed_age >= 0
                      WHEN 'signed_d14' THEN p.bucket = 'unbilled' AND p.signed_age = 14
                  END
                 WHERE (SELECT count(*) = r.order_count AND count(v15) = r.order_count
                               AND count(v16) = r.order_count
                          FROM paired)
                 GROUP BY shop.pk, sc.scope
              ) d
        )
        SELECT totals.*,
               v15_expected_cny - actual_cny AS v15_bias_cny,
               v16_expected_cny - actual_cny AS v16_bias_cny,
               abs(v15_expected_cny - actual_cny) AS v15_abs_error_cny,
               abs(v16_expected_cny - actual_cny) AS v16_abs_error_cny,
               v15_stress_cny - actual_cny AS v15_stress_bias_cny,
               v16_stress_cny - actual_cny AS v16_stress_bias_cny,
               matched_v15_expected_cny - matched_actual_cny AS matched_v15_bias_cny,
               matched_v16_expected_cny - matched_actual_cny AS matched_v16_bias_cny,
               abs(matched_v15_expected_cny - matched_actual_cny) AS matched_v15_abs_error_cny,
               abs(matched_v16_expected_cny - matched_actual_cny) AS matched_v16_abs_error_cny,
               matched_v15_stress_cny - matched_actual_cny AS matched_v15_stress_bias_cny,
               matched_v16_stress_cny - matched_actual_cny AS matched_v16_stress_bias_cny
          FROM totals
    """)
    # Count retrospective runs separately. Mask their actuals and errors only
    # in this summary so the daily rows stay available for reconciliation.
    op.execute("""
        CREATE VIEW reporting.profit_forecast_comparison_summary AS
        WITH samples AS (
            SELECT shop_pk, scope, is_backfill, complete, order_count,
                   CASE WHEN NOT is_backfill THEN actual_cny END AS actual_cny,
                   CASE WHEN NOT is_backfill THEN v15_abs_error_cny END AS v15_abs_error_cny,
                   CASE WHEN NOT is_backfill THEN v16_abs_error_cny END AS v16_abs_error_cny,
                   CASE WHEN NOT is_backfill THEN v15_bias_cny END AS v15_bias_cny,
                   CASE WHEN NOT is_backfill THEN v16_bias_cny END AS v16_bias_cny,
                   CASE WHEN NOT is_backfill THEN v15_stress_bias_cny END AS v15_stress_bias_cny,
                   CASE WHEN NOT is_backfill THEN v16_stress_bias_cny END AS v16_stress_bias_cny
              FROM reporting.profit_forecast_comparison_daily
        )
        SELECT shop_pk, scope,
               count(*) FILTER (WHERE is_backfill) AS backfill_shop_days,
               count(*) FILTER (WHERE NOT is_backfill AND complete) AS complete_shop_days,
               count(*) FILTER (WHERE NOT is_backfill AND NOT complete AND order_count > 0)
                   AS incomplete_shop_days,
               count(*) FILTER (WHERE NOT is_backfill AND order_count = 0) AS empty_shop_days,
               100 * sum(v15_abs_error_cny) / nullif(sum(abs(actual_cny)), 0) AS v15_wape_pct,
               100 * sum(v16_abs_error_cny) / nullif(sum(abs(actual_cny)), 0) AS v16_wape_pct,
               avg(v15_abs_error_cny) AS v15_mae_cny,
               avg(v16_abs_error_cny) AS v16_mae_cny,
               avg(v15_bias_cny) AS v15_bias_cny,
               avg(v16_bias_cny) AS v16_bias_cny,
               count(*) FILTER (WHERE v15_abs_error_cny < v16_abs_error_cny) AS v15_win_shop_days,
               count(*) FILTER (WHERE v16_abs_error_cny < v15_abs_error_cny) AS v16_win_shop_days,
               count(*) FILTER (WHERE v15_abs_error_cny = v16_abs_error_cny) AS tie_shop_days,
               100 * avg((v15_stress_bias_cny <= 0)::integer) AS v15_stress_coverage_pct,
               100 * avg((v16_stress_bias_cny <= 0)::integer) AS v16_stress_coverage_pct
          FROM samples
         GROUP BY GROUPING SETS ((shop_pk, scope), (scope))
    """)


def downgrade() -> None:
    op.execute("DROP VIEW reporting.profit_forecast_comparison_summary")
    op.execute("DROP VIEW reporting.profit_forecast_comparison_daily")
