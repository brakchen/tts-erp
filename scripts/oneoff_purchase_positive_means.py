from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from oneoff_two_spu_rows import normalized, purchase_args, selected_rows


@dataclass
class Costs:
    total: Decimal = Decimal(0)
    positive: int = 0
    zero: int = 0
    blank: int = 0
    invalid: int = 0


args = purchase_args()
groups = defaultdict(Costs)
for row in selected_rows(args.xlsx, args.spu_id):
    costs = groups[row.spu, row.shop]
    amount = row.numeric_amount()
    if not normalized(row.amount):
        costs.blank += 1
    elif amount is None:
        costs.invalid += 1
    elif amount <= 0:
        costs.zero += 1
    else:
        costs.total += amount
        costs.positive += 1

print(
    "spu_id | shop | positive_rows | zero_rows | blank_rows | invalid_rows | mean_if_zero_ignored"
)
for (product, shop), costs in sorted(groups.items()):
    mean = None
    if costs.positive:
        mean = (costs.total / costs.positive).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP
        )
    print(
        product,
        shop,
        costs.positive,
        costs.zero,
        costs.blank,
        costs.invalid,
        mean,
        sep=" | ",
    )
for missing in sorted(set(args.spu_id) - {product for product, shop in groups}):
    print(missing, "| NOT IN FILE")
