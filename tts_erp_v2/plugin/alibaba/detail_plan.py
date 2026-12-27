"""按插件已持有的单号提示详情缺口。不枚举账号订单，不改变 has-data 的存在性语义。"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.plugin import AlibabaOrder as O
from tts_erp_v2.db.models.plugin import AlibabaOrderDetail as D

from .refund_reconciliation import _claims, reconcile_order


def detail_plan(session: Session, account: str, ids: list[str]) -> dict:
    now = datetime.now(UTC)
    plan, recheck = [], []
    rows = session.execute(
        select(
            O.order_id,
            O.status,
            O.captured_at,
            O.order_entries,
            D.captured_at,
            D.logistics_bill_no,
            D.raw_payload["orderEntries"],
        )
        .outerjoin(D, (D.account_id == O.account_id) & (D.order_id == O.order_id))
        .where(O.account_id == account, O.order_id.in_(ids))
        .order_by(O.order_id)
    )
    for oid, status, listed, lines, detailed, bill, details in rows:
        result = reconcile_order(
            order_entries=lines,
            order_captured_at=listed,
            detail_payload={"orderEntries": details},
            detail_captured_at=detailed,
            cards=[],
        )
        # 同行一笔成功缺件数、另一笔在途时，整体为证据不足，仍须按号追踪在途申请。
        entries = (
            [e for e in lines if isinstance(e, dict)] if isinstance(lines, list) else []
        )
        pending = any(
            not claim.carried and claim.phase == "processing"
            for e in entries
            for claim in _claims(e)
        )
        carried = "stale_refund_evidence" in result["reasons"]
        active = status in {
            "waitbuyerreceive",
            "waitsellersend",
            "confirm_goods_but_not_fund",
            "send_goods_but_not_fund",
        }
        if carried or (
            (active or pending) and (not listed or listed < now - timedelta(days=1))
        ):
            recheck.append(oid)
        # 与正式对账复用同一行匹配和件数判断，不能拿别的行填补成功行。
        unresolved = {
            "missing_refund_count",
            "stale_detail",
            "refund_count_conflict",
        }.intersection(result["reasons"])
        if pending or unresolved or carried:
            reason, hours = "refund", 4
        elif active:
            reason, hours = "active", 24
            if (
                status in {"waitbuyerreceive", "send_goods_but_not_fund"}
                and not (bill or "").strip()
            ):
                hours = 6
            elif status == "waitbuyerreceive":
                hours = 48
        else:
            reason, hours = "history", None
        if not detailed or (
            hours is not None and detailed <= now - timedelta(hours=hours)
        ):
            plan.append({"orderId": oid, "reason": reason})
    return {"refreshPlan": plan, "recheckOrderIds": recheck}
