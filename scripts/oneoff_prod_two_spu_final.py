from __future__ import annotations

import argparse
import sys
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--spu-id", nargs="+", required=True, help="平台商品 ID，可传多个")
parser.add_argument("--title", nargs="*", default=[], help="附加搜索的商品标题片段")
args = parser.parse_args()

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import text

from tts_erp_v2.db.base import get_session_factory

s = get_session_factory()()
try:
    print("db:", s.execute(text("select current_database()")).scalar())
    for frag in args.title + args.spu_id:
        n = s.execute(
            text(
                "select count(*) from miaoshou.purchase_order_raw_records where payload::text like :p"
            ),
            {"p": f"%{frag}%"},
        ).scalar()
        print("purchase records containing", frag, "->", n)
    print("--- 指定 SPU 的包裹行（全部） ---")
    for r in s.execute(
        text(
            "select pi.platform_product_id, p.platform_order_sn, p.source_created_at, pi.quantity, pi.title "
            "from miaoshou.package_items pi join miaoshou.packages p on p.id = pi.package_id "
            "where pi.platform_product_id = any(cast(:ids as text[])) "
            "order by pi.platform_product_id, p.source_created_at"
        ),
        {"ids": args.spu_id},
    ).mappings():
        print(dict(r))
finally:
    s.rollback()
    s.close()
