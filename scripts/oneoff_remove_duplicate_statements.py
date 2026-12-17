"""One-off cleanup: drop statements stored twice from two upstream ids.

Background
----------
TikTok lists one settlement under two statement ids (2026-12-15/16: 68309 on
12-15 and 68234/68309/68336/68337/68339 on 12-16). Both ids were written as
independent statements with the same shop, statement time, currency and money
split, so the finance center counted the settled money twice. The write layer
now publishes such a payload as a revision of the statement stored first.

This script removes the rows already stored for the duplicate id:

1. Latest revision per shop and statement id, grouped by shop, statement time,
   currency and the six money columns. A group with more than one id is a
   duplicate group.
2. Keep the member with the most stored transactions (ties: latest observed,
   then the larger id) so finance_next and legacy finance both keep details.
3. Every other member is a duplicate. Its payment reference must not conflict
   with the kept row, and its transaction ids must be a subset of the kept
   row's (checked in finance_next and in finance; legacy rows included), else
   the script aborts instead of deleting unique facts.
4. Delete the duplicate's components, transactions and statement rows in
   finance_next and the same statement id in the legacy finance schema.
   Raw payloads in integration.raw_records are kept as upstream evidence.

Idempotent: a second run finds no duplicate group.

USAGE
-----
    # 1. dry-run preview (no writes; prints the groups and planned deletes)
    python3 scripts/oneoff_remove_duplicate_statements.py --dry-run

    # 2. actually do it (needs the guarded destructive confirmation)
    ALLOW_PROD_DESTRUCTIVE=1 python3 scripts/oneoff_remove_duplicate_statements.py --confirm
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

# Make ``tts_erp_v2`` importable from any CWD (the package lives in
# the project root, one level up from scripts/). Required for the
# prod-shape destructive guard imported below.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))


def _load_env() -> None:
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env()


def _resolve_db_url() -> str:
    raw = os.environ.get("TTS_ERP_DB_URL", "").strip()
    if not raw:
        sys.exit(
            "TTS_ERP_DB_URL is not set; export it (or have it in .env) "
            "before running this script."
        )
    scheme_end = raw.find("://")
    if "+" in raw[:scheme_end]:
        return "postgresql://" + raw[scheme_end + 3 :]
    return raw


def _run() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="preview only")
    parser.add_argument("--confirm", action="store_true", help="execute deletes")
    args = parser.parse_args()
    if args.dry_run == args.confirm:
        parser.error("pass exactly one of --dry-run (preview) or --confirm (execute)")

    from tts_erp_v2.api.deps import require_destructive_script_guard

    require_destructive_script_guard(
        script_name="oneoff_remove_duplicate_statements",
        confirmation=args.confirm,
        dangerous=args.confirm,  # dry-run is safe even on prod
        allow_env="ALLOW_PROD_DESTRUCTIVE",
    )

    try:
        import psycopg
    except ImportError:  # pragma: no cover — operator env guard
        sys.exit("psycopg3 not importable; activate the repo venv (.venv)")

    conn = psycopg.connect(_resolve_db_url())

    # SQL stays inline at every execute call site (psycopg 3.3 types
    # execute(query) as LiteralString-only; the security lint flags sinks).
    groups = conn.execute(
        """
        WITH latest AS (
            SELECT DISTINCT ON (shop_pk, external_statement_id) *
            FROM finance_next.settlement_statements
            ORDER BY shop_pk, external_statement_id, revision DESC
        ), counted AS (
            SELECT l.*, x.tx_rows
            FROM latest l
            LEFT JOIN LATERAL (
                SELECT count(*) AS tx_rows
                FROM finance_next.settlement_transactions t
                WHERE t.statement_version_id = l.id
            ) x ON true
        ), ranked AS (
            SELECT c.id, c.shop_pk, c.external_statement_id, c.statement_time, c.currency,
                   c.settlement_amount, c.revenue_amount, c.fee_amount, c.adjustment_amount,
                   c.net_sales_amount, c.shipping_cost_amount, c.detail_count, c.tx_rows,
                   c.external_payout_id,
                   count(*) OVER signature AS group_size,
                   row_number() OVER (
                       PARTITION BY c.shop_pk, c.statement_time, c.currency,
                           c.settlement_amount, c.revenue_amount, c.fee_amount,
                           c.adjustment_amount, c.net_sales_amount, c.shipping_cost_amount
                       ORDER BY c.tx_rows DESC, c.observed_at DESC, c.external_statement_id DESC
                   ) AS position
            FROM counted c
            WINDOW signature AS (
                PARTITION BY c.shop_pk, c.statement_time, c.currency,
                    c.settlement_amount, c.revenue_amount, c.fee_amount,
                    c.adjustment_amount, c.net_sales_amount, c.shipping_cost_amount
            )
        )
        SELECT id, shop_pk, external_statement_id, statement_time, currency,
               settlement_amount, revenue_amount, fee_amount, adjustment_amount,
               net_sales_amount, shipping_cost_amount, detail_count, tx_rows,
               external_payout_id, group_size, position
        FROM ranked
        WHERE group_size > 1
        ORDER BY shop_pk, statement_time, position
        """
    ).fetchall()
    print(f"[duplicates] statements in repeated groups: {len(groups)}")

    def signature(row):
        return (row[1], row[3], row[4], row[5], row[6], row[7], row[8], row[9], row[10])

    keepers = {signature(row): row for row in groups if row[15] == 1}

    def tx_ids(version_id: int) -> set[str]:
        return {
            found[0]
            for found in conn.execute(
                "SELECT external_transaction_id FROM finance_next.settlement_transactions "
                "WHERE statement_version_id=%s",
                (version_id,),
            ).fetchall()
        }

    def legacy_tx_ids(external_id: str) -> set[str]:
        return {
            found[0]
            for found in conn.execute(
                "SELECT t.external_transaction_id FROM finance.settlement_transactions t "
                "JOIN finance.settlement_statements s ON s.id=t.settlement_statement_id "
                "WHERE s.external_statement_id=%s",
                (external_id,),
            ).fetchall()
        }

    doomed = [row for row in groups if row[15] > 1]
    for row in doomed:
        version_id = row[0]
        shop_pk, external_id, statement_time, currency = row[1], row[2], row[3], row[4]
        amount, detail_count, tx_rows, payout = row[5], row[11], row[12], row[13]
        keeper = keepers[signature(row)]
        print(
            f"  duplicate shop={shop_pk} id={external_id} time={statement_time} "
            f"{currency} {amount} detail={detail_count} tx={tx_rows} payout={payout} "
            f"-> keep {keeper[2]} (detail={keeper[11]} tx={keeper[12]} payout={keeper[13]})"
        )
        if keeper[13] and payout and keeper[13] != payout:
            sys.exit(
                f"abort: duplicate {external_id} payout {payout} conflicts with "
                f"kept statement payout {keeper[13]}"
            )
        extra = tx_ids(version_id).difference(tx_ids(keeper[0]))
        if extra:
            sys.exit(
                f"abort: duplicate {external_id} has {len(extra)} transaction ids "
                "missing from the kept statement"
            )
        legacy_extra = legacy_tx_ids(external_id).difference(legacy_tx_ids(keeper[2]))
        if legacy_extra:
            sys.exit(
                f"abort: legacy duplicate {external_id} has {len(legacy_extra)} "
                "transaction ids missing from the kept statement"
            )

    if not args.confirm:
        print(f"[dry-run] {len(doomed)} duplicate statements would be deleted")
        return

    deleted = 0
    for row in doomed:
        version_id, shop_pk, external_id = row[0], row[1], row[2]
        conn.execute(
            "DELETE FROM finance_next.settlement_components WHERE transaction_id IN ("
            " SELECT t.id FROM finance_next.settlement_transactions t"
            " JOIN finance_next.settlement_statements s ON s.id=t.statement_version_id"
            " WHERE s.shop_pk=%s AND s.external_statement_id=%s)",
            (shop_pk, external_id),
        )
        conn.execute(
            "DELETE FROM finance_next.settlement_transactions WHERE statement_version_id IN ("
            " SELECT id FROM finance_next.settlement_statements"
            " WHERE shop_pk=%s AND external_statement_id=%s)",
            (shop_pk, external_id),
        )
        conn.execute(
            "DELETE FROM finance_next.settlement_statements "
            "WHERE shop_pk=%s AND external_statement_id=%s",
            (shop_pk, external_id),
        )
        conn.execute(
            "DELETE FROM finance.settlement_components WHERE transaction_id IN ("
            " SELECT t.id FROM finance.settlement_transactions t"
            " JOIN finance.settlement_statements s ON s.id=t.settlement_statement_id"
            " WHERE s.external_statement_id=%s)",
            (external_id,),
        )
        conn.execute(
            "DELETE FROM finance.settlement_transactions WHERE settlement_statement_id IN ("
            " SELECT id FROM finance.settlement_statements WHERE external_statement_id=%s)",
            (external_id,),
        )
        conn.execute(
            "DELETE FROM finance.settlement_statements WHERE external_statement_id=%s",
            (external_id,),
        )
        deleted += 1
        print(f"  deleted shop={shop_pk} id={external_id} (version {version_id})")
    conn.commit()
    print(f"[done] deleted {deleted} duplicate statements")

    remaining = conn.execute(
        """
        WITH latest AS (
            SELECT DISTINCT ON (shop_pk, external_statement_id) *
            FROM finance_next.settlement_statements
            ORDER BY shop_pk, external_statement_id, revision DESC
        ), groups AS (
            SELECT 1
            FROM latest
            GROUP BY shop_pk, statement_time, currency,
                settlement_amount, revenue_amount, fee_amount, adjustment_amount,
                net_sales_amount, shipping_cost_amount
            HAVING count(*) > 1
        )
        SELECT count(*) FROM groups
        """
    ).fetchone()
    print(f"[verify] repeated statement groups left: {remaining[0] if remaining else 0}")
    conn.close()


if __name__ == "__main__":
    _run()
