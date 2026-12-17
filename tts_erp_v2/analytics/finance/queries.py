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
    payout_id: str | None = None
    statement_id: str | None = None

    def __post_init__(self):
        if not self.shop_pks or any(
            type(x) is not int or x <= 0 for x in self.shop_pks
        ):
            raise ValueError("需要已授权店铺")
        if self.order_pks is not None and any(
            type(x) is not int or x <= 0 for x in self.order_pks
        ):
            raise ValueError("无效订单主键")
        if self.payout_id is not None and self.statement_id is not None:
            raise ValueError("打款和账单筛选不能同时使用")
        if (self.payout_id is not None or self.statement_id is not None) and len(
            self.shop_pks
        ) != 1:
            raise ValueError("父级筛选必须限定一个店铺")
        for x in (self.as_of, self.start, self.end):
            if x is not None and x.utcoffset() is None:
                raise ValueError("时间必须含时区")
        if self.start and self.end and self.start >= self.end:
            raise ValueError("起始时间须早于结束时间")


# Two statement formats can coexist during the shipping-fee split. Keep
# the transaction-bearing ID, and use the split header only as payment
# evidence. Ambiguous matches must remain visible for reconciliation.
_STATEMENT_PAIRS = """
WITH candidates AS (
 SELECT d.id AS detail_id,h.id AS header_id,h.shop_pk,h.external_payout_id,
        d.external_payout_id IS NOT NULL AS already_linked,
        count(*) OVER (PARTITION BY d.id) AS headers,
        count(*) OVER (PARTITION BY h.id) AS details
 FROM stmt_versions d JOIN stmt_versions h
   ON h.shop_pk=d.shop_pk AND h.statement_time=d.statement_time AND h.currency=d.currency
  AND h.period_start IS NOT DISTINCT FROM d.period_start
  AND h.period_end IS NOT DISTINCT FROM d.period_end
  AND h.settlement_amount=d.settlement_amount AND h.revenue_amount=d.revenue_amount
  AND h.net_sales_amount=d.net_sales_amount AND h.adjustment_amount=d.adjustment_amount
  AND h.fee_amount+h.shipping_cost_amount=d.fee_amount
 WHERE d.details_verified AND d.detail_count>0 AND d.shipping_cost_amount=0
   AND h.details_verified AND h.detail_count=0 AND h.shipping_cost_amount<>0
   AND d.revenue_amount+d.fee_amount+d.adjustment_amount=d.settlement_amount
   AND (
     (h.payment_status=d.payment_status AND h.payment_status IN ('PROCESSING','PAID')
      AND h.external_payout_id IS NULL AND d.external_payout_id IS NULL)
     OR (h.payment_status='PAID' AND EXISTS (
          SELECT 1 FROM payout_current p WHERE p.shop_pk=h.shop_pk
            AND p.external_payout_id=h.external_payout_id AND p.status='PAID'
            AND p.settlement_currency=h.currency AND p.settlement_amount IS NOT NULL
        ) AND (
          (d.payment_status='PAID' AND h.external_payout_id=d.external_payout_id)
          OR (d.payment_status='PROCESSING' AND d.external_payout_id IS NULL
              AND h.observed_at>d.observed_at)))
   )
   AND EXISTS (
    SELECT 1 FROM finance_next.settlement_transactions t
    LEFT JOIN finance_next.settlement_components n ON n.transaction_id=t.id AND n.component_code='SETTLEMENT'
    WHERE t.statement_version_id=d.id
    HAVING count(*)=d.detail_count AND count(n.amount)=d.detail_count
       AND bool_and(t.currency=d.currency AND n.currency=d.currency)
       AND sum(n.amount)=d.settlement_amount
  )
), pairs AS (
 SELECT * FROM candidates WHERE headers=1 AND details=1
), balanced AS (
 -- A payment may cover multiple statements. Reconcile the entire group
 -- before suppressing anything. A status promotion moves, not drops, the link.
 SELECT p.shop_pk,p.external_payout_id
 FROM payout_current p JOIN stmt_versions b USING(shop_pk,external_payout_id)
 LEFT JOIN pairs x ON x.header_id=b.id
 WHERE p.status='PAID'
 GROUP BY p.shop_pk,p.external_payout_id,p.settlement_currency,p.settlement_amount
 HAVING count(*)=count(b.settlement_amount)
    AND bool_and(b.currency IS NOT DISTINCT FROM p.settlement_currency)
    AND sum(b.settlement_amount) FILTER (WHERE x.already_linked IS NOT TRUE)=p.settlement_amount
    AND (NOT bool_or(coalesce(x.already_linked,false)) OR sum(b.settlement_amount)<>p.settlement_amount)
)
SELECT x.detail_id,x.header_id FROM pairs x
LEFT JOIN balanced p USING(shop_pk,external_payout_id)
WHERE x.external_payout_id IS NULL OR p.external_payout_id IS NOT NULL
"""
_CURRENT_STATEMENTS = """
SELECT d.id,d.shop_pk,d.external_statement_id,d.revision,d.statement_time,d.period_start,d.period_end,
       d.currency,d.settlement_amount,d.revenue_amount,d.fee_amount,d.adjustment_amount,
       d.net_sales_amount,d.shipping_cost_amount,d.details_verified,d.detail_count,
       d.shop_evidence,d.raw_record_id,d.observed_at,d.source_digest,
       greatest(d.published_at,h.published_at) AS published_at,
       h.external_statement_id AS alias_id,
       coalesce(h.external_payout_id,d.external_payout_id) AS external_payout_id,
       coalesce(h.payment_status,d.payment_status) AS payment_status,
       CASE WHEN d.payment_status='PROCESSING' AND h.payment_status='PAID'
            THEN h.payment_time ELSE d.payment_time END AS payment_time
FROM stmt_versions d
LEFT JOIN stmt_pairs pair ON pair.detail_id=d.id
LEFT JOIN stmt_versions h ON h.id=pair.header_id
WHERE NOT EXISTS (SELECT 1 FROM stmt_pairs skip WHERE skip.header_id=d.id)
"""
_LINK = """
SELECT s.*, p.id AS payout_version_id, p.status AS payout_status,
 CASE WHEN s.external_payout_id IS NULL THEN 'NO_REFERENCE'
      WHEN p.id IS NULL THEN 'WAITING' ELSE 'LINKED' END AS link_state
FROM stmt_current s LEFT JOIN payout_current p USING(shop_pk,external_payout_id)
"""
_DETAIL = """
WITH f AS (
 SELECT s.shop_pk,s.external_statement_id,s.alias_id,s.statement_time,s.payment_status,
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
 GROUP BY s.shop_pk,s.external_statement_id,s.alias_id,s.statement_time,s.payment_status,t.id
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
WHERE true {window}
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
    if scope.payout_id is not None:
        params["scope_payout_id"] = scope.payout_id
    if scope.statement_id is not None:
        params["scope_statement_id"] = scope.statement_id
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

    def parent(alias=""):
        result = ""
        if scope.payout_id is not None:
            result += f" AND {alias}external_payout_id=:scope_payout_id"
        if scope.statement_id is not None:
            result += f" AND {alias}external_statement_id=:scope_statement_id"
        return result

    parts = []

    def add(name, body):
        parts.append(f"{name} AS (\n{body}\n)")

    add("payout_current", latest("payouts", "external_payout_id"))
    if report != "payouts":
        add("stmt_versions", latest("settlement_statements", "external_statement_id"))
        add("stmt_pairs", _STATEMENT_PAIRS)
        add("stmt_current", _CURRENT_STATEMENTS)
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
       coalesce(o.order_time,min(t.order_created_at) OVER (PARTITION BY s.shop_pk,t.external_order_id,t.currency),o.paid_at) AS order_time,
       s.payment_status,c.amount AS settlement_amount
FROM stmt_current s
JOIN finance_next.settlement_transactions t ON t.statement_version_id=s.id
LEFT JOIN commerce.sales_orders o ON o.shop_pk=s.shop_pk AND o.order_id=t.external_order_id
LEFT JOIN finance_next.settlement_components c
  ON c.transaction_id=t.id AND c.component_code='SETTLEMENT'
WHERE s.details_verified AND t.transaction_type='ORDER' AND t.external_order_id IS NOT NULL"""
            + parent("s.")
            + order_filter,
        )
        body = _ORDER_TOTALS.format(window=window("order_time"))
    else:
        source = (
            "bills_current"
            if report in ("statements", "statement_check")
            else "stmt_current"
        )
        add(
            "selected_bills",
            f"SELECT * FROM {source} WHERE true"
            + parent()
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
