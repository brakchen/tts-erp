"""Source timestamps for the same authorized scope and read snapshot as profit."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from tts_erp_v2.analytics.spu_profitability._calendar import REPORTING_TIMEZONE
from tts_erp_v2.commerce.shop_access import authorized_shop_clause
from tts_erp_v2.db.models.commerce import ChannelAccount as Shop
from tts_erp_v2.db.models.plugin import AdSyncRun as Ad

from .operating import latest_batch


def source_status(
    session: Session,
    shop_pk: int | None,
    now: datetime,
    start: date | None,
    end: date | None,
) -> dict[str, object]:
    today = now.astimezone(REPORTING_TIMEZONE).date()
    batch = session.execute(latest_batch(now)).first()
    midnight = now.astimezone(REPORTING_TIMEZONE).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    basis = "missing"
    if batch:
        if batch.as_of_date == today:
            basis = "intraday"
        elif batch.cutoff_at == midnight:
            basis = "daily"
        else:
            basis = "previous_intraday"
    expiry = now - timedelta(minutes=90)
    result: dict[str, object] = {
        "basis": basis,
        "cutoff": batch.cutoff_at.isoformat() if batch else None,
        "stale": bool(batch and basis != "daily" and batch.cutoff_at < expiry),
    }
    if (end and end < today) or (start and start > today):
        return result
    stmt = (
        select(Shop.id, func.max(Ad.observed_at))
        .select_from(Shop)
        .outerjoin(
            Ad,
            (Ad.seller_id == Shop.shop_id)
            & (Ad.day == today)
            & (Ad.completed_at <= now)
            & (Ad.observed_at <= now)
            & Ad.superseded_at.is_(None)
            & (Ad.endpoint == "/oec_ads/shopping/v1/oec/stat/post_product_list"),
        )
        .where(Shop.platform == "tiktok", text(authorized_shop_clause()))
        .group_by(Shop.id)
    )
    if shop_pk is not None:
        stmt = stmt.where(Shop.id == shop_pk)
    rows = session.execute(stmt).all()
    stamps = [stamp for _, stamp in rows if stamp]
    result["ads"] = {
        "latest": max(stamps).isoformat() if stamps else None,
        "oldest": min(stamps).isoformat() if stamps else None,
        "missing": len(rows) - len(stamps),
        "stale": sum(stamp < expiry for stamp in stamps),
    }
    return result
