from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("xlsx", help="待核对的采购导入表路径")
parser.add_argument("--spu-id", nargs="+", required=True, help="平台商品 ID，可传多个")
parser.add_argument(
    "--spu-pk", nargs="+", type=int, required=True, help="ERP 商品主键，可传多个"
)
args = parser.parse_args()

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import text

from tts_erp_v2.db.base import get_session_factory
from tts_erp_v2.reporting.purchase_price_import import (
    parse_cost_file,
    preview_cost_import,
)

TARGET = set(args.spu_id)
PKS = args.spu_pk

with open(args.xlsx, "rb") as cost_file:
    content = cost_file.read()
parsed = parse_cost_file(content)
print(
    "parsed groups:",
    len(parsed.groups),
    "rows:",
    parsed.total_rows,
    "blank:",
    parsed.blank_rows,
    "parse issues:",
    len(parsed.issues),
)

Session = get_session_factory()
s = Session()
try:
    print("db:", s.execute(text("select current_database()")).scalar())
    preview = preview_cost_import(s, content, parsed)
    print(
        "totalRows",
        preview["totalRows"],
        "blankCostRows",
        preview["blankCostRows"],
        "importRows",
        preview["importRows"],
        "readyCount",
        preview["readyCount"],
        "skippedRows",
        preview["skippedRows"],
    )
    from collections import Counter

    print("issue reasons:", dict(Counter(i["reason"] for i in preview["issues"])))
    print("--- issues for selected SPUs ---")
    for i in preview["issues"]:
        if i.get("spuId") in TARGET:
            print(json.dumps(i, ensure_ascii=False))
    print("--- importable items for selected SPUs ---")
    for it in preview["items"]:
        if it["spuId"] in TARGET:
            print(json.dumps(it, ensure_ascii=False))
    print("--- commerce.products_spu rows for selected spu_ids ---")
    rows = (
        s.execute(
            text(
                "select cp.id, cp.spu_id, cp.shop_pk, sh.account_name, sh.shop_alias, sh.platform "
                "from commerce.products_spu cp join commerce.shops sh on sh.id = cp.shop_pk "
                "where cp.spu_id = any(cast(:ids as text[])) order by cp.spu_id"
            ),
            {"ids": list(TARGET)},
        )
        .mappings()
        .all()
    )
    print("count:", len(rows))
    for r in rows:
        print(dict(r))
    print("--- procurement.manual_product_costs for selected spu_pks ---")
    rows = (
        s.execute(
            text(
                "select spu_pk, unit_cost, currency, valid_from, valid_to, created_by, note "
                "from procurement.manual_product_costs where spu_pk = any(cast(:pks as bigint[])) "
                "order by spu_pk, valid_from"
            ),
            {"pks": PKS},
        )
        .mappings()
        .all()
    )
    print("count:", len(rows))
    for r in rows:
        print(dict(r))
    print("--- latest import batch (by note) ---")
    rows = (
        s.execute(
            text(
                "select created_by, note, count(*) as n, min(created_at) as first_at, max(created_at) as last_at "
                "from procurement.manual_product_costs where created_at > now() - interval '2 days' "
                "group by created_by, note order by last_at desc limit 10"
            )
        )
        .mappings()
        .all()
    )
    for r in rows:
        print(dict(r))
finally:
    s.rollback()
    s.close()
