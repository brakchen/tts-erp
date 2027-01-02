"""One-off backfill that generates cover frames for ready video assets."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="write covers; without it the script only prints pending assets",
    )
    parser.add_argument("--batch-size", type=int, default=100)
    parser.add_argument("--max-rows", type=int, default=None)
    args = parser.parse_args(argv)
    if args.batch_size <= 0:
        raise SystemExit("--batch-size must be positive")
    if args.max_rows is not None and args.max_rows <= 0:
        raise SystemExit("--max-rows must be positive")

    from tts_erp_v2.db.base import get_session_factory
    from tts_erp_v2.media.covers import backfill_missing_covers
    from tts_erp_v2.media.object_store import media_store_from_env

    # A dry run only reads the database, so it must not need object storage.
    store = media_store_from_env() if args.confirm else None
    session_factory = get_session_factory()
    with session_factory() as session:
        summary = backfill_missing_covers(
            session,
            store,
            dry_run=not args.confirm,
            batch_size=args.batch_size,
            max_rows=args.max_rows,
            report=print,
        )
    for key in sorted(summary):
        print(f"{key}={summary[key]}")
    return 1 if int(summary.get("rows_failed", 0)) > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
