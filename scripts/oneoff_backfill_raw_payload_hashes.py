"""One-off backfill: payload_hash on existing integration.raw_records rows.

Background
----------
``integration.raw_records.payload_hash`` (sha256 of the canonical
sorted-keys JSON) is the dedup key that the sync jobs write on insert
(jobs/tiktok/orders.py::_store_raw, jobs/runner.py::record_raw_payload,
jobs/tiktok/finance.py::_store_raw). Finance now dedups only by
``(endpoint, external_id, payload_hash)`` and no longer compares
jsonb. Rows written BEFORE hashing existed have ``payload_hash = NULL``
and will not be reused until this script fills the hash.

This script fills the hash for every NULL row using the SAME canonical
form the writers use (``json.dumps(payload, ensure_ascii=False,
sort_keys=True)``), so lookups match exactly.

Why not SQL ``sha256(payload::text)``?
-------------------------------------
Postgres jsonb::text is not byte-identical to Python's canonical dumps in
every edge case (number formatting, escaping). Hash consistency with the
writers matters more than doing it in SQL, so we compute in Python.

Landing order (must not be reversed)
-----------------------------------
Complete this hash backfill on the currently deployed writers (which
still have a jsonb equality fallback) BEFORE deploying the new
``_store_raw`` that dedups only by payload_hash. Deploying first would
insert duplicate raw rows for any still-NULL hashes.

USAGE
-----
    # 1. dry-run preview (COUNT only; does not SELECT payload, no writes)
    python3 scripts/oneoff_backfill_raw_payload_hashes.py --dry-run

    # 2. apply. --confirm commits after each batch. Default --batch-size
    #    is 500; keep production batches in 200–500 because the API host
    #    has tight memory. Prod-shaped dbname tts_erp / tts_erp_prod /
    #    tts_erp_prod_* needs ALLOW_PROD_DESTRUCTIVE=1 in the process
    #    environment; never write that flag into .env.
    ALLOW_PROD_DESTRUCTIVE=1 python3 scripts/oneoff_backfill_raw_payload_hashes.py --confirm

    # optional smaller batches
    ... --confirm --batch-size 200

This change must not itself be run against production until a later
production authorization is given.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DEFAULT_BATCH_SIZE = 500


def _load_env() -> None:
    env_path = ROOT / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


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
    """Prefer the explicit test URL so a leftover prod .env cannot win."""
    value = (
        os.environ.get("TTS_ERP_DB_URL_TEST") or os.environ.get("TTS_ERP_DB_URL") or ""
    ).strip()
    if not value:
        raise SystemExit(
            "TTS_ERP_DB_URL_TEST or TTS_ERP_DB_URL is required."
        )
    return value


def dbname_from_url(url: str) -> str:
    parsed = urlparse(_plain_url(url))
    return (parsed.path or "").lstrip("/").split("?")[0]


def canonical_payload_hash(payload: Any) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def run_backfill(
    session,
    *,
    apply: bool,
    batch_size: int = DEFAULT_BATCH_SIZE,
    commit_batches: bool = False,
) -> dict[str, int]:
    """Fill NULL payload_hash values.

    ``apply=False`` (dry-run) only counts NULL-hash rows and must not
    SELECT ``payload``. ``apply=True`` with ``commit_batches=True``
    commits after each batch so a long production run is not one
    transaction and can resume on ``payload_hash IS NULL``.
    """
    from sqlalchemy import text

    if batch_size <= 0:
        raise ValueError("batch_size must be positive")
    if not apply:
        scanned = session.execute(
            text(
                "SELECT count(*) FROM integration.raw_records "
                "WHERE payload_hash IS NULL"
            )
        ).scalar_one()
        return {"null_hash_rows": int(scanned), "updated": 0}

    after_id = 0
    scanned = 0
    updated = 0
    while True:
        rows = session.execute(
            text(
                "SELECT id, payload FROM integration.raw_records "
                "WHERE payload_hash IS NULL AND id > :after_id "
                "ORDER BY id LIMIT :lim"
            ),
            {"after_id": after_id, "lim": batch_size},
        ).all()
        if not rows:
            break
        scanned += len(rows)
        after_id = int(rows[-1][0])
        ids = [int(row_id) for row_id, _ in rows]
        hashes = [canonical_payload_hash(payload) for _, payload in rows]
        result = session.execute(
            text(
                "UPDATE integration.raw_records r "
                "SET payload_hash = f.h "
                "FROM unnest(CAST(:ids AS bigint[]), CAST(:hashes AS text[])) "
                "AS f(id, h) "
                "WHERE r.id = f.id AND r.payload_hash IS NULL"
            ),
            {"ids": ids, "hashes": hashes},
        )
        updated += int(result.rowcount or 0)
        if commit_batches:
            session.commit()
    return {"null_hash_rows": scanned, "updated": updated}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="preview only, no writes")
    mode.add_argument("--confirm", action="store_true", help="execute the fill")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    args = parser.parse_args(argv)
    if args.batch_size <= 0:
        raise SystemExit("--batch-size must be positive")

    _load_env()
    db_url = resolve_db_url()
    dbname = dbname_from_url(db_url)
    # Print dbname only — never the DSN or password.
    print(f"dbname={dbname} dry_run={not args.confirm} batch_size={args.batch_size}")
    # The guard reads TTS_ERP_DB_URL; assign the already-resolved URL
    # (TTS_ERP_DB_URL_TEST wins) so a leftover test-shaped TTS_ERP_DB_URL
    # cannot mask a prod-shaped TEST URL.
    os.environ["TTS_ERP_DB_URL"] = db_url
    from tts_erp_v2.api.deps import require_destructive_script_guard

    require_destructive_script_guard(
        script_name="oneoff_backfill_raw_payload_hashes",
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
                batch_size=args.batch_size,
                commit_batches=args.confirm,
            )
            print(
                f"rows with NULL payload_hash: {counts['null_hash_rows']}"
            )
            if args.confirm:
                print(f"updated {counts['updated']} rows")
                print("backfill complete")
            else:
                session.rollback()
                print("dry-run complete — no writes")
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
