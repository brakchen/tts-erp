from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--spu-id", nargs="+", required=True, help="平台商品 ID，可传多个")
args = parser.parse_args()

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import text

from tts_erp_v2.db.base import get_session_factory

IDS = args.spu_id
s = get_session_factory()()
try:
    print("db:", s.execute(text("select current_database()")).scalar())
    for spu in IDS:
        print("=== SPU", spu)
        rows = (
            s.execute(
                text(
                    "select pi.id, pi.package_id, pi.platform_product_id, pi.title, pi.quantity, pi.raw_payload, "
                    "p.platform_order_sn, p.shop_name, p.source_created_at "
                    "from miaoshou.package_items pi join miaoshou.packages p on p.id = pi.package_id "
                    "where pi.platform_product_id = :spu order by p.source_created_at desc limit 3"
                ),
                {"spu": spu},
            )
            .mappings()
            .all()
        )
        print("package_items rows(sample):", len(rows))
        order_sns = set()
        for r in rows:
            payload = r["raw_payload"] or {}
            keys = sorted(payload.keys()) if isinstance(payload, dict) else []
            print(
                "  item",
                r["id"],
                "order",
                r["platform_order_sn"],
                "shop",
                r["shop_name"],
                "qty",
                r["quantity"],
                "created",
                r["source_created_at"],
            )
            print("  raw_payload keys:", keys)
            if isinstance(payload, dict):
                interesting = {
                    k: v
                    for k, v in payload.items()
                    if any(
                        t in k.lower() for t in ("purchase", "cost", "amount", "price")
                    )
                }
                print(
                    "  price-ish fields:",
                    json.dumps(interesting, ensure_ascii=False, default=str)[:600],
                )
        all_sns = [
            r[0]
            for r in s.execute(
                text(
                    "select distinct p.platform_order_sn from miaoshou.package_items pi "
                    "join miaoshou.packages p on p.id = pi.package_id where pi.platform_product_id = :spu"
                ),
                {"spu": spu},
            ).all()
            if r[0]
        ]
        print("  distinct order sns:", len(all_sns), all_sns[:5])
        hit = (
            s.execute(
                text(
                    "select count(*) from miaoshou.purchase_order_raw_records "
                    "where exists (select 1 from jsonb_path_query(payload, '$.opOrderPackageList[*]') as pkg(item) "
                    "where pkg.item->>'platformOrderSn' = any(cast(:sns as text[])))"
                ),
                {"sns": all_sns},
            ).scalar()
            if all_sns
            else 0
        )
        print("  purchase_order_raw_records 命中这些订单号:", hit)
finally:
    s.rollback()
    s.close()
