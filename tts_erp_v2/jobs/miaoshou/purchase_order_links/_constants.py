"""采购订单关联同步的作业名、端点、分页与时间常量。"""

from __future__ import annotations

import logging
from datetime import date
from zoneinfo import ZoneInfo

log = logging.getLogger("tts_erp_v2.jobs.miaoshou.purchase_order_links")

JOB_NAME = "miaoshou.purchase_order_links"

ENDPOINT = "miaoshou.purchase_record.search_list"

SEARCH_PATH = "/open/v1/order/purchase_order/purchase_record/search_list"

RESOURCE = "purchase_order_links"

FULL_MARKER_RESOURCE = "purchase_order_links_full"

PAGE_SIZE = 20

MAX_PAGES = 1000

MAX_WINDOW_PAGES = 10

WINDOW_RESTARTS = 2

_MIAOSHOU_TZ = ZoneInfo("Asia/Shanghai")

_EARLIEST_DATE = date(1970, 1, 1)

_RANGE_TYPE = "gmtPurchaseOrderStart"

_CNY_PURCHASE_PLATFORMS = frozenset({"1688", "1688妙手"})

_REDACT_MARKERS = (
    "token",
    "secret",
    "cookie",
    "authorization",
    "zebra",
    "password",
)

REDACTED_VALUE = "***REDACTED***"
