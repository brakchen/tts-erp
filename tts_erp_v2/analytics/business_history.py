"""Refresh complete historical shop days off the HTTP path. Today stays live."""
from __future__ import annotations

import json
from dataclasses import asdict
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import text

from tts_erp_v2.db.constants import FINANCE_NEXT_READ

from .forecast_audit.operating import latest_batch
from .forecast_audit.quality import ForecastTotal
from .shop_comparison import Facts, read_shop_days
from .spu_profitability import (
    REPORTING_TIMEZONE,
    consistent_read_snapshot,
    conversion_rates,
    reporting_timezone,
)


def _basis(session, now, rates):
    run = session.execute(latest_batch(now)).first()
    return json.dumps(["next-v1" if FINANCE_NEXT_READ else "v1", str(run.run_id) if run else None, *map(str, rates)])


def encode(days):
    return json.dumps({str(day): asdict(fact) for day, fact in days.items()
                       if day is not None}, default=str)


def decode(raw):
    def restore(record):
        return {k: Decimal(v) if isinstance(v, str) else v for k, v in record.items()}

    return {date.fromisoformat(key): Facts(**{
        **restore(row), "forecast": ForecastTotal(**restore(row["forecast"])),
    }) for key, row in raw.items()}


def refresh(factory):
    from .cockpit import _shop_rows, authorized_shop_clause

    with factory() as session, consistent_read_snapshot(session) as now:
        shops = _shop_rows(session, shop_pk=None, authorized=authorized_shop_clause("s"))
        rates = conversion_rates(session)
        basis = _basis(session, now, rates)
        today = now.astimezone(REPORTING_TIMEZONE).date()
        rows = []
        for shop in shops:
            pk = int(shop["shop_pk"])
            days = read_shop_days(session, shop, start=None, end=today - timedelta(days=1),
                                  zone=reporting_timezone(session, shop_pk=pk), now=now, rates=rates)
            rows.append({"pk": pk, "now": now, "basis": basis, "daily": encode(days)})
    if rows:
        with factory() as session, session.begin():
            session.execute(text("""
                INSERT INTO analytics.bi_business_history AS h
                    (shop_pk, calculated_at, basis, daily)
                VALUES (:pk, :now, :basis, CAST(:daily AS jsonb))
                ON CONFLICT (shop_pk) DO UPDATE SET calculated_at = excluded.calculated_at,
                    basis = excluded.basis, daily = excluded.daily
                WHERE h.calculated_at < excluded.calculated_at
            """), rows)


def load(session, pks, now: datetime, rates, start, end):
    today = now.astimezone(REPORTING_TIMEZONE).date()
    if not pks or (start and start >= today):
        return {}, None
    if not session.scalar(text("SELECT to_regclass('analytics.bi_business_history') IS NOT NULL")):
        return {}, None
    rows = session.execute(text("""
        SELECT shop_pk, calculated_at, daily FROM analytics.bi_business_history
        WHERE shop_pk = ANY(CAST(:pks AS bigint[])) AND basis = :basis
        AND calculated_at BETWEEN :since AND :now
    """), {"pks": pks, "basis": _basis(session, now, rates),
               "since": now-timedelta(minutes=15), "now": now}).all()
    if len(rows) != len(pks) or len({r.calculated_at for r in rows}) != 1:
        return {}, None
    stamp = rows[0].calculated_at
    if stamp.astimezone(REPORTING_TIMEZONE).date() != today:
        return {}, None
    return {r.shop_pk: {d: v for d, v in decode(r.daily).items()
                        if (not start or d >= start) and (not end or d <= end)}
            for r in rows}, stamp
