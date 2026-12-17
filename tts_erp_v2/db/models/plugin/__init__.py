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


from ._ad_sync import (
    AdCollectionLease as AdCollectionLease,
    AdSyncRun as AdSyncRun,
    AdSyncSnapshot as AdSyncSnapshot,
    AdSyncSnapshotPart as AdSyncSnapshotPart,
    UUID as UUID,
)
from ._ads import AdCampaign, AdCoverageDaily, AdDaily, AdRawLog, CampaignOptLog
from ._ads import ARRAY as ARRAY, CheckConstraint as CheckConstraint
from ._alibaba import AlibabaOrder, AlibabaOrderDetail, AlibabaRefund
from ._buy_assistant import BuyAssistantSupplier, BuyAssistantSupplierLog
from ._buy_assistant import Computed as Computed, ForeignKey as ForeignKey
from ._chrome_dump import (
    ChromeOrder,
    ChromeOrderLine,
    ChromeSettlement,
    ChromeSettlementDetail,
    ChromeShipment,
    ChromeTrackingEvent,
)
from ._chrome_dump import (
    Base as Base,
    BigInteger as BigInteger,
    Boolean as Boolean,
    ChromeAfterSale as ChromeAfterSale,
    ChromeAfterSaleItem as ChromeAfterSaleItem,
    ChromeOrderDetail as ChromeOrderDetail,
    ChromeOrderTimeline as ChromeOrderTimeline,
    Date as Date,
    DateTime as DateTime,
    Decimal as Decimal,
    Index as Index,
    Integer as Integer,
    JSONB as JSONB,
    Mapped as Mapped,
    Numeric as Numeric,
    Text as Text,
    UniqueConstraint as UniqueConstraint,
    date as date,
    datetime as datetime,
    mapped_column as mapped_column,
    text as text,
)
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
