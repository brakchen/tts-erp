from __future__ import annotations

import argparse
import sys
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--spu-id", nargs="+", required=True, help="平台商品 ID，可传多个")
parser.add_argument(
    "--spu-pk", nargs="+", type=int, required=True, help="ERP 商品主键，可传多个"
)
args = parser.parse_args()

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import text

from tts_erp_v2.db.base import get_session_factory

IDS = args.spu_id
PKS = args.spu_pk
s = get_session_factory()()
try:
    print("db:", s.execute(text("select current_database()")).scalar())
    print("--- products ---")
    for r in s.execute(
        text(
            "select cp.id, cp.spu_id, cp.shop_pk, cp.title, sh.account_name, sh.shop_alias "
            "from commerce.products_spu cp join commerce.shops sh on sh.id = cp.shop_pk "
            "where cp.spu_id = any(cast(:ids as text[]))"
        ),
        {"ids": IDS},
    ).mappings():
        print(dict(r))
    print("--- procurement.manual_product_costs (全部历史) ---")
    rows = (
        s.execute(
            text(
                "select spu_pk, unit_cost, currency, valid_from, valid_to, created_by, created_at, note "
                "from procurement.manual_product_costs where spu_pk = any(cast(:pks as bigint[])) "
                "order by spu_pk, created_at"
            ),
            {"pks": PKS},
        )
        .mappings()
        .all()
    )
    print("count:", len(rows))
    for r in rows:
        print(dict(r))
    print("--- miaoshou.purchase_prices ---")
    rows = (
        s.execute(
            text(
                "select pp.* from miaoshou.purchase_prices pp "
                "join commerce.products_spu cp on cp.shop_pk = pp.shop_pk and cp.spu_id = pp.spu_id "
                "where cp.spu_id = any(cast(:ids as text[]))"
            ),
            {"ids": IDS},
        )
        .mappings()
        .all()
    )
    print("count:", len(rows))
    for r in rows:
        print(dict(r))
    print("--- 最近 6 小时导入批次 ---")
    for r in s.execute(
        text(
            "select date_trunc('minute', created_at) as minute, count(*) as n, max(created_by) as by "
            "from procurement.manual_product_costs where created_at > now() - interval '6 hours' "
            "group by 1 order by 1 desc"
        ),
        {},
    ).mappings():
        print(dict(r))
    print("--- miaoshou schema 里含 purchase/amount 的列 ---")
    for r in s.execute(
        text(
            "select table_schema, table_name, column_name from information_schema.columns "
            "where table_schema in ('miaoshou','procurement','commerce') "
            "and (column_name ilike '%purchase%' or column_name ilike '%amount%' or column_name ilike '%cost%') "
            "order by 1,2,3"
        ),
        {},
    ).mappings():
        print(dict(r))
finally:
    s.rollback()
    s.close()
