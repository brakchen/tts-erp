"""Partition existing fact reads by shop-local windows on the same snapshot."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy.orm import Session

from . import _query_reader
from ._query_reader import ReadQuery


def read_shop_windows(
    session: Session,
    queries: Mapping[str, ReadQuery],
    *,
    catalog: Sequence[Mapping[str, Any]],
    windows: Mapping[int, Mapping[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Reuse fact SQL; disjoint shops keep order deduplication additive.

    Per-SPU rows are concatenated. Only the order/refund scope counters are
    summed here; existing formula owners still calculate every business ratio.
    Costs, fees and other window-independent reads remain a single query.
    """
    scoped_names = {"ads", "ad_status", "sales", "row_status", "refunds", "projection", "orders"}
    batch: dict[str, ReadQuery] = {}
    partitions: dict[str, list[str]] = {}
    by_shop: dict[int, set[int]] = {}
    sellers: dict[int, str] = {}
    for item in catalog:
        shop_pk = int(item["shop_pk"])
        by_shop.setdefault(shop_pk, set()).add(int(item["spu_pk"]))
        sellers[shop_pk] = str(item["shop_id"])
    for name, query in queries.items():
        id_key = "selected_pks" if "selected_pks" in query.params else "pks"
        if name not in scoped_names or id_key not in query.params:
            batch[name] = query
            continue
        partitions[name] = []
        selected = set(query.params[id_key])
        for shop_pk, pks in by_shop.items():
            selected_pks = sorted(selected & pks)
            if not selected_pks:
                continue
            window = windows[shop_pk]
            params = {**query.params, id_key: selected_pks}
            if "selected_seller_ids" in params:
                params["selected_seller_ids"] = [sellers[shop_pk]]
            if name == "projection":
                params.update({key: window[key] for key in (
                    "current_start", "current_end", "projection_target_start", "projection_target_end",
                    "projection_sample_start", "projection_sample_end", "projection_as_of_end",
                )})
            else:
                params.update(ws=window["current_start"], we=window["current_end"])
            key = f"{name}:shop:{shop_pk}"
            batch[key] = ReadQuery(query.statement, params)
            partitions[name].append(key)
    results = _query_reader.read_batch(session, batch)
    output = {name: results.get(name, []) for name in queries if name not in partitions}
    for name, keys in partitions.items():
        rows = [row for key in keys for row in results.get(key, [])]
        if rows and "pks" in queries[name].params:
            output[name] = [{column: sum(row[column] or 0 for row in rows) for column in rows[0]}]
        else:
            output[name] = rows
    return output
