from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument(
    "--purchase-sn", nargs="+", required=True, help="采购单号，可传多个"
)
args = parser.parse_args()

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import text

from tts_erp_v2.db.base import get_session_factory

SNS = args.purchase_sn
s = get_session_factory()()
try:
    print("db:", s.execute(text("select current_database()")).scalar())
    for sn in SNS:
        rows = (
            s.execute(
                text(
                    "select id, external_purchase_order_id, endpoint, captured_at, payload "
                    "from miaoshou.purchase_order_raw_records where external_purchase_order_id = :sn order by captured_at desc"
                ),
                {"sn": sn},
            )
            .mappings()
            .all()
        )
        print("=== order", sn, "records:", len(rows))
        for r in rows[:2]:
            payload = r["payload"]
            print(
                "  record",
                r["id"],
                "endpoint",
                r["endpoint"],
                "captured",
                r["captured_at"],
                "purchase_order_id",
                r["external_purchase_order_id"],
            )
            text_dump = json.dumps(payload, ensure_ascii=False, default=str)
            print("  payload bytes:", len(text_dump))
            print("  payload head:", text_dump[:2500])
finally:
    s.rollback()
    s.close()
