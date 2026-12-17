"""plugin.orders 解析层。

三个解析函数，每个函数：
1. 从 TikTok 响应 JSON 提取结构化数据
2. 调用 repository 写入业务表
3. 返回写入行数

解析规则严格按 docs/archive/chrome-ext-order-sync-design.md §10。
"""


from __future__ import annotations

from ._finance_rules import _parse_bill_period as _parse_bill_period
from ._finance_rules import _payment_status_to_text as _payment_status_to_text
from ._finance_rules import parse_after_sales_response as parse_after_sales_response
from ._finance_rules import (
    parse_statement_list_response as parse_statement_list_response,
)
from ._finance_rules import (
    parse_statement_transaction_response as parse_statement_transaction_response,
)
from ._finance_rules import upsert_after_sale as upsert_after_sale
from ._finance_rules import upsert_after_sale_item as upsert_after_sale_item
from ._finance_rules import upsert_settlement as upsert_settlement
from ._finance_rules import upsert_settlement_detail as upsert_settlement_detail
from ._normalize import UTC as UTC
from ._normalize import Any as Any
from ._normalize import Decimal as Decimal
from ._normalize import _parse_amount as _parse_amount
from ._normalize import _parse_iso_dt as _parse_iso_dt
from ._normalize import _parse_track_time as _parse_track_time
from ._normalize import _to_decimal as _to_decimal
from ._normalize import _ts_to_datetime as _ts_to_datetime
from ._normalize import annotations as annotations
from ._normalize import datetime as datetime
from ._normalize import flatten_fees as flatten_fees
from ._normalize import log as log
from ._normalize import logging as logging
from ._order_rules import Session as Session
from ._order_rules import parse_logistics_response as parse_logistics_response
from ._order_rules import parse_order_detail_response as parse_order_detail_response
from ._order_rules import parse_order_history_response as parse_order_history_response
from ._order_rules import parse_order_response as parse_order_response
from ._order_rules import upsert_order as upsert_order
from ._order_rules import upsert_order_detail as upsert_order_detail
from ._order_rules import upsert_order_line as upsert_order_line
from ._order_rules import upsert_order_timeline as upsert_order_timeline
from ._order_rules import upsert_shipment as upsert_shipment
from ._order_rules import upsert_tracking_event as upsert_tracking_event
