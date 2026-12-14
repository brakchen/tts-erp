from __future__ import annotations

import argparse
import importlib.util
import sys
from io import BytesIO
from pathlib import Path

from openpyxl import Workbook

parser = argparse.ArgumentParser()
parser.add_argument("module", help="待验证的采购导入模块文件路径")
args = parser.parse_args()

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
path = args.module
spec = importlib.util.spec_from_file_location("ppi_under_test", path)
m = importlib.util.module_from_spec(spec)
sys.modules["ppi_under_test"] = m
spec.loader.exec_module(m)


def xlsx(rows):
    wb = Workbook()
    ws = wb.active
    ws.append(["采购金额(产品-RMB)", "店铺名称", "产品ID"])
    for r in rows:
        ws.append(r)
    b = BytesIO()
    wb.save(b)
    wb.close()
    return b.getvalue()


parsed = m.parse_cost_file(
    xlsx(
        [
            ["0.1", "TEST shop", "TEST_product"],
            ["0.2", "TEST shop", "TEST_product"],
            [None, "TEST shop", "TEST_product"],
            [0, "TEST shop", "TEST_zero"],
            ["=1+2", "TEST shop", "TEST_formula"],
        ]
    )
)
checks = [
    ("total_rows==5 且 blank==1", parsed.total_rows == 5 and parsed.blank_rows == 1),
    (
        "有效行仍聚合成 0.3 / 2 条",
        str(parsed.groups[0].total) == "0.3" and parsed.groups[0].count == 2,
    ),
    ("无效行不计入分组计数", [g.count for g in parsed.groups[1:]] == [0, 0]),
    (
        "行级 issue 文案",
        [i["reason"] for i in parsed.issues] == ["采购金额必须为正数；该行已跳过"] * 2,
    ),
]
for name, ok in checks:
    print(("PASS " if ok else "FAIL ") + name)
print("RESULT:", "GREEN" if all(ok for _, ok in checks) else "RED")
sys.exit(0 if all(ok for _, ok in checks) else 1)
