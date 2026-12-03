"""buy-assistant 插件接入：退款管理台账 + 支揽率供应商台账。"""

from tts_erp_v2.plugin.buy_assistant.repository import (
    RefundAddResult,
    RefundRecordIn,
    SupplierRecordIn,
    SupplierUpsertResult,
    add_refunds,
    delete_refund,
    list_refunds,
    list_suppliers_by_names,
    set_returned,
    upsert_suppliers,
)

__all__ = [
    "RefundAddResult",
    "RefundRecordIn",
    "SupplierRecordIn",
    "SupplierUpsertResult",
    "add_refunds",
    "delete_refund",
    "list_refunds",
    "list_suppliers_by_names",
    "set_returned",
    "upsert_suppliers",
]
