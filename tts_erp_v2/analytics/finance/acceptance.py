"""迁移核对。传入同一只读 REPEATABLE READ 会话和已授权的全部目标店铺。"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

from .queries import Scope, build

_ROLLUPS = {
    "statement_check": """
SELECT currency,payment_status,link_state,check_state,count(*) bills,
       count(*) FILTER (WHERE header_formula_delta IS DISTINCT FROM 0) header_flags,
       sum(settlement_amount) header_net,sum(detail_net) known_detail_net,sum(delta) comparable_delta
FROM data GROUP BY 1,2,3,4 ORDER BY 1,2,3,4""",
    "payout_check": """
SELECT settlement_currency,check_state,count(*) payouts,count(*) FILTER (WHERE open_bills>0) open_groups,
       sum(delta) comparable_delta,sum(abs(delta)) absolute_delta
FROM data GROUP BY 1,2 ORDER BY 1,2""",
    "transactions": """
SELECT currency,transaction_type,payment_status,count(*) transactions,
       count(*) FILTER (WHERE formula_delta IS DISTINCT FROM 0) AS formula_flags,
       count(*) FILTER (WHERE field_count<>53) AS inspect_shape,
       count(*) FILTER (WHERE transaction_type='ORDER' AND order_pk IS NULL) AS order_missing,
       count(*) FILTER (WHERE adjustment_order_id IS NOT NULL AND adjustment_order_pk IS NULL) AS adjustment_missing,
       count(*) FILTER (WHERE settlement_amount IS NULL) AS net_missing,
       count(*) FILTER (WHERE settlement_amount=0) AS net_zero,sum(settlement_amount) known_net
FROM data GROUP BY 1,2,3 ORDER BY 1,2,3""",
    "orders": """
SELECT currency,count(*) AS orders,count(*) FILTER (WHERE paid_count>0 AND processing_count>0) mixed,
       count(*) FILTER (WHERE other_count>0 OR missing_count>0) inspect_orders,
       sum(paid_net) known_paid_net,sum(processing_net) known_processing_net
FROM data GROUP BY 1 ORDER BY 1""",
}


def audit(session: Session, shop_pks: tuple[int, ...], *, as_of=None):
    scope = Scope(shop_pks, as_of=as_of)
    counts, result = {}, {}
    for name in ("payouts", "statements", "transactions", "components"):
        source, args = build(name, scope)
        metric = (
            "coalesce(sum(present_count),0)" if name == "components" else "count(*)"
        )
        sql = f"WITH data AS ({source}) SELECT {metric} FROM data"
        counts[name] = int(session.execute(text(sql), args).scalar_one())
    for name, rollup in _ROLLUPS.items():
        source, args = build(name, scope)
        sql = f"WITH data AS ({source}) {rollup}"
        result[name] = [dict(r) for r in session.execute(text(sql), args).mappings()]
    return {"counts": counts, **result}
