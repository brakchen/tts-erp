"""oneoff_backfill_cancel_reasons — 从 integration.raw_records 回补 CANCEL 案例的售后原因。

背景：2026-09 之前的 CANCEL case 全部 reason_code/reason_text = NULL，原因是
tiktok.after_sales 解析器当时只读了不存在的 ``reason_code`` 字段名（真实字段是
``cancel_reason``/``cancel_reason_text``）。解析器已修复，但存量 372 条历史行
无法自动回补，需要本脚本从其 raw payload 回填。

回填范围（严格限定，只补 NULL，绝不覆盖已有值）：
  after_sales.cases where case_type='CANCEL'
  and (reason_code is null or reason_text is null)
  and raw_record_id is not null

用法：
  # 1. dry-run 预览（不写库，只打印将更新的行数与原因分布；prod 上也允许）
  python3 scripts/oneoff_backfill_cancel_reasons.py --dry-run
  # 2. 确认执行（事务提交，打印验证计数；prod 库需 ALLOW_PROD_DESTRUCTIVE=1）
  python3 scripts/oneoff_backfill_cancel_reasons.py --confirm
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from _db_url import normalize_db_url


def _load_env() -> None:
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if not env_path.exists():
        return
    from dotenv import load_dotenv

    load_dotenv(env_path)


def _resolve_db_url() -> str:
    _load_env()
    import os

    url = os.environ.get("TTS_ERP_DB_URL")
    if not url:
        sys.exit("TTS_ERP_DB_URL not set (check .env)")
    return normalize_db_url(url)


def _run() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run", action="store_true", help="print counts; make NO writes"
    )
    parser.add_argument(
        "--confirm", action="store_true", help="actually execute the backfill"
    )
    args = parser.parse_args()
    if args.dry_run == args.confirm:
        parser.error("必须且只能传 --dry-run（预览）或 --confirm（执行）")

    from tts_erp_v2.api.deps import require_destructive_script_guard

    require_destructive_script_guard(
        script_name="oneoff_backfill_cancel_reasons",
        confirmation=args.confirm,
        dangerous=args.confirm,  # dry-run 只跑 SELECT，prod 上也允许
    )

    try:
        import psycopg
    except ImportError:  # pragma: no cover — operator env guard
        sys.exit("psycopg3 not importable; activate the repo venv (.venv)")

    conn = psycopg.connect(_resolve_db_url())

    # 只补 raw payload 里真实存在的字段，且只写仍为 NULL 的列（COALESCE 旧值优先）；
    # payload 本身缺 cancel_reason 的行不被 UPDATE 命中，仍保持 NULL。
    # SQL 在每个 execute 调用点内联：
    # psycopg 3.3 将 execute(query) 类型限定为 LiteralString（PEP 675），
    # 且仓库安全门禁标记一切非字面量 sink（同 scripts/oneoff_backfill_finance_links.py）。
    with conn:
        preview = conn.execute(
            "SELECT count(*), "
            "       count(*) FILTER (WHERE r.payload ->> 'cancel_reason' IS NOT NULL) "
            "FROM after_sales.cases cs "
            "JOIN integration.raw_records r ON r.id = cs.raw_record_id "
            "WHERE cs.case_type = 'CANCEL' "
            "  AND (cs.reason_code IS NULL OR cs.reason_text IS NULL)",
        )
        row = preview.fetchone()
        total, fillable = (row[0], row[1]) if row else (0, 0)
        print(f"CANCEL 且 reason 存在 NULL 的案例: {total}")
        print(f"raw payload 中含 cancel_reason、可回补: {fillable}")

        dist = conn.execute(
            "SELECT r.payload ->> 'cancel_reason'      AS reason_code, "
            "       r.payload ->> 'cancel_reason_text' AS reason_text, "
            "       count(*) "
            "FROM after_sales.cases cs "
            "JOIN integration.raw_records r ON r.id = cs.raw_record_id "
            "WHERE cs.case_type = 'CANCEL' "
            "  AND (cs.reason_code IS NULL OR cs.reason_text IS NULL) "
            "GROUP BY 1, 2 "
            "ORDER BY 3 DESC",
        )
        print("-- 回补后原因分布（预览）--")
        for reason_row in dist.fetchall():
            print(reason_row)

        if args.confirm and fillable:
            update = conn.execute(
                "UPDATE after_sales.cases cs "
                "SET reason_code = COALESCE(cs.reason_code, "
                "                          r.payload ->> 'cancel_reason'), "
                "    reason_text = COALESCE(cs.reason_text, "
                "                           r.payload ->> 'cancel_reason_text'), "
                "    updated_at  = now() "
                "FROM integration.raw_records r "
                "WHERE cs.raw_record_id = r.id "
                "  AND cs.case_type = 'CANCEL' "
                "  AND (cs.reason_code IS NULL OR cs.reason_text IS NULL) "
                "  AND r.payload ->> 'cancel_reason' IS NOT NULL",
            )
            print(f"已更新行数: {update.rowcount}")

            verify = conn.execute(
                "SELECT count(*) FILTER (WHERE reason_code IS NULL), "
                "       count(*) FILTER (WHERE reason_code IS NOT NULL) "
                "FROM after_sales.cases "
                "WHERE case_type = 'CANCEL'",
            )
            row = verify.fetchone()
            null_cnt, filled_cnt = (row[0], row[1]) if row else (0, 0)
            print(f"验证：CANCEL 原因 NULL={null_cnt}, 有原因={filled_cnt}")

    conn.close()
    print("dry-run complete — no writes" if args.dry_run else "backfill complete")


if __name__ == "__main__":
    _run()
