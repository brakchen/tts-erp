"""buy-assistant 插件接入：支揽率供应商台账。"""

from tts_erp_v2.plugin.buy_assistant.repository import (
    SUPPLIER_RETENTION_DAYS,
    SupplierRecordIn,
    SupplierUpsertResult,
    list_suppliers_by_names,
    soft_delete_stale_suppliers,
    upsert_suppliers,
)

__all__ = [
    "SUPPLIER_RETENTION_DAYS",
    "SupplierRecordIn",
    "SupplierUpsertResult",
    "list_suppliers_by_names",
    "soft_delete_stale_suppliers",
    "upsert_suppliers",
]
