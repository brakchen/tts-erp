from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from collections import Counter
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("xlsx", help="待核对的采购导入表路径")
parser.add_argument("--spu-id", nargs="+", required=True, help="平台商品 ID，可传多个")
parser.add_argument("--module", required=True, help="待对比的采购导入模块文件路径")
args = parser.parse_args()

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tts_erp_v2.db.base import get_session_factory

spec = importlib.util.spec_from_file_location("ppi_new", args.module)
m = importlib.util.module_from_spec(spec)
sys.modules["ppi_new"] = m
spec.loader.exec_module(m)

TARGET = set(args.spu_id)

with open(args.xlsx, "rb") as cost_file:
    content = cost_file.read()
parsed = m.parse_cost_file(content)
s = get_session_factory()()
try:
    preview = m.preview_cost_import(s, content, parsed)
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
    print("issue reasons:", dict(Counter(i["reason"] for i in preview["issues"])))
    print("--- 指定 SPU 的可导入结果 ---")
    for it in preview["items"]:
        if it["spuId"] in TARGET:
            print(
                "ITEM",
                json.dumps(
                    {
                        k: it[k]
                        for k in (
                            "spuId",
                            "shopName",
                            "sampleCount",
                            "unitCost",
                            "previousCost",
                        )
                    },
                    ensure_ascii=False,
                ),
            )
    print("--- 指定 SPU 的商品级 issue ---")
    for i in preview["issues"]:
        if i.get("spuId") in TARGET and i["row"] is None:
            print("PRODUCT_ISSUE", json.dumps(i, ensure_ascii=False))
finally:
    s.rollback()
    s.close()
