"""Publish immutable Vietnam closing and intraday forecasts independently of settlement."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability._calendar import REPORTING_TIMEZONE
from tts_erp_v2.commerce.shop_access import authorized_shop_clause
from tts_erp_v2.db.models.commerce import ChannelAccount as Shop
from tts_erp_v2.db.models.integration import SyncJob
from tts_erp_v2.db.models.profit_forecast import ProfitForecastRun as Run

from .pricing import Prices, load_prices
from .records import Features, Forecast, LineCost, Manifest, Prediction
from .repository import save_forecast
from .serving import Bundle, load_bundle, score
from .settlement import _processing
from .snapshot import MOVE, Snapshot, outstanding

JOBS = ("tiktok.orders", "tiktok.after_sales", "tiktok.logistics", "tiktok.finance")


def _coverage(
    session: Session, model: Bundle, cut: datetime
) -> tuple[list[int], dict[str, datetime], set[int]]:
    authorized = list(
        session.scalars(
            select(Shop.id)
            .where(
                Shop.id.in_(model.shops),
                Shop.platform == "tiktok",
                text(authorized_shop_clause()),
            )
            .order_by(Shop.id)
        )
    )
    if not authorized:
        raise LookupError("model covers no active authorized shops")
    clean = (SyncJob.status == "succeeded") & (SyncJob.rows_failed == 0)
    ticks = (
        select(
            Shop.id,
            SyncJob.job_name,
            func.max(SyncJob.finished_at).filter(clean),
            func.max(SyncJob.finished_at).filter(~clean),
        )
        .select_from(Shop)
        .join(SyncJob, SyncJob.extra["shop_id"].astext == Shop.shop_id)
        .where(
            Shop.id.in_(authorized),
            SyncJob.job_name.in_(JOBS),
            SyncJob.started_at >= cut - timedelta(days=3),
            SyncJob.finished_at < cut,
        )
        .group_by(Shop.id, SyncJob.job_name)
    )
    marks = {}
    for shop, job, stamp, failure in session.execute(ticks):
        # Do not fall back to a clean tick from before a failed payment
        # refresh. Its PROCESSING header may already be known to be stale.
        if job == "tiktok.finance" and failure and (stamp is None or failure >= stamp):
            raise ValueError("incomplete finance sync at cutoff")
        if stamp is not None:
            marks[f"{job}/{shop}"] = stamp
    connected = set()
    for shop in authorized:
        for name, hours in (
            ("orders", 2),
            ("logistics", 2),
            ("finance", 6),
            ("after_sales", 2),
        ):
            seen = marks.get(f"tiktok.{name}/{shop}")
            if seen is not None and seen >= cut - timedelta(hours=hours):
                if name == "after_sales":
                    connected.add(shop)
            elif name != "after_sales":
                raise ValueError(f"missing recent {name} sync at cutoff")
    return authorized, marks, connected


def _predict(
    s: Snapshot, cut: datetime, prices: Prices, model: Bundle, connected: bool
) -> Prediction:
    t = s.times
    day = (cut - timedelta(microseconds=1)).astimezone(REPORTING_TIMEZONE).date()

    def age(name: str) -> int:
        return (
            (day - t[name].astimezone(REPORTING_TIMEZONE).date()).days
            if name in t
            else -1
        )

    codes = set(s.tracking)
    flags = set(s.flags)
    gmv = sum(qty * unit for _, _, qty, unit in s.lines)
    if gmv <= 0 and not s.bill:
        raise ValueError("unbilled order has no positive GMV")
    single_return = all(qty == 1 and line in s.returned for line, _, qty, _ in s.lines)
    all_returned = all(line in s.returned for line, _, _, _ in s.lines)
    review = "cancelled" in t or bool(codes & {80101, 110101}) or s.refunded
    if s.refunded:
        stage = "REFUND" if single_return or s.refund >= gmv else "PARTIAL"
    elif review:
        stage = "CANCEL" if "overseas" in t else "LOCAL"
    elif "delivered" in t:
        stage = "SIGNED"
    elif "returning" in t:
        stage = "RETURN"
    elif "repeated" in t:
        stage = "REPEAT"
    elif "failed" in t:
        stage = "FAIL"
    elif "overseas" in t:
        stage = "OVER"
    elif codes & MOVE:
        stage = "DOM"
    else:
        stage = "WAIT" if "dispatched" in t else "PRE"
    lines = []
    for pk, spu, qty, _ in s.lines:
        unit, source, version = prices.cost(s.shop_pk, spu)
        if source in ("default", "shop_median"):
            flags.add("fallback_cost")
        lines.append(
            LineCost(
                line_pk=pk,
                spu_pk=spu,
                qty=qty,
                unit_cost_cny=unit,
                source=source,
                version=version,
            )
        )
    sources = {line.source for line in lines}
    if age("created") > 21:
        flags.add("over_21_days")
    if "delivered" in t and 50101 not in codes:
        flags.add("delivery_timestamp_proxy")
    connected = connected and "case_history_missing" not in flags
    if not connected:
        flags.add("claims_incomplete")
    if s.shop_pk not in prices.fees:
        flags.add("fallback_fee")
    params = {
        "gmv_vnd": gmv,
        "all_returned": int(all_returned),
        "claims_seen": len(s.claims),
    }
    signals = list(s.signals)
    pending_full_refund = False
    if s.bill:
        flags.update(s.bill.reason_codes)
        signals.extend(s.bill.signals)
        params["statement_refund_vnd"] = s.bill.refund_vnd
        if s.success_refund:
            params["success_refund_vnd"] = s.success_refund
            pending_full_refund = (
                "cancelled" not in t
                and "unpriced_refund" not in flags
                and gmv > 0
                and s.refund >= gmv
                and s.bill.refund_vnd < s.refund
                and _processing(s.bill)
            )
    features = Features(
        day_age=age("created"),
        sent_age=age("dispatched"),
        overseas_age=age("overseas"),
        fail_age=age("failed"),
        repeat_age=age("repeated"),
        return_age=age("returning"),
        last_age=(
            day - max(s.tracking.values()).astimezone(REPORTING_TIMEZONE).date()
        ).days
        if codes
        else -1,
        weekday=s.created.astimezone(REPORTING_TIMEZONE).weekday(),
        action_codes=tuple(sorted(codes)),
        review=review,
        connected=connected,
        claim_live=any(active for _, active in s.claims),
        claim_seen_at=min((seen for seen, _ in s.claims), default=None),
        refund_ratio=s.refund / gmv if gmv else Decimal(0),
        fee_rate=prices.fees.get(s.shop_pk, Decimal("0.308")),
        qty=sum(line.qty for line in lines),
        lines=tuple(lines),
        cost_source=next(iter(sources)) if len(sources) == 1 else "mixed",
        mature_orders=model.shops[s.shop_pk].support,
        routing_reason="pending",
        parameters=params,
        event_times=t,
        signals=tuple(signals),
        quality_flags=tuple(sorted(flags)),
        transaction_pks=s.bill.transaction_pks if s.bill else (),
        statement_sha256=s.bill.source_sha256 if s.bill else None,
    )
    return score(
        model,
        day=day,
        shop_pk=s.shop_pk,
        order_pk=s.order_pk,
        stage=stage,
        signed_age=age("delivered"),
        features=features,
        gmv_cny=gmv / prices.fx,
        cost_cny=sum(line.qty * line.unit_cost_cny for line in lines),
        fx=prices.fx,
        statement_vnd=s.bill.net_vnd if s.bill else None,
        pending_full_refund=pending_full_refund,
    )


def run_daily(
    session: Session,
    *,
    now: datetime,
    model_path: Path,
    expected_sha256: str,
    intraday: bool = False,
) -> dict[str, Any]:
    """Called hourly in an outer transaction. Never replace a published T-1 batch."""
    if now.utcoffset() is None:
        raise ValueError("timezone required")
    local = now.astimezone(REPORTING_TIMEZONE)
    cut = datetime.combine(local.date(), time.min, REPORTING_TIMEZONE)
    day = cut.date() - timedelta(days=1)
    key = uuid5(NAMESPACE_URL, f"tts-erp/outstanding-profit/production_daily/{day}")
    tag = "production_daily"
    if intraday:
        tag = "production_intraday"
        day = local.date()
        # Freeze the actual observation instant, even on retries within an hour.
        cut = local
        if cut.time() == time.min:
            return {
                "as_of_date": day.isoformat(),
                "run_id": None,
                "inserted": False,
                "order_count": 0,
            }
        key = uuid5(
            NAMESPACE_URL, f"tts-erp/outstanding-profit/{tag}/{day}/{local.hour}"
        )
    session.execute(
        select(
            func.pg_advisory_xact_lock(140152 if intraday else 140151, day.toordinal())
        )
    )
    saved = session.get(Run, key)
    result = {"as_of_date": day.isoformat(), "run_id": str(key), "inserted": False}
    if saved is not None:
        if (
            saved.as_of_date != day
            or saved.valuation_basis != "as_of"
            or tag not in saved.manifest["data_flags"]
        ):
            raise ValueError("conflicting daily batch")
        return {**result, "order_count": saved.order_count}
    bundle = load_bundle(model_path, expected_sha256)
    available = max(bundle.fit_cutoff, bundle.price_time)
    if available > cut:
        # On first installation a valid model can predate this tick but
        # postdate the last close. Do not publish a zero or backdate prices.
        # A replacement that strands an existing series must still alert.
        if (
            not intraday
            and available < now
            and session.scalar(
                select(Run.run_id)
                .where(Run.manifest["data_flags"].op("?")("production_daily"))
                .limit(1)
            )
            is None
        ):
            return {
                **result,
                "run_id": None,
                "order_count": 0,
                "pending_first_close": True,
            }
        raise ValueError("model was trained with later evidence")
    shops, marks, connected = _coverage(session, bundle, cut)
    prices = load_prices(session, shops, cut)
    marks["fx"] = prices.fx_at
    flags = {tag}
    if set(shops) != connected:
        flags.add("claims_incomplete")
    pool = outstanding(session, shops, cut)
    rows = tuple(_predict(s, cut, prices, bundle, s.shop_pk in connected) for s in pool)
    if any("fallback_cost" in r.features.quality_flags for r in rows):
        flags.add("fallback_cost_lines")
    digest = sha256()
    for r in rows:
        digest.update(
            r.model_dump_json(exclude={"candidates", "selected_model"}).encode()
        )
        digest.update(b"\n")
    code = sha256()
    for module in (
        "pricing",
        "snapshot",
        "serving",
        "daily",
        "settlement",
        "records",
        "repository",
    ):
        code.update(
            Path(__file__)
            .with_name(module + ".py")
            .read_bytes()
            .replace(b"\r\n", b"\n")
        )
    manifest = Manifest(
        source_sha256=digest.hexdigest(),
        model_sha256=expected_sha256,
        code_version="sha256:" + code.hexdigest(),
        cost_version=prices.cost_version,
        fx_version=prices.fx_version,
        fit_cutoff_at=bundle.fit_cutoff,
        source_watermarks=marks,
        stress_rate=bundle.stress_rate,
        shop_pks=tuple(shops),
        data_flags=tuple(sorted(flags)),
    )
    batch = Forecast(
        run_id=key,
        as_of_date=day,
        cutoff_at=cut,
        model_version=bundle.version,
        strategy=bundle.strategy,
        valuation_basis="as_of",
        cost_as_of=cut,
        manifest=manifest,
        orders=rows,
    )
    return {
        **result,
        "order_count": len(rows),
        "inserted": save_forecast(session, batch),
    }
