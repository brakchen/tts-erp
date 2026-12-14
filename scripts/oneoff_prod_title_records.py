from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--title", required=True, help="商品标题片段")
args = parser.parse_args()
if not args.title.strip():
    parser.error("标题片段不能为空")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import text

from tts_erp_v2.db.base import get_session_factory

s = get_session_factory()()
try:
    rows = (
        s.execute(
            text(
                "select id, external_purchase_order_id, captured_at, payload from miaoshou.purchase_order_raw_records "
                "where exists (select 1 from jsonb_path_query(payload, '$.**.purchaseItems[*].title') as t(title) "
                "where strpos(t.title #>> '{}', :title) > 0) order by captured_at desc"
            ),
            {"title": args.title},
        )
        .mappings()
        .all()
    )
    print("records:", len(rows))
    for r in rows:
        p = r["payload"]
        print(
            "=== record",
            r["id"],
            "purchase_order",
            r["external_purchase_order_id"],
            "captured",
            r["captured_at"],
        )
        print("  采购侧:", json.dumps(p.get("purchaseItems"), ensure_ascii=False)[:500])
        print(
            "  采购单金额:",
            p.get("purchaseOrderPayment"),
            "平台:",
            p.get("purchasePlatformName"),
        )
        for pkg in p.get("opOrderPackageList") or []:
            print(
                "  关联订单:",
                pkg.get("platformOrderSn"),
                "店铺:",
                pkg.get("shopName"),
                "状态:",
                pkg.get("relateStatus"),
            )
            for it in pkg.get("purchaseItems") or []:
                print(
                    "    item platformItemId=",
                    it.get("platformItemId"),
                    "qty=",
                    it.get("quantity"),
                    "unitPrice=",
                    it.get("unitPrice"),
                    "sku=",
                    it.get("skuSubName"),
                )
                print("    title=", (it.get("title") or "")[:120])
finally:
    s.rollback()
    s.close()
