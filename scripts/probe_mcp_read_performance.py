"""Measure MCP table-query plans against a fresh isolated PostgreSQL clone."""

from __future__ import annotations

import argparse

import psycopg


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--seed", action="store_true")
    args = parser.parse_args()
    if not args.db.startswith("tts_erp_test_"):
        raise SystemExit("refusing non-test database")
    url = f"postgresql://postgres:postgres@127.0.0.1:5432/{args.db}"
    with psycopg.connect(url, autocommit=True) as conn, conn.cursor() as cur:
        if args.seed:
            seed(cur)
        cur.execute(
            "SELECT started_at, id FROM integration.sync_jobs "
            "WHERE job_name='TEST_MCP_PERF' AND status='succeeded' "
            "ORDER BY started_at DESC, id DESC OFFSET 50000 LIMIT 1"
        )
        started_at, row_id = cur.fetchone()
        shop_pk = cur.execute(
            "SELECT id FROM commerce.shops WHERE shop_id='TEST_MCP_PERF_shop'"
        ).fetchone()[0]
        queries = {
            "sync_count": (
                (
                    "SELECT count(*) FROM integration.sync_jobs "
                    "WHERE job_name='TEST_MCP_PERF' AND status='succeeded'"
                ),
                (),
            ),
            "sync_offset_50000": (
                (
                    "SELECT id FROM integration.sync_jobs "
                    "WHERE job_name='TEST_MCP_PERF' AND status='succeeded' "
                    "ORDER BY started_at DESC, id DESC LIMIT 100 OFFSET 50000"
                ),
                (),
            ),
            "sync_keyset": (
                (
                    "SELECT id FROM integration.sync_jobs "
                    "WHERE job_name='TEST_MCP_PERF' AND status='succeeded' "
                    "AND (started_at, id) < (%s, %s) "
                    "ORDER BY started_at DESC, id DESC LIMIT 100"
                ),
                (started_at, row_id),
            ),
            "orders_offset_50000": (
                (
                    "SELECT id FROM commerce.sales_orders "
                    "WHERE shop_pk=%s AND status='PAID' "
                    "ORDER BY id DESC LIMIT 100 OFFSET 50000"
                ),
                (shop_pk,),
            ),
            "products_offset_50000": (
                (
                    "SELECT id FROM commerce.products_spu "
                    "WHERE shop_pk=%s AND status='active' "
                    "ORDER BY id DESC LIMIT 100 OFFSET 50000"
                ),
                (shop_pk,),
            ),
        }
        for name, (sql, params) in queries.items():
            cur.execute("EXPLAIN (ANALYZE, BUFFERS) " + sql, params)
            lines = [row[0] for row in cur.fetchall()]
            print(f"== {name} ==")
            for line in lines:
                if any(
                    token in line
                    for token in (
                        "Index",
                        "Bitmap",
                        "Seq Scan",
                        "Execution Time",
                        "Rows Removed",
                        "Sort Method",
                    )
                ):
                    print(line)


def seed(cur) -> None:
    cur.execute(
        "INSERT INTO commerce.shops(platform, shop_id, account_name) "
        "VALUES ('tiktok', 'TEST_MCP_PERF_shop', 'TEST_MCP_PERF') RETURNING id"
    )
    shop_pk = cur.fetchone()[0]
    cur.execute(
        "INSERT INTO integration.sync_jobs(job_name, started_at, status) "
        "SELECT 'TEST_MCP_PERF', now() - (g % 1000) * interval '1 second', "
        "CASE WHEN g % 10 < 8 THEN 'succeeded' ELSE 'failed' END "
        "FROM generate_series(1, 100000) g"
    )
    cur.execute(
        "INSERT INTO commerce.sales_orders(shop_pk, order_id, status) "
        "SELECT %s, 'TEST_MCP_PERF_' || g, "
        "CASE WHEN g %% 10 < 8 THEN 'PAID' ELSE 'CANCELLED' END "
        "FROM generate_series(1, 100000) g",
        (shop_pk,),
    )
    cur.execute(
        "INSERT INTO commerce.products_spu(shop_pk, spu_id, status) "
        "SELECT %s, 'TEST_MCP_PERF_' || g, "
        "CASE WHEN g %% 10 < 8 THEN 'active' ELSE 'deleted' END "
        "FROM generate_series(1, 100000) g",
        (shop_pk,),
    )
    cur.execute("ANALYZE integration.sync_jobs")
    cur.execute("ANALYZE commerce.sales_orders")
    cur.execute("ANALYZE commerce.products_spu")


if __name__ == "__main__":
    main()
