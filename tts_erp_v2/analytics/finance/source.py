"""Shared finance source for live profitability, rate estimation and as-of audits."""

from __future__ import annotations

from sqlalchemy import text

from tts_erp_v2.db.constants import FINANCE_NEXT_READ


# Pick the latest revision before evaluating status or eligibility.
def _latest(predicate):
    return f"""
    SELECT DISTINCT ON (shop_pk,external_statement_id) *
    FROM finance_next.settlement_statements WHERE {predicate}
    ORDER BY shop_pk,external_statement_id,revision DESC
    """


_NEXT_TX = f"""(
    SELECT t.id,o.id AS order_pk,coalesce(t.transaction_time,t.order_created_at) AS transaction_time,
           s.published_at AS synced_at
    FROM ({_latest("true")}) s
    JOIN finance_next.settlement_transactions t ON t.statement_version_id=s.id
    JOIN commerce.sales_orders o ON o.shop_pk=s.shop_pk AND o.order_id=t.external_order_id
    WHERE s.details_verified AND s.payment_status='PAID'
      AND t.transaction_type='ORDER' AND t.currency='VND'
      AND EXISTS (SELECT 1 FROM finance_next.settlement_components n
                  WHERE n.transaction_id=t.id AND n.component_code='SETTLEMENT')
)"""
TX_SOURCE = _NEXT_TX if FINANCE_NEXT_READ else "finance.settlement_transactions"
COMPONENT_SOURCE = (
    "finance_next.settlement_components"
    if FINANCE_NEXT_READ
    else "finance.settlement_components"
)

# Keep immutable snapshot evidence IDs disjoint from pre-cutover audit IDs.
_OFFSET = 1 << 60
_LEDGER = text(f"""
SELECT o.id AS owner,t.id+{_OFFSET} AS pk,o.id AS order_pk,
       NULL::bigint AS line_order,NULL::bigint AS case_order,
       s.statement_time,s.raw_record_id AS header_id,s.payment_status AS payment,
       t.raw_record_id AS raw_id,(r.payload->>'order_id'=o.order_id) AS order_matches,
       (coalesce(r.payload->>'transaction_id',r.payload->>'id')=t.external_transaction_id) AS tx_matches,
       r.payload->>'settlement_amount' AS raw_net,r.payload->>'customer_refund_amount' AS raw_refund,
       coalesce(r.payload->>'settlement_amount_currency',r.payload->>'currency',t.currency) AS raw_currency,
       r.payload->>'customer_refund_amount_currency' AS raw_refund_currency,
       n.amount,n.currency,b.amount AS refund,b.currency AS refund_currency,
       s.published_at AS seen,fee.amount AS fee
FROM ({_latest("published_at < :cutoff")}) s
JOIN finance_next.settlement_transactions t ON t.statement_version_id=s.id
JOIN commerce.sales_orders o ON o.shop_pk=s.shop_pk AND o.order_id=t.external_order_id
JOIN integration.raw_records r ON r.id=t.raw_record_id
LEFT JOIN finance_next.settlement_components n ON n.transaction_id=t.id AND n.component_code='SETTLEMENT'
LEFT JOIN finance_next.settlement_components b ON b.transaction_id=t.id AND b.component_code='CUSTOMER_REFUND'
LEFT JOIN finance_next.settlement_components fee ON fee.transaction_id=t.id AND fee.component_code='FEE'
WHERE o.id=ANY(CAST(:ids AS bigint[])) AND s.details_verified AND t.transaction_type='ORDER'
 AND s.statement_time < :cutoff AND coalesce(t.transaction_time,t.order_created_at,s.statement_time)<:cutoff
ORDER BY o.id,t.id
""")


def ledger(session, ids, cutoff):
    return session.execute(_LEDGER, {"ids": list(ids), "cutoff": cutoff})


def evidence(ids):
    return text(f"""
    SELECT t.id+{_OFFSET},o.id,NULL,NULL,n.amount,n.currency
    FROM finance_next.settlement_transactions t
    JOIN finance_next.settlement_statements s ON s.id=t.statement_version_id
    JOIN commerce.sales_orders o ON o.shop_pk=s.shop_pk AND o.order_id=t.external_order_id
    LEFT JOIN finance_next.settlement_components n ON n.transaction_id=t.id AND n.component_code='SETTLEMENT'
    WHERE t.id=ANY(CAST(:ids AS bigint[])) AND s.details_verified AND t.transaction_type='ORDER'
    """).bindparams(ids=[key - _OFFSET for key in ids])
