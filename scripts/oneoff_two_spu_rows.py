"""按商品查看采购表原始行，供离线诊断脚本共用。"""

from __future__ import annotations

import argparse
import json
import unicodedata
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation

from openpyxl import load_workbook


def normalized(value: object) -> str:
    return unicodedata.normalize("NFKC", "" if value is None else str(value)).strip()


@dataclass
class PurchaseRow:
    row: int
    amount: object
    amount_kind: str
    shop: str
    spu: str

    def numeric_amount(self) -> Decimal | None:
        if self.amount_kind in {"f", "e", "b"}:
            return None
        try:
            value = Decimal(normalized(self.amount))
        except InvalidOperation:
            return None
        return value if value.is_finite() and value < Decimal("1e16") else None


def purchase_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("xlsx", help="待核对的采购导入表路径")
    parser.add_argument(
        "--spu-id",
        nargs="+",
        required=True,
        type=normalized,
        help="平台商品 ID，可传多个",
    )
    return parser.parse_args()


def selected_rows(path: str, targets: list[str]) -> Iterator[PurchaseRow]:
    selected = set(targets)
    workbook = load_workbook(path, read_only=True, data_only=False, keep_links=False)
    try:
        sheet = workbook.worksheets[0]
        sheet.reset_dimensions()
        rows = sheet.iter_rows(max_col=256)
        headers = [normalized(c.value).rstrip(",，") for c in next(rows, ())]
        for field in ("产品ID", "采购金额(产品-RMB)"):
            if headers.count(field) != 1:
                raise ValueError(f"表头必须包含且仅包含一列：{field}")
        if headers.count("店铺名称") > 1:
            raise ValueError("店铺名称列重复")
        product_col = headers.index("产品ID")
        amount_col = headers.index("采购金额(产品-RMB)")
        shop_col = headers.index("店铺名称") if "店铺名称" in headers else None
        for number, cells in enumerate(rows, 2):
            product = normalized(cells[product_col].value)
            if product in selected:
                shop = normalized(cells[shop_col].value) if shop_col is not None else ""
                amount = cells[amount_col]
                yield PurchaseRow(number, amount.value, amount.data_type, shop, product)
    finally:
        workbook.close()


if __name__ == "__main__":
    args = purchase_args()
    for row in selected_rows(args.xlsx, args.spu_id):
        print(json.dumps(asdict(row), ensure_ascii=False, default=str))
