"""Shared, parameterized filters for intercepted request metadata and aggregates."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException, Query


@dataclass(frozen=True)
class CaptureFilters:
    clauses: tuple[str, ...]
    parameters: dict[str, Any]
    start: datetime | None
    end: datetime | None
    all_time: bool

    def where(self) -> tuple[str, dict[str, Any]]:
        clauses = list(self.clauses)
        parameters = dict(self.parameters)
        if self.start is not None:
            clauses.append("captured_at >= :from_date")
            parameters["from_date"] = self.start
        if self.end is not None:
            clauses.append("captured_at <= :to_date")
            parameters["to_date"] = self.end
        return "".join(f" AND {clause}" for clause in clauses), parameters


def _date_bound(value: str | None, *, end: bool) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        parsed = parsed.astimezone(UTC)
        if len(value) == 10 and end:
            parsed += timedelta(days=1) - timedelta(microseconds=1)
        return parsed
    except (ValueError, OverflowError) as error:
        raise HTTPException(422, "Invalid UTC capture date range") from error


def capture_filters(
    seller_id: str | None = None,
    endpoint_host: str | None = None,
    endpoint_path: str | None = None,
    is_whitelisted: bool | None = None,
    method: str | None = None,
    status_code: int | None = Query(None, alias="status"),
    has_error: bool | None = Query(None, alias="hasError"),
    from_date: str | None = Query(None, alias="from"),
    to_date: str | None = Query(None, alias="to"),
    all_time: bool = Query(False, alias="allTime"),
) -> CaptureFilters:
    start = _date_bound(from_date, end=False)
    end = _date_bound(to_date, end=True)
    if start is not None and end is not None and start > end:
        raise HTTPException(422, "Capture start must not follow end")
    clauses: list[str] = []
    parameters: dict[str, Any] = {}
    for column, value in (
        ("seller_id", seller_id), ("endpoint_host", endpoint_host),
        ("method", method), ("is_whitelisted", is_whitelisted),
        ("response_status", status_code),
    ):
        if value is not None and value != "":
            clauses.append(f"{column} = :{column}")
            parameters[column] = value
    if endpoint_path:
        clauses.append("strpos(endpoint_path, :endpoint_path) > 0")
        parameters["endpoint_path"] = endpoint_path
    if has_error is not None:
        clauses.append("error_type IS NOT NULL" if has_error else "error_type IS NULL")
    return CaptureFilters(tuple(clauses), parameters, start, end, all_time)
