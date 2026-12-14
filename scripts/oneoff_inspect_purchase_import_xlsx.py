from __future__ import annotations

from collections import defaultdict

from oneoff_two_spu_rows import normalized, purchase_args, selected_rows

args = purchase_args()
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
for row in selected_rows(args.xlsx, args.spu_id):
    s = stats[row.spu]
    s["rows"] += 1
    s["shops"].add(row.shop)
    amount = row.numeric_amount()
    if not normalized(row.amount):
        s["blank"] += 1
    elif amount is None:
        s["other"] += 1
        s["other_samples"].append(normalized(row.amount))
    elif amount <= 0:
        s["zero"] += 1
        if len(s["zero_rows"]) < 3:
            s["zero_rows"].append(row.row)
    else:
        s["pos"] += 1
print("spu_id | rows | blank | zero | positive | other | shops | zero_row_examples")
for pid in args.spu_id:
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
