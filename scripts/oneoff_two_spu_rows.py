from __future__ import annotations

import argparse
import json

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
print("headers:", header)
for n, cells in enumerate(rows, 2):
    if all(c.value is None for c in cells):
        continue
    pid = "" if cells[2].value is None else str(cells[2].value).strip()
    if pid in target:
        print(
            json.dumps(
                {
                    "row": n,
                    "amount": cells[0].value,
                    "amount_kind": cells[0].data_type,
                    "shop": cells[1].value,
                    "spu": pid,
                },
                ensure_ascii=False,
                default=str,
            )
        )
wb.close()
