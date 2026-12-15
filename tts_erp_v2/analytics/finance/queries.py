"""TikTok 财务直查示例。调用方负责鉴权、事务和会话生命周期。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session


@dataclass(frozen=True)
class Scope:
    shop_pks: tuple[int, ...]  # 必须已在服务端验证店铺权限
    as_of: datetime | None = None
    start: datetime | None = None
    end: datetime | None = None
    order_pks: tuple[int, ...] | None = None

    def __post_init__(self):
        if not self.shop_pks or any(
            type(x) is not int or x <= 0 for x in self.shop_pks
        ):
            raise ValueError("需要已授权店铺")
        if self.order_pks is not None and any(
            type(x) is not int or x <= 0 for x in self.order_pks
        ):
            raise ValueError("无效订单主键")
        for x in (self.as_of, self.start, self.end):
            if x is not None and x.utcoffset() is None:
                raise ValueError("时间必须含时区")
        if self.start and self.end and self.start >= self.end:
            raise ValueError("起始时间须早于结束时间")


_LINK = """
SELECT s.*, p.id AS payout_version_id, p.status AS payout_status,
 CASE WHEN s.external_payout_id IS NULL THEN 'NO_REFERENCE'
      WHEN p.id IS NULL THEN 'WAITING' ELSE 'LINKED' END AS link_state
FROM stmt_current s LEFT JOIN payout_current p USING(shop_pk,external_payout_id)
"""
_DETAIL = """
WITH f AS (
 SELECT s.shop_pk,s.external_statement_id,s.statement_time,s.payment_status,
        t.*,
        max(c.amount) FILTER (WHERE component_code='SETTLEMENT') AS settlement_amount,
        max(c.amount) FILTER (WHERE component_code='REVENUE') AS revenue_amount,
        max(c.amount) FILTER (WHERE component_code='FEE') AS fee_amount,
        max(c.amount) FILTER (WHERE component_code='ADJUSTMENT') AS adjustment_amount,
        max(c.amount) FILTER (WHERE component_code='CUSTOMER_REFUND') AS customer_refund_amount,
        max(c.amount) FILTER (WHERE component_code='SHIPPING_COST') AS shipping_cost_amount,
        count(c.component_code) AS field_count
 FROM selected_bills s JOIN finance_next.settlement_transactions t ON t.statement_version_id=s.id
 LEFT JOIN finance_next.settlement_components c ON c.transaction_id=t.id
 GROUP BY s.shop_pk,s.external_statement_id,s.statement_time,s.payment_status,t.id
)
SELECT f.*,o.id AS order_pk,a.id AS adjustment_order_pk,
       settlement_amount-revenue_amount-fee_amount-adjustment_amount AS formula_delta
FROM f
LEFT JOIN commerce.sales_orders o ON f.transaction_type='ORDER'
 AND o.shop_pk=f.shop_pk AND o.order_id=f.external_order_id
LEFT JOIN commerce.sales_orders a ON a.shop_pk=f.shop_pk AND a.order_id=f.adjustment_order_id
"""
_CHECK_STATEMENT = """
WITH grouped AS (
 SELECT statement_version_id, count(*) AS n,count(settlement_amount) AS priced,
   sum(settlement_amount) AS tx_sum,
   count(*) FILTER (WHERE formula_delta IS DISTINCT FROM 0) AS formula_issues
 FROM tx_detail GROUP BY statement_version_id
)
SELECT s.id,s.shop_pk,s.external_statement_id,s.currency,s.payment_status,s.link_state,
 s.settlement_amount,s.details_verified,s.detail_count,coalesce(g.n,0) AS actual_count,
 coalesce(g.priced,0) AS priced_count,g.formula_issues,
 s.settlement_amount-s.revenue_amount-s.fee_amount-s.adjustment_amount AS header_formula_delta,
 CASE WHEN s.details_verified AND g.n=s.detail_count AND g.priced=g.n THEN g.tx_sum END AS detail_net,
 CASE WHEN s.details_verified AND g.n=s.detail_count AND g.priced=g.n THEN s.settlement_amount-g.tx_sum END AS delta,
 CASE WHEN NOT s.details_verified THEN 'UNVERIFIED'
      WHEN s.detail_count<>coalesce(g.n,0) THEN 'COUNT_MISMATCH'
      WHEN g.n IS NULL THEN 'NO_DETAILS'
      WHEN s.settlement_amount IS NULL OR g.priced<>g.n THEN 'MISSING_AMOUNT'
      WHEN s.settlement_amount<>g.tx_sum THEN 'AMOUNT_MISMATCH'
      ELSE 'MATCH' END AS check_state
FROM selected_bills s LEFT JOIN grouped g ON g.statement_version_id=s.id
"""
_CHECK_PAYOUT = """
WITH bills AS (
 SELECT payout_version_id,count(*) AS n,count(settlement_amount) AS priced,
   min(currency) AS lo,max(currency) AS hi,sum(settlement_amount) AS total,
   count(*) FILTER (WHERE payment_status IS DISTINCT FROM 'PAID') AS open_bills
 FROM bills_current WHERE payout_version_id IS NOT NULL GROUP BY payout_version_id
), result AS (
 SELECT p.id,p.shop_pk,p.external_payout_id,p.status,p.settlement_currency,p.settlement_amount,
   coalesce(b.n,0) AS bill_count,b.open_bills,
   CASE WHEN b.n=b.priced AND b.lo=b.hi AND b.lo=p.settlement_currency THEN b.total END AS bill_net,
   CASE WHEN b.n IS NULL THEN 'NO_BILLS'
        WHEN b.n<>b.priced OR p.settlement_amount IS NULL THEN 'MISSING_AMOUNT'
        WHEN b.lo<>b.hi OR b.lo<>p.settlement_currency THEN 'CURRENCY_MISMATCH'
        WHEN b.total<>p.settlement_amount THEN 'AMOUNT_MISMATCH' ELSE 'MATCH' END AS check_state
 FROM selected_payouts p LEFT JOIN bills b ON b.payout_version_id=p.id
)
SELECT result.*,bill_net-settlement_amount AS delta FROM result
"""
_ORDER_TOTALS = """
SELECT shop_pk,external_order_id,order_pk,currency,min(order_time) AS order_time,count(*) AS tx_count,
 count(*) FILTER (WHERE payment_status='PAID') AS paid_count,
 count(*) FILTER (WHERE payment_status='PROCESSING') AS processing_count,
 count(*) FILTER (WHERE payment_status IS NULL OR payment_status NOT IN ('PAID','PROCESSING')) AS other_count,
 count(*) FILTER (WHERE settlement_amount IS NULL) AS missing_count,
 CASE WHEN count(*) FILTER (WHERE payment_status='PAID' AND settlement_amount IS NULL)=0
      THEN sum(settlement_amount) FILTER (WHERE payment_status='PAID') END AS paid_net,
 CASE WHEN count(*) FILTER (WHERE payment_status='PROCESSING' AND settlement_amount IS NULL)=0
      THEN sum(settlement_amount) FILTER (WHERE payment_status='PROCESSING') END AS processing_net,
 CASE WHEN bool_and(payment_status IS NOT DISTINCT FROM 'PAID' AND settlement_amount IS NOT NULL)
      THEN sum(settlement_amount) END AS all_observed_paid_net
FROM order_money
GROUP BY shop_pk,external_order_id,order_pk,currency
"""
_FEES = """
SELECT s.shop_pk,t.currency,s.payment_status,d.category,c.component_code,d.label_zh,
       d.amount_role,count(*) AS present_count,count(*) FILTER (WHERE c.amount<>0) AS nonzero_count,sum(c.amount) AS signed_amount
FROM selected_bills s
JOIN finance_next.settlement_transactions t ON t.statement_version_id=s.id
JOIN finance_next.settlement_components c ON c.transaction_id=t.id
JOIN finance_next.component_types d ON d.component_code=c.component_code
GROUP BY s.shop_pk,t.currency,s.payment_status,d.category,c.component_code,d.label_zh,d.amount_role
"""

REPORTS = (
    "payouts",
    "statements",
    "transactions",
    "orders",
    "components",
    "statement_check",
    "payout_check",
)


def build(report: str, scope: Scope) -> tuple[str, dict]:
    """一次调用只生成一条 SELECT。拼接的标识符和片段仅来自模块内常量。"""
    if report not in REPORTS:
        raise ValueError("未知查询")
    if report != "orders" and scope.order_pks is not None:
        raise ValueError("订单筛选仅适用于 orders")
    params = {"shops": list(scope.shop_pks)}
    base = "shop_pk = ANY(CAST(:shops AS bigint[]))"
    if scope.as_of is not None:
        base += " AND published_at <= :cutoff"
        params["cutoff"] = scope.as_of

    def window(field):
        result = ""
        if scope.start is not None:
            params["start"] = scope.start
            result += f" AND {field} >= :start"
        if scope.end is not None:
            params["end"] = scope.end
            result += f" AND {field} < :end"
        return result

    def latest(table, key):
        return f"""SELECT DISTINCT ON (shop_pk,{key}) *
                   FROM finance_next.{table} WHERE {base}
                   ORDER BY shop_pk,{key},revision DESC"""

    parts = []

    def add(name, body):
        parts.append(f"{name} AS (\n{body}\n)")

    if report in ("payouts", "payout_check", "statements", "statement_check"):
        add("payout_current", latest("payouts", "external_payout_id"))
    if report != "payouts":
        add("stmt_current", latest("settlement_statements", "external_statement_id"))
    if report in ("statements", "statement_check", "payout_check"):
        add("bills_current", _LINK)
    if report in ("payouts", "payout_check"):
        # 只按付款时间选择打款，所属账单须跨日期完整取回。
        add(
            "selected_payouts",
            "SELECT * FROM payout_current WHERE true" + window("paid_at"),
        )
        body = (
            _CHECK_PAYOUT
            if report == "payout_check"
            else "SELECT * FROM selected_payouts"
        )
    elif report == "orders":
        # 不用出账日期裁剪同一订单的结算。按交易主键和金额码点查净额。
        order_filter = ""
        if scope.order_pks is not None:
            params["orders"] = list(scope.order_pks)
            order_filter += " AND o.id = ANY(CAST(:orders AS bigint[]))"
        add(
            "order_money",
            """
SELECT s.shop_pk,t.external_order_id,o.id AS order_pk,t.currency,
       coalesce(o.order_time,o.paid_at,min(t.order_created_at) OVER (PARTITION BY s.shop_pk,t.external_order_id,t.currency)) AS order_time,
       s.payment_status,c.amount AS settlement_amount
FROM stmt_current s
JOIN finance_next.settlement_transactions t ON t.statement_version_id=s.id
LEFT JOIN commerce.sales_orders o ON o.shop_pk=s.shop_pk AND o.order_id=t.external_order_id
LEFT JOIN finance_next.settlement_components c
  ON c.transaction_id=t.id AND c.component_code='SETTLEMENT'
WHERE s.details_verified AND t.transaction_type='ORDER' AND t.external_order_id IS NOT NULL"""
            + order_filter,
        )
        body = _ORDER_TOTALS.replace("FROM order_money","FROM order_money WHERE true"+window("order_time"))
    else:
        source = (
            "bills_current"
            if report in ("statements", "statement_check")
            else "stmt_current"
        )
        add(
            "selected_bills",
            f"SELECT * FROM {source} WHERE true"
            + window("statement_time")
            + (
                " AND details_verified"
                if report in ("transactions", "components")
                else ""
            ),
        )
        if report in ("transactions", "statement_check"):
            add("tx_detail", _DETAIL)
        body = {
            "statements": "SELECT * FROM selected_bills",
            "transactions": "SELECT * FROM tx_detail",
            "components": _FEES,
            "statement_check": _CHECK_STATEMENT,
        }[report]
    if report in ("payout_check", "statement_check"):
        add("reconciled", body)
        body = "SELECT * FROM reconciled"
    return "WITH " + ",\n".join(parts) + "\n" + body, params


def query(session: Session, report: str, scope: Scope):
    """返回可迭代 RowMapping。金额为 Decimal，调用方按需分页或流式读取。"""
    sql, params = build(report, scope)
    return session.execute(text(sql), params).mappings()
