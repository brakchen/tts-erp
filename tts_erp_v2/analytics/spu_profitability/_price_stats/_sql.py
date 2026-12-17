"""价格统计的 SQL 片段与存量探测语句。"""


from __future__ import annotations



from sqlalchemy import text



# ─── SQL ─────────────────────────────────────────────────────────────

# Canonical observation selection plus the mutually-exclusive population
# classification (docs/design/spu-price-statistics.md §2.2/§4.2).  The prefix is
# shared by both aggregates below. Restrict observation keys before ranking,
# but retain every version of each selected line, including missing prices.
_POPULATION_CTE = """
WITH selected_lines AS (
    SELECT o.shop_pk,
           l.spu_pk,
           l.order_pk,
           l.external_line_id,
           o.status AS order_status
    FROM commerce.sales_order_lines AS l
    JOIN commerce.sales_orders AS o ON o.id = l.order_pk
    WHERE o.shop_pk = CAST(:shop_pk AS bigint)
      AND l.spu_pk = ANY(CAST(:selected_pks AS bigint[]))
      AND (CAST(:ws AS timestamptz) IS NULL
           OR coalesce(o.order_time, o.paid_at) >= CAST(:ws AS timestamptz))
      AND (CAST(:we AS timestamptz) IS NULL
           OR coalesce(o.order_time, o.paid_at) < CAST(:we AS timestamptz))
),
ranked_price_observations AS (
    SELECT p.id,
           p.order_pk,
           p.external_line_id,
           p.effective_quantity,
           p.original_price_native,
           p.paid_price_native,
           p.currency,
           p.original_price_status,
           p.paid_price_status,
           p.gift_status,
           p.quantity_status,
           row_number() OVER (
               PARTITION BY p.shop_pk, p.order_pk, p.external_line_id
               ORDER BY p.source_order_version_at DESC NULLS LAST,
                        p.source_captured_at DESC,
                        p.semantic_observation_hash ASC
           ) AS canonical_rank
    FROM commerce.sales_order_line_price_observations AS p
    JOIN selected_lines AS s
      ON p.shop_pk = s.shop_pk
     AND p.order_pk = s.order_pk
     AND p.external_line_id = s.external_line_id
    WHERE p.shop_pk = CAST(:shop_pk AS bigint)
),
-- Rank the selected history once, even when an underestimated population
-- makes the outer join choose nested-loop rescans.
canonical_price_observations AS MATERIALIZED (
    SELECT * FROM ranked_price_observations WHERE canonical_rank = 1
),
population_lines AS MATERIALIZED (
    SELECT s.spu_pk,
           p.id AS observation_id,
           p.original_price_native,
           p.paid_price_native,
           p.original_price_status,
           p.paid_price_status,
           p.currency,
           CASE
               WHEN p.id IS NULL THEN 'MISSING_OBSERVATION'
               WHEN p.quantity_status NOT IN ('OBSERVED', 'DEFAULT_ONE_PER_LINE')
                 OR p.effective_quantity IS NULL
                 OR p.effective_quantity <= 0
                 OR p.effective_quantity <> trunc(p.effective_quantity)
                 THEN 'INVALID_QUANTITY'
               WHEN s.order_status IS NULL THEN 'UNKNOWN_STATUS'
               WHEN s.order_status = 'CANCELLED' THEN 'EXCLUDED_CANCELLED'
               WHEN s.order_status = 'ON_HOLD' THEN 'EXCLUDED_ON_HOLD'
               WHEN s.order_status = 'UNPAID' THEN 'EXCLUDED_UNPAID'
               WHEN s.order_status <> ALL(CAST(:paid_statuses AS text[]))
                 THEN 'UNKNOWN_STATUS'
               WHEN p.gift_status IS NULL OR p.gift_status = 'UNKNOWN'
                 THEN 'UNKNOWN_GIFT'
               WHEN p.gift_status = 'GIFT' THEN 'EXCLUDED_GIFT'
               ELSE 'ELIGIBLE'
           END AS exclusion_reason,
           CASE
               WHEN p.quantity_status IN ('OBSERVED', 'DEFAULT_ONE_PER_LINE')
                AND p.effective_quantity IS NOT NULL
                AND p.effective_quantity > 0
                AND p.effective_quantity = trunc(p.effective_quantity)
               THEN p.effective_quantity::bigint
           END AS known_valid_quantity
    FROM selected_lines AS s
    LEFT JOIN canonical_price_observations AS p
      ON p.order_pk = s.order_pk
     AND p.external_line_id = s.external_line_id
)
"""


# ``GROUPING SETS`` emits one row per SPU plus one all-scope row (``spu_pk``
# NULL), so totals re-aggregate the same raw population relation instead of
# copying a per-SPU counter.
# pi-lens-ignore: python-sql-injection
_COVERAGE_SELECT = """
SELECT spu_pk,
       count(*)::int AS selected_line_count,
       count(*) FILTER (WHERE exclusion_reason = 'ELIGIBLE')::int
           AS eligible_line_count,
       count(*) FILTER (WHERE exclusion_reason = 'EXCLUDED_UNPAID')::int
           AS excluded_unpaid_line_count,
       count(*) FILTER (WHERE exclusion_reason = 'EXCLUDED_ON_HOLD')::int
           AS excluded_on_hold_line_count,
       count(*) FILTER (WHERE exclusion_reason = 'EXCLUDED_CANCELLED')::int
           AS excluded_cancelled_line_count,
       count(*) FILTER (WHERE exclusion_reason = 'EXCLUDED_GIFT')::int
           AS excluded_gift_line_count,
       count(*) FILTER (WHERE exclusion_reason = 'UNKNOWN_GIFT')::int
           AS unknown_gift_line_count,
       count(*) FILTER (WHERE exclusion_reason = 'UNKNOWN_STATUS')::int
           AS unknown_status_line_count,
       count(*) FILTER (WHERE exclusion_reason = 'INVALID_QUANTITY')::int
           AS invalid_quantity_line_count,
       count(*) FILTER (WHERE exclusion_reason = 'MISSING_OBSERVATION')::int
           AS missing_observation_line_count,
       coalesce(sum(known_valid_quantity)
           FILTER (WHERE exclusion_reason = 'ELIGIBLE'), 0)::bigint
           AS eligible_quantity,
       coalesce(sum(known_valid_quantity)
           FILTER (WHERE exclusion_reason = 'EXCLUDED_UNPAID'), 0)::bigint
           AS excluded_unpaid_quantity,
       coalesce(sum(known_valid_quantity)
           FILTER (WHERE exclusion_reason = 'EXCLUDED_ON_HOLD'), 0)::bigint
           AS excluded_on_hold_quantity,
       coalesce(sum(known_valid_quantity)
           FILTER (WHERE exclusion_reason = 'EXCLUDED_CANCELLED'), 0)::bigint
           AS excluded_cancelled_quantity,
       coalesce(sum(known_valid_quantity)
           FILTER (WHERE exclusion_reason = 'EXCLUDED_GIFT'), 0)::bigint
           AS excluded_gift_quantity,
       coalesce(sum(known_valid_quantity)
           FILTER (WHERE exclusion_reason = 'UNKNOWN_GIFT'), 0)::bigint
           AS unknown_gift_quantity,
       coalesce(sum(known_valid_quantity)
           FILTER (WHERE exclusion_reason = 'UNKNOWN_STATUS'), 0)::bigint
           AS unknown_status_quantity,
       coalesce(sum(known_valid_quantity)
           FILTER (WHERE exclusion_reason NOT IN
                   ('ELIGIBLE', 'INVALID_QUANTITY', 'MISSING_OBSERVATION')), 0
           )::bigint AS excluded_valid_quantity,
       coalesce(sum(known_valid_quantity)
           FILTER (WHERE exclusion_reason = 'ELIGIBLE'
                   AND (original_price_status = 'OBSERVED'
                        OR paid_price_status = 'OBSERVED')
                   AND (currency IS NULL OR btrim(currency) = '')), 0
           )::bigint AS missing_currency_quantity
FROM population_lines
GROUP BY GROUPING SETS ((spu_pk), ())
"""


# Identical price buckets are merged in SQL (no per-unit row explosion); the
# weighted mean/median then run in the approved Decimal kernel.
# pi-lens-ignore: python-sql-injection
_BUCKET_SELECT = """
SELECT spu_pk,
       metric,
       klass,
       native_price,
       currency,
       sum(known_valid_quantity)::bigint AS quantity,
       count(*)::int AS line_count
FROM (
    SELECT spu_pk,
           metric,
           native_price,
           currency,
           known_valid_quantity,
           CASE
               WHEN field_status = 'OBSERVED'
                AND native_price IS NOT NULL
                AND currency IS NOT NULL AND btrim(currency) <> ''
                 THEN 'OBSERVED'
               WHEN field_status = 'OBSERVED' AND native_price IS NULL
                 THEN 'INVALID'
               WHEN field_status = 'OBSERVED' THEN 'INVALID_CURRENCY'
               WHEN field_status IN ('MISSING', 'NULL') THEN 'MISSING'
               ELSE 'INVALID'
           END AS klass
    FROM (
        SELECT spu_pk,
               'original'::text AS metric,
               original_price_status AS field_status,
               original_price_native AS native_price,
               currency,
               known_valid_quantity
        FROM population_lines
        WHERE exclusion_reason = 'ELIGIBLE'
        UNION ALL
        SELECT spu_pk,
               'paid'::text AS metric,
               paid_price_status AS field_status,
               paid_price_native AS native_price,
               currency,
               known_valid_quantity
        FROM population_lines
        WHERE exclusion_reason = 'ELIGIBLE'
    ) AS metric_fields
) AS classified
GROUP BY GROUPING SETS (
    (spu_pk, metric, klass, native_price, currency),
    (metric, klass, native_price, currency)
)
"""


# Table-existence probe for the price observation relation.  ``to_regclass``
# returns NULL instead of raising, and the caller's read is a real transaction
# (``consistent_read_snapshot``), so a missing relation must never be probed with
# try/except: a failed statement would poison the whole snapshot.  Same
# convention as ``_sql._SQL_SHOP_FEE_TABLE_EXISTS``.
_SQL_PRICE_OBSERVATION_TABLE_EXISTS = text(
    "SELECT to_regclass('commerce.sales_order_line_price_observations') IS NOT NULL"
)


# Keep both original aggregates over one bounded, materialized population.
# UNION ALL preserves numeric/Decimal prices and the empty coverage total row.
# pi-lens-ignore: python-sql-injection
_SQL_PRICE_STATS = text(
    _POPULATION_CTE
    + ", coverage AS ("
    + _COVERAGE_SELECT
    + "), buckets AS ("
    + _BUCKET_SELECT
    + ")"
    + """
SELECT 'coverage'::text AS row_kind, spu_pk,
       selected_line_count,
       eligible_line_count,
       excluded_unpaid_line_count,
       excluded_on_hold_line_count,
       excluded_cancelled_line_count,
       excluded_gift_line_count,
       unknown_gift_line_count,
       unknown_status_line_count,
       invalid_quantity_line_count,
       missing_observation_line_count,
       eligible_quantity,
       excluded_unpaid_quantity,
       excluded_on_hold_quantity,
       excluded_cancelled_quantity,
       excluded_gift_quantity,
       unknown_gift_quantity,
       unknown_status_quantity,
       excluded_valid_quantity,
       missing_currency_quantity,
       NULL::text AS metric, NULL::text AS klass,
       NULL::numeric AS native_price, NULL::text AS currency,
       NULL::bigint AS quantity, NULL::integer AS line_count
FROM coverage
UNION ALL
SELECT 'bucket'::text AS row_kind, spu_pk,
       NULL::bigint AS selected_line_count,
       NULL::bigint AS eligible_line_count,
       NULL::bigint AS excluded_unpaid_line_count,
       NULL::bigint AS excluded_on_hold_line_count,
       NULL::bigint AS excluded_cancelled_line_count,
       NULL::bigint AS excluded_gift_line_count,
       NULL::bigint AS unknown_gift_line_count,
       NULL::bigint AS unknown_status_line_count,
       NULL::bigint AS invalid_quantity_line_count,
       NULL::bigint AS missing_observation_line_count,
       NULL::bigint AS eligible_quantity,
       NULL::bigint AS excluded_unpaid_quantity,
       NULL::bigint AS excluded_on_hold_quantity,
       NULL::bigint AS excluded_cancelled_quantity,
       NULL::bigint AS excluded_gift_quantity,
       NULL::bigint AS unknown_gift_quantity,
       NULL::bigint AS unknown_status_quantity,
       NULL::bigint AS excluded_valid_quantity,
       NULL::bigint AS missing_currency_quantity,
       metric, klass, native_price, currency, quantity, line_count
FROM buckets
"""
)
