"""One-off backfill: 把历史 plugin.ad_raw_log 解析进 plugin.ad_coverage_daily。

解析规则与现码 SQL_COVERAGE_DAILY_RAW（以及入库路径
``extract_coverage_payload``）相同，见
``tts_erp_v2.plugin.ads.coverage``。分批、按 raw.id 关键集推进，可重入：
同一业务键再次写入时，不会把已经能通过覆盖判断的快照降级。

本脚本只负责回填。不要在生产未授权时执行。

上线顺序（必须遵守：写路径没有开关，先部署新 API 再跑 0081 会使 dumps
因瘦表不存在而失败；未回填就切读会漏算覆盖、插件会重复拉数）：

1) 合并到目标分支。
2) 先对目标库 ``alembic upgrade 0081_ad_coverage_daily``（生产需单独授权，
   且受 alembic ALLOW_PROD_DESTRUCTIVE guard 约束）。
3) 再部署 API 与本脚本（此时 API 默认仍读 ad_raw_log，
   环境变量 TTS_ERP_AD_COVERAGE_READ_SOURCE 不要设成 ad_coverage_daily）。
4) 在目标库跑完本回填（下面 --confirm），确认扫到 raw 表末尾并核对。
5) 再把 API 的 TTS_ERP_AD_COVERAGE_READ_SOURCE=ad_coverage_daily 并重启，
   此后 get_coverage_daily 的 RAW 路径只查瘦表，不再解析 JSON。

Usage（先在测试库；生产需单独授权。建议 python -u）：

    # 预览：打印 dbname 和将扫描的行数，不写库
    TTS_ERP_DB_URL_TEST=postgresql://user@host:5432/tts_erp_test \\
      .venv/bin/python -u scripts/oneoff_backfill_ad_coverage_daily.py --dry-run

    # 在 TTS_ERP_DB_URL_TEST（或 TTS_ERP_DB_URL）上真正回填
    TTS_ERP_DB_URL_TEST=postgresql://user@host:5432/tts_erp_test \\
      .venv/bin/python -u scripts/oneoff_backfill_ad_coverage_daily.py --confirm

    # 从某个 raw.id 之后恢复（该 id 已处理，不再扫）
    ... --confirm --after-id 12345

    # 调整批次（默认 2000）
    ... --confirm --batch-size 1000
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_PROD_SHAPED = frozenset({"tts_erp", "tts_erp_prod"})
DEFAULT_BATCH_SIZE = 2000


def _dbname(url: str) -> str:
    return (urlparse(url).path or "").lstrip("/")


def _load_url() -> str:
    return (os.environ.get("TTS_ERP_DB_URL_TEST") or os.environ.get("TTS_ERP_DB_URL") or "").strip()


def _refuse_prod_shaped(url: str) -> None:
    name = _dbname(url)
    if name in _PROD_SHAPED and os.environ.get("ALLOW_PROD_DESTRUCTIVE") != "1":
        raise SystemExit(
            f"REFUSED: dbname {name!r} looks like production; "
            "this script will not run without ALLOW_PROD_DESTRUCTIVE=1 "
            "and an explicit later production authorization."
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Backfill plugin.ad_coverage_daily from plugin.ad_raw_log"
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="scan only, write nothing")
    mode.add_argument("--confirm", action="store_true", help="commit each batch")
    parser.add_argument("--after-id", type=int, default=0, help="exclusive raw.id cursor")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    args = parser.parse_args(argv)
    if args.batch_size <= 0:
        raise SystemExit("--batch-size must be positive")

    url = _load_url()
    if not url:
        raise SystemExit("TTS_ERP_DB_URL_TEST or TTS_ERP_DB_URL is required")
    _refuse_prod_shaped(url)

    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import Session

    from tts_erp_v2.plugin.ads.coverage import backfill_ad_coverage_daily_batch

    # 只打印 dbname，不打印连接串/密码。
    print(f"dbname={_dbname(url)} dry_run={args.dry_run} after_id={args.after_id} batch_size={args.batch_size}")

    engine = create_engine(url)
    after_id = args.after_id
    total_src = 0
    try:
        if args.dry_run:
            with engine.connect() as conn:
                remaining = conn.execute(
                    text(
                        "SELECT count(*) FROM plugin.ad_raw_log "
                        "WHERE day IS NOT NULL AND kind IS NOT NULL AND id > :after_id"
                    ),
                    {"after_id": after_id},
                ).scalar_one()
                existing = conn.execute(
                    text("SELECT count(*) FROM plugin.ad_coverage_daily")
                ).scalar_one()
            print(f"dry-run remaining_raw_rows={int(remaining)} existing_coverage_rows={int(existing)}")
            print("no writes")
            return 0

        while True:
            with Session(engine) as sess:
                max_id, n = backfill_ad_coverage_daily_batch(
                    sess, after_id=after_id, batch_size=args.batch_size
                )
                sess.commit()
            if n == 0:
                break
            total_src += n
            after_id = max_id
            print(f"batch source_rows={n} after_id={after_id} total_source_rows={total_src}")
        print(f"done total_source_rows={total_src} last_after_id={after_id}")
        print(
            "backfill finished. After verification, set "
            "TTS_ERP_AD_COVERAGE_READ_SOURCE=ad_coverage_daily and restart the API. "
            "Do not switch the read path before this backfill completes."
        )
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
