"""One-off backfill for historical Miaoshou purchase-order links."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-size", type=int, default=100)
    parser.add_argument("--max-rows", type=int, default=None)
    args = parser.parse_args(argv)
    if args.batch_size <= 0:
        raise SystemExit("--batch-size must be positive")
    if args.max_rows is not None and args.max_rows <= 0:
        raise SystemExit("--max-rows must be positive")

    from tts_erp_v2.db.base import get_session_factory
    from tts_erp_v2.jobs.miaoshou.purchase_order_links import (
        backfill_purchase_order_links,
    )

    session_factory = get_session_factory()
    with session_factory() as session:
        summary = backfill_purchase_order_links(
            session,
            batch_size=args.batch_size,
            max_rows=args.max_rows,
        )
    for key in sorted(summary):
        print(f"{key}={summary[key]}")
    return 1 if int(summary.get("rows_failed", 0)) > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
