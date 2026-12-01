"""One-off backfill: plugin.ad_raw_log.empty_table_success.

Fills the structured empty-table-success flag from historical
response_body using the SAME predicate as the write path
(``tts_erp_v2.plugin.ads.empty_table_success.compute_empty_table_success``).
Does not add a JSONB index. Does not run inside the Alembic migration.

Usage (test DB first; production needs a later authorization). Prefer
``python -u``:

    # preview: print dbname and how many rows would change; no writes
    TTS_ERP_DB_URL_TEST=postgresql://user@host:5432/tts_erp_test \\
      .venv/bin/python -u scripts/oneoff_backfill_ad_raw_log_empty_table_success.py --dry-run

    # apply (prod-shaped dbname tts_erp / tts_erp_prod / tts_erp_prod_*
    # needs ALLOW_PROD_DESTRUCTIVE=1 in the process environment; never
    # write that flag into .env)
    ALLOW_PROD_DESTRUCTIVE=1 \\
      .venv/bin/python -u scripts/oneoff_backfill_ad_raw_log_empty_table_success.py --confirm

    # resume after a raw id (exclusive)
    ... --confirm --after-id 12345
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DEFAULT_BATCH_SIZE = 2000


def _normalize_sqlalchemy_url(url: str) -> str:
    scheme_end = url.find("://")
    if scheme_end != -1 and "+" in url[:scheme_end]:
        return "postgresql+psycopg://" + url[scheme_end + 3 :]
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url


def _plain_url(url: str) -> str:
    return url.replace("postgresql+psycopg://", "postgresql://")


def resolve_db_url() -> str:
    value = (
        os.environ.get("TTS_ERP_DB_URL_TEST") or os.environ.get("TTS_ERP_DB_URL") or ""
    ).strip()
    if not value:
        raise SystemExit("TTS_ERP_DB_URL_TEST or TTS_ERP_DB_URL is required.")
    return value


def dbname_from_url(url: str) -> str:
    return (urlparse(_plain_url(url)).path or "").lstrip("/").split("?")[0]


def run_backfill(session, *, apply: bool, after_id: int = 0, batch_size: int = DEFAULT_BATCH_SIZE) -> dict[str, int]:
    """Compute empty_table_success for existing ad_raw_log rows."""
    from sqlalchemy import text

    from tts_erp_v2.plugin.ads.empty_table_success import compute_empty_table_success

    if batch_size <= 0:
        raise ValueError("batch_size must be positive")
    cursor = after_id
    scanned = 0
    would_change = 0
    updated = 0
    true_n = false_n = null_n = 0
    while True:
        rows = session.execute(
            text(
                "SELECT id, kind, response_status, response_body, empty_table_success "
                "FROM plugin.ad_raw_log "
                "WHERE id > :after_id ORDER BY id LIMIT :lim"
            ),
            {"after_id": cursor, "lim": batch_size},
        ).all()
        if not rows:
            break
        scanned += len(rows)
        cursor = int(rows[-1][0])
        ids: list[int] = []
        flags: list[bool | None] = []
        for row_id, kind, status, body, current in rows:
            flag = compute_empty_table_success(kind, status, body)
            if flag is True:
                true_n += 1
            elif flag is False:
                false_n += 1
            else:
                null_n += 1
            if current is not flag:
                would_change += 1
                ids.append(int(row_id))
                flags.append(flag)
        if apply and ids:
            result = session.execute(
                text(
                    "UPDATE plugin.ad_raw_log r "
                    "SET empty_table_success = f.flag "
                    "FROM unnest(CAST(:ids AS bigint[]), CAST(:flags AS boolean[])) "
                    "AS f(id, flag) "
                    "WHERE r.id = f.id"
                ),
                {"ids": ids, "flags": flags},
            )
            updated += int(result.rowcount or 0)
    return {
        "scanned": scanned,
        "would_change": would_change,
        "updated": updated,
        "true_count": true_n,
        "false_count": false_n,
        "null_count": null_n,
        "after_id": cursor,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="preview only, no writes")
    mode.add_argument("--confirm", action="store_true", help="commit each batch")
    parser.add_argument("--after-id", type=int, default=0, help="exclusive raw.id cursor")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    args = parser.parse_args(argv)
    if args.batch_size <= 0:
        raise SystemExit("--batch-size must be positive")
    if args.after_id < 0:
        raise SystemExit("--after-id must be >= 0")

    db_url = resolve_db_url()
    dbname = dbname_from_url(db_url)
    print(
        f"dbname={dbname} dry_run={not args.confirm} "
        f"after_id={args.after_id} batch_size={args.batch_size}"
    )
    os.environ["TTS_ERP_DB_URL"] = db_url
    from tts_erp_v2.api.deps import require_destructive_script_guard

    require_destructive_script_guard(
        script_name="oneoff_backfill_ad_raw_log_empty_table_success",
        confirmation=args.confirm,
        dangerous=args.confirm,
    )

    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    engine = create_engine(_normalize_sqlalchemy_url(db_url))
    try:
        with Session(engine) as session:
            counts = run_backfill(
                session,
                apply=args.confirm,
                after_id=args.after_id,
                batch_size=args.batch_size,
            )
            print(
                "scanned={scanned} would_change={would_change} updated={updated} "
                "true={true_count} false={false_count} null={null_count}".format(**counts)
            )
            if args.confirm:
                session.commit()
                print("backfill complete")
            else:
                session.rollback()
                print("dry-run complete — no writes")
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
