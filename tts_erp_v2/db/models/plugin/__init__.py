"""plugin.* — Chrome 插件 dump 解析后的结构化业务表（10 张）。

订单/物流/结算（7 张）：
  orders + order_lines + shipments + tracking_events
  + settlements + settlement_details

售后（2 张，2026-09-13 feat/after-sales-table 建）：
  after_sales + after_sale_items

广告消耗 + 插件日志（2026-09-11 由 analytics schema 并入；
ad_today 于 2026-12-12 chore/retire-ad-today 退役 DROP）：
  ad_daily + ad_raw_log + plugin_logs

buy-assistant 支揽率供应商台账（2 张，2026-12-03 feat/buy-assistant-suppliers 建）：
  buy_assistant_suppliers + buy_assistant_supplier_logs

数据来源：Chrome 扩展从 TikTok Seller Center 抓取的 HTTP 响应，
通过 /v2/order-sync/dumps 端点写入并直接解析为结构化数据落库
（不再写原始 dump body，2026-09-17 chore/deprecate-plugin-raw-log
Phase 3 移除 plugin.raw_log 表）。

详见 docs/archive/chrome-ext-order-sync-design.md。
"""


from __future__ import annotations

from ._ad_sync import UUID as UUID
from ._ad_sync import AdCollectionLease as AdCollectionLease
from ._ad_sync import AdSyncRun as AdSyncRun
from ._ad_sync import AdSyncSnapshot as AdSyncSnapshot
from ._ad_sync import AdSyncSnapshotPart as AdSyncSnapshotPart
from ._ads import ARRAY as ARRAY
from ._ads import AdCampaign, AdCoverageDaily, AdDaily, AdRawLog, CampaignOptLog
from ._ads import CheckConstraint as CheckConstraint
from ._alibaba import AlibabaOrder, AlibabaOrderDetail, AlibabaRefund
from ._buy_assistant import BuyAssistantSupplier, BuyAssistantSupplierLog
from ._buy_assistant import Computed as Computed
from ._buy_assistant import ForeignKey as ForeignKey
from ._chrome_dump import JSONB as JSONB
from ._chrome_dump import Base as Base
from ._chrome_dump import BigInteger as BigInteger
from ._chrome_dump import Boolean as Boolean
from ._chrome_dump import ChromeAfterSale as ChromeAfterSale
from ._chrome_dump import ChromeAfterSaleItem as ChromeAfterSaleItem
from ._chrome_dump import (
    ChromeOrder,
    ChromeOrderLine,
    ChromeSettlement,
    ChromeSettlementDetail,
    ChromeShipment,
    ChromeTrackingEvent,
)
from ._chrome_dump import ChromeOrderDetail as ChromeOrderDetail
from ._chrome_dump import ChromeOrderTimeline as ChromeOrderTimeline
from ._chrome_dump import Date as Date
from ._chrome_dump import DateTime as DateTime
from ._chrome_dump import Decimal as Decimal
from ._chrome_dump import Index as Index
from ._chrome_dump import Integer as Integer
from ._chrome_dump import Mapped as Mapped
from ._chrome_dump import Numeric as Numeric
from ._chrome_dump import Text as Text
from ._chrome_dump import UniqueConstraint as UniqueConstraint
from ._chrome_dump import date as date
from ._chrome_dump import datetime as datetime
from ._chrome_dump import mapped_column as mapped_column
from ._chrome_dump import text as text
from ._plugin_log import PluginLog

__all__ = [
    "AdCampaign",
    "AdCoverageDaily",
    "AdDaily",
    "AdRawLog",
    "AlibabaOrder",
    "AlibabaOrderDetail",
    "AlibabaRefund",
    "BuyAssistantSupplier",
    "BuyAssistantSupplierLog",
    "CampaignOptLog",
    "ChromeOrder",
    "ChromeOrderLine",
    "ChromeSettlement",
    "ChromeSettlementDetail",
    "ChromeShipment",
    "ChromeTrackingEvent",
    "PluginLog",
]
