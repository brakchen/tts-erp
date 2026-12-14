from __future__ import annotations

import argparse
from collections import defaultdict
from decimal import Decimal, InvalidOperation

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
stats = defaultdict(
    lambda: {
        "rows": 0,
        "blank": 0,
        "zero": 0,
        "pos": 0,
        "other": 0,
        "shops": set(),
        "zero_rows": [],
        "other_samples": [],
    }
)
for n, cells in enumerate(rows, 2):
    if all(c.value is None for c in cells):
        continue
    pid = "" if cells[pidx].value is None else str(cells[pidx].value).strip()
    if pid not in target:
        continue
    s = stats[pid]
    s["rows"] += 1
    shop = "" if cells[sidx].value is None else str(cells[sidx].value).strip()
    s["shops"].add(shop)
    amt = cells[aidx].value
    t = "" if amt is None else str(amt).strip()
    if not t:
        s["blank"] += 1
        continue
    try:
        d = Decimal(t)
    except InvalidOperation:
        s["other"] += 1
        s["other_samples"].append(t)
        continue
    if d <= 0:
        s["zero"] += 1
        if len(s["zero_rows"]) < 3:
            s["zero_rows"].append(n)
    else:
        s["pos"] += 1
print("spu_id | rows | blank | zero | positive | other | shops | zero_row_examples")
for pid in target:
    s = stats.get(pid)
    if not s:
        print(pid, "| NOT IN FILE")
        continue
    print(
        pid,
        "|",
        s["rows"],
        "|",
        s["blank"],
        "|",
        s["zero"],
        "|",
        s["pos"],
        "|",
        s["other"],
        "|",
        sorted(s["shops"]),
        "|",
        s["zero_rows"],
        "|",
        s["other_samples"][:2],
    )
wb.close()
