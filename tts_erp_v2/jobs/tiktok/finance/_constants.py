"""作业名、上游端点、排序字段、组件列与错误类型等共享契约。"""


from __future__ import annotations

from collections.abc import Callable

# Umbrella job_name: kept ONLY as the sync_jobs.job_name (so operators
# see one row per tick in the UI) and as the SyncIssue.job_name (so
# /v2/admin/sync-issues?job_name=tiktok.finance still works). It is NOT
# used as a sync_cursors.job_name — that lives under PAYOUTS_JOB_NAME /
# STATEMENTS_JOB_NAME.
JOB_NAME = "tiktok.finance"


PAYOUTS_JOB_NAME = "tiktok.finance.payouts"


STATEMENTS_JOB_NAME = "tiktok.finance.statements"


_RECHECK_SCOPE = "tiktok.finance.statement_recheck"


_RECHECK_LIMIT = 3


_RECHECK_PADDING = 86400


# TikTok finance endpoints (statement details upgraded independently):
#   GET /finance/202309/payments                     → data.payments
#   GET /finance/202309/statements                   → data.statements
#   GET /finance/202501/statements/{id}/statement_transactions
#                                                    → data.transactions
# The old v2 paths (/payments/list, /settlements/search) 404.
PAYOUTS_ENDPOINT = "/finance/202309/payments"


STATEMENTS_ENDPOINT = "/finance/202309/statements"


STATEMENT_TRANSACTIONS_TEMPLATE = (
    "/finance/202501/statements/{statement_id}/statement_transactions"
)


#: sort_field per endpoint (required — TikTok returns 36009004 otherwise).
_SORT_FIELDS = {
    PAYOUTS_ENDPOINT: "create_time",
    STATEMENTS_ENDPOINT: "statement_time",
}


_TXN_SORT_FIELD = "order_create_time"  # only allowed value for txns


ProxyCall = Callable[..., dict]


# The 58 component columns observed in legacy public.statement_transactions
# (kept in sync with scripts/migrate_v1_to_v2/migrate_finance.py). New
# columns require updating both files.
_COMPONENT_COLUMNS: tuple[str, ...] = (
    # Upstream 202309 statement_transactions numeric fields, 1:1 with the
    # archived migrate_finance.py list. ``component_code`` is derived as
    # ``field.removesuffix("_amount").upper()`` (see _write_components).
    "actual_return_shipping_fee_amount",
    "actual_shipping_fee_amount",
    "adjustment_amount",
    "affiliate_ads_commission_amount",
    "affiliate_commission_amount",
    "affiliate_commission_before_pit",
    "affiliate_partner_commission_amount",
    "after_seller_discounts_subtotal_amount",
    "customer_order_refund_amount",
    "customer_paid_shipping_fee_amount",
    "customer_paid_shipping_fee_refund_amount",
    "customer_payment_amount",
    "customer_refund_amount",
    "customer_shipping_fee_amount",
    "customer_shipping_fee_offset_amount",
    "fbm_shipping_cost_amount",
    "fbt_fulfillment_fee_amount",
    "fbt_fulfillment_fee_reimbursement_amount",
    "fbt_shipping_cost_amount",
    "fee_amount",
    "gross_sales_amount",
    "gross_sales_refund_amount",
    "isr_income_tax_amount",
    "iva_vat_amount",
    "net_sales_amount",
    "pit_amount",
    "platform_commission_amount",
    "platform_discount_amount",
    "platform_discount_refund_amount",
    "platform_refund_subsidy_amount",
    "platform_shipping_fee_discount_amount",
    "promo_shipping_incentive_amount",
    "referral_fee_amount",
    "refund_administration_fee_amount",
    "refund_shipping_cost_discount_amount",
    "retail_delivery_fee_amount",
    "retail_delivery_fee_payment_amount",
    "retail_delivery_fee_refund_amount",
    "return_shipping_fee_amount",
    "revenue_amount",
    "sales_tax_amount",
    "sales_tax_payment_amount",
    "sales_tax_refund_amount",
    "seller_discount_amount",
    "seller_discount_refund_amount",
    "settlement_amount",
    "shipping_cost_amount",
    "shipping_cost_discount_amount",
    "shipping_fee_amount",
    "shipping_fee_subsidy_amount",
    "shipping_insurance_fee_amount",
    "signature_confirmation_fee_amount",
    "transaction_fee_amount",
)


class UpstreamJobError(RuntimeError):
    pass


class InvalidTransactionPage(UpstreamJobError):
    """The statement detail is incomplete or does not reconcile."""


class ParseError(ValueError):
    pass
