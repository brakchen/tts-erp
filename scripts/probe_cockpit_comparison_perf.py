"""Read-only cockpit timing probe; prints counts/timings, never money or secrets.

Run on the API host after loading its normal environment. The shared snapshot
owner enforces READ ONLY REPEATABLE READ; this script never writes facts.
"""

from __future__ import annotations

import argparse
import cProfile
import pstats
import time

from sqlalchemy import text

from tts_erp_v2.analytics import cockpit, shop_comparison
from tts_erp_v2.analytics.spu_profitability import consistent_read_snapshot
from tts_erp_v2.commerce.shop_access import authorized_shop_clause
from tts_erp_v2.db.base import get_session_factory


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--period", choices=("week", "month", "all"), default="all")
    args = parser.parse_args()
    profile = cProfile.Profile()
    with get_session_factory()() as session, consistent_read_snapshot(session) as now:
        session.execute(text("SET LOCAL statement_timeout = '30s'"))
        shops = cockpit._shop_rows(
            session, shop_pk=None,
            authorized=f"s.platform = 'tiktok' AND {authorized_shop_clause('s')}",
        )
        started = time.perf_counter()
        profile.enable()
        result = shop_comparison.read_matrix(session, shops, args.period, now)
        profile.disable()
        print(f"period={args.period} elapsed={time.perf_counter() - started:.3f}s "
              f"rows={len(result['rows'])} days={max((len(r['days']) for r in result['rows']), default=0)}")
    pstats.Stats(profile).strip_dirs().sort_stats("cumulative").print_stats(18)


if __name__ == "__main__":
    main()
