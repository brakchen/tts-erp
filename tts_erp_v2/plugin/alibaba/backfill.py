"""全量历史详情补采计划。游标只负责分页，不代替插件的采集回执。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.plugin import AlibabaOrder, AlibabaOrderDetail, PluginLog
from tts_erp_v2.plugin.alibaba.repository import has_data_bulk

_ACTIVE_STATUSES = {
    "waitbuyerreceive",
    "waitsellersend",
    "confirm_goods_but_not_fund",
    "send_goods_but_not_fund",
}


def backfill_plan(
    session: Session,
    *,
    account_id: str,
    cursor: str,
    limit: int,
) -> dict:
    detail_exists = select(AlibabaOrderDetail.id).where(
        AlibabaOrderDetail.account_id == account_id,
        AlibabaOrderDetail.order_id == AlibabaOrder.order_id,
    )
    recent_failure = select(PluginLog.id).where(
        PluginLog.seller_id == account_id,
        PluginLog.plugin_name == "alibaba-sync",
        PluginLog.context["domain"].astext == "backfill_result",
        PluginLog.context["order_id"].astext == AlibabaOrder.order_id,
        PluginLog.context["success"].astext == "false",
        PluginLog.received_at >= datetime.now(UTC) - timedelta(minutes=30),
    )
    query = (
        select(AlibabaOrder.order_id, AlibabaOrder.status)
        .where(
            AlibabaOrder.account_id == account_id,
            AlibabaOrder.order_id > cursor,
            ~detail_exists.exists(),
            ~recent_failure.exists(),
        )
        .order_by(AlibabaOrder.order_id)
        .limit(limit + 1)
    )
    rows = session.execute(query).all()
    page = rows[:limit]
    has_more = len(rows) > limit
    return {
        "tasks": [
            {
                "orderId": row.order_id,
                "reason": "active" if row.status in _ACTIVE_STATUSES else "history",
            }
            for row in page
        ],
        "nextCursor": page[-1].order_id if has_more else "",
        "hasMore": has_more,
    }


class BackfillDetailMissingError(ValueError):
    pass


def record_backfill_results(
    session: Session,
    *,
    account_id: str,
    results: list[Any],
    collector: dict[str, str],
) -> int:
    success_ids = [result.orderId for result in results if result.success]
    if success_ids:
        covered = has_data_bulk(
            session,
            account_id=account_id,
            domain="order_details",
            ids=success_ids,
        )
        if not all(covered.values()):
            raise BackfillDetailMissingError
    now = datetime.now(UTC)
    for result in results:
        message = " ".join(str(result.message or "").split())[:200]
        context = {
            "domain": "backfill_result",
            "order_id": result.orderId,
            "success": result.success,
            "error_class": None if result.success else result.errorClass,
            "message": message,
            "attempt": result.attempt,
            "collector": collector,
        }
        session.add(
            PluginLog(
                seller_id=account_id,
                advertiser_id="",
                plugin_version="alibaba-sync-v1",
                plugin_name="alibaba-sync",
                level="info" if result.success else "warn",
                message=(
                    f"backfill_result order_id={result.orderId} "
                    f"success={str(result.success).lower()} "
                    f"error={result.errorClass or '-'}"
                ),
                context=context,
                occurred_at=now,
            )
        )
    return len(results)
