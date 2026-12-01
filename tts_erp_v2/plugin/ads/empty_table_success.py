"""Empty-table success flag for plugin.ad_raw_log.

The historical availability filter (analytics.spu_deterioration_alert)
treated a dump as an empty successful daily observation when:

* kind = daily
* HTTP status is 2xx
* response_body.body is a JSON object
* body.code equals JSON number 0 (SQL: body->'code' = '0'::jsonb)
* body.data is an object and body.data.table equals an empty JSON array

This module is the single Python implementation of that predicate. The
write path stores the result on ad_raw_log.empty_table_success; the read
path must use the column and must not scan response_body. Non-daily rows,
or daily rows whose body cannot be inspected, return None.
"""

from __future__ import annotations

from typing import Any


def compute_empty_table_success(
    kind: str | None,
    response_status: int | None,
    response_body: Any,
) -> bool | None:
    """Return True/False when the historical JSON predicate can be judged.

    None means not daily, or the body/status is missing or mistyped so the
    old SQL filter could not evaluate the success shape.
    """
    if kind != "daily":
        return None
    if not isinstance(response_status, int):
        return None
    is_2xx = 200 <= response_status < 300

    body = response_body.get("body") if isinstance(response_body, dict) else None
    if not isinstance(body, dict):
        return False if not is_2xx else None
    if not is_2xx:
        return False
    if "code" not in body:
        return None
    code = body["code"]
    # '0'::jsonb is JSON number 0, not the string "0". bool is a subclass
    # of int in Python, so reject True/False explicitly.
    code_is_zero = (
        isinstance(code, (int, float)) and not isinstance(code, bool) and code == 0
    )
    if not code_is_zero:
        return False
    data = body.get("data")
    if not isinstance(data, dict) or "table" not in data:
        return None
    table = data["table"]
    if not isinstance(table, list):
        return None
    return table == []
