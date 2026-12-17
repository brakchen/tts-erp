"""plugin.orders 数据访问层。

所有 upsert 用 ON CONFLICT DO UPDATE 实现幂等。
has_data_bulk 批量查业务表存在性。
"""


from __future__ import annotations

from ._normalize import _PAYMENT_STATUS_MAP as _PAYMENT_STATUS_MAP
from ._normalize import UTC as UTC
from ._normalize import Decimal as Decimal
from ._normalize import _parse_bill_period as _parse_bill_period
from ._normalize import _payment_status_to_text as _payment_status_to_text
from ._normalize import _to_decimal as _to_decimal
from ._normalize import _ts_to_datetime as _ts_to_datetime
from ._normalize import date as date
from ._normalize import datetime as datetime
from ._normalize import log as log
from ._normalize import logging as logging
from ._normalize import re as re
from ._queries import ChromeOrder as ChromeOrder
from ._queries import ChromeSettlement as ChromeSettlement
from ._queries import ChromeShipment as ChromeShipment
from ._queries import Session as Session
from ._queries import and_ as and_
from ._queries import annotations as annotations
from ._queries import has_data_bulk as has_data_bulk
from ._queries import or_ as or_
from ._queries import select as select
from ._reconcile import _LOGISTICS_TERMINAL_CODES as _LOGISTICS_TERMINAL_CODES
from ._reconcile import _LOGISTICS_TERMINAL_TERMS as _LOGISTICS_TERMINAL_TERMS
from ._reconcile import (
    _LOGISTICS_TERMINAL_TERMS_CASEFOLD as _LOGISTICS_TERMINAL_TERMS_CASEFOLD,
)
from ._reconcile import ORDER_RECONCILE_SORT_DIRECTION as ORDER_RECONCILE_SORT_DIRECTION
from ._reconcile import ORDER_RECONCILE_SORT_FIELD as ORDER_RECONCILE_SORT_FIELD
from ._reconcile import ORDER_RECONCILE_SORT_INFO as ORDER_RECONCILE_SORT_INFO
from ._reconcile import ORDER_RECONCILE_TIE_BREAKER as ORDER_RECONCILE_TIE_BREAKER
from ._reconcile import (
    TIKTOK_CANCELLED_MAIN_ORDER_STATUS as TIKTOK_CANCELLED_MAIN_ORDER_STATUS,
)
from ._reconcile import Any as Any
from ._reconcile import ChromeTrackingEvent as ChromeTrackingEvent
from ._reconcile import _terminal_reason as _terminal_reason
from ._reconcile import func as func
from ._reconcile import reconcile_logistics as reconcile_logistics
from ._reconcile import reconcile_orders as reconcile_orders
from ._writes import _SQL_INSERT_DUMP_HEALTH as _SQL_INSERT_DUMP_HEALTH
from ._writes import ChromeAfterSale as ChromeAfterSale
from ._writes import ChromeAfterSaleItem as ChromeAfterSaleItem
from ._writes import ChromeOrderDetail as ChromeOrderDetail
from ._writes import ChromeOrderLine as ChromeOrderLine
from ._writes import ChromeOrderTimeline as ChromeOrderTimeline
from ._writes import ChromeSettlementDetail as ChromeSettlementDetail
from ._writes import json as json
from ._writes import pg_insert as pg_insert
from ._writes import record_dump_health as record_dump_health
from ._writes import text as text
from ._writes import upsert_after_sale as upsert_after_sale
from ._writes import upsert_after_sale_item as upsert_after_sale_item
from ._writes import upsert_order as upsert_order
from ._writes import upsert_order_detail as upsert_order_detail
from ._writes import upsert_order_line as upsert_order_line
from ._writes import upsert_order_timeline as upsert_order_timeline
from ._writes import upsert_settlement as upsert_settlement
from ._writes import upsert_settlement_detail as upsert_settlement_detail
from ._writes import upsert_shipment as upsert_shipment
from ._writes import upsert_tracking_event as upsert_tracking_event
