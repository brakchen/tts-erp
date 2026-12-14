from __future__ import annotations

import argparse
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
    print("--- package_items 列 ---")
    for r in s.execute(
        text(
            "select column_name, data_type from information_schema.columns where table_schema='miaoshou' and table_name='package_items' order by ordinal_position"
        ),
        {},
    ).mappings():
        print(dict(r))
    print("--- packages 列 ---")
    for r in s.execute(
        text(
            "select column_name, data_type from information_schema.columns where table_schema='miaoshou' and table_name='packages' order by ordinal_position"
        ),
        {},
    ).mappings():
        print(dict(r))
    print("--- purchase_prices 样例 ---")
    for r in s.execute(
        text("select * from miaoshou.purchase_prices order by id desc limit 3"), {}
    ).mappings():
        print(dict(r))
    print("--- purchase_order_raw_records 命中 ---")
    for spu in IDS:
        n = s.execute(
            text(
                "select count(*) from miaoshou.purchase_order_raw_records where payload::text like :p"
            ),
            {"p": f"%{spu}%"},
        ).scalar()
        print(spu, "raw purchase order rows ->", n)
    print("--- package_raw_records 命中 ---")
    for spu in IDS:
        n = s.execute(
            text(
                "select count(*) from miaoshou.package_raw_records where payload::text like :p"
            ),
            {"p": f"%{spu}%"},
        ).scalar()
        print(spu, "raw package rows ->", n)
    print("--- purchase_order_raw_records 总量与时间范围 ---")
    for r in s.execute(
        text(
            "select count(*) as n, min(captured_at) as first_at, max(captured_at) as last_at, count(distinct external_purchase_order_id) as orders from miaoshou.purchase_order_raw_records"
        ),
        {},
    ).mappings():
        print(dict(r))
finally:
    s.rollback()
    s.close()
