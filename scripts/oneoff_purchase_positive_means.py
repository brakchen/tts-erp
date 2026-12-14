from __future__ import annotations

import argparse
from collections import defaultdict
from decimal import Decimal

from openpyxl import load_workbook

parser = argparse.ArgumentParser()
parser.add_argument("xlsx", help="待核对的采购导入表路径")
parser.add_argument("--spu-id", nargs="+", required=True, help="平台商品 ID，可传多个")
args = parser.parse_args()

target = args.spu_id
wb = load_workbook(args.xlsx, read_only=True, data_only=False)
ws = wb.worksheets[0]
rows = ws.iter_rows(max_col=3)
header = [("" if c.value is None else str(c.value)).strip() for c in next(rows, ())]
aidx, sidx, pidx = (
    header.index("采购金额(产品-RMB)"),
    header.index("店铺名称"),
    header.index("产品ID"),
)
acc = defaultdict(
    lambda: {"n": 0, "total": Decimal(0), "zero": 0, "blank": 0, "shop": ""}
)
for cells in rows:
    if all(c.value is None for c in cells):
        continue
    pid = "" if cells[pidx].value is None else str(cells[pidx].value).strip()
    if pid not in target:
        continue
    a = acc[pid]
    shop = "" if cells[sidx].value is None else str(cells[sidx].value).strip()
    if shop:
        a["shop"] = shop
    t = "" if cells[aidx].value is None else str(cells[aidx].value).strip()
    if not t:
        a["blank"] += 1
        continue
    d = Decimal(t)
    if d <= 0:
        a["zero"] += 1
        continue
    a["n"] += 1
    a["total"] += d
print("spu_id | shop | positive_rows | zero_rows | blank_rows | mean_if_zero_ignored")
for pid in target:
    a = acc[pid]
    mean = (a["total"] / a["n"]).quantize(Decimal("0.0001")) if a["n"] else None
    print(pid, "|", a["shop"], "|", a["n"], "|", a["zero"], "|", a["blank"], "|", mean)
wb.close()
