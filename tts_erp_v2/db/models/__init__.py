"""Per-schema ORM models.

Importing this package registers every tts_erp_v2 model on Base.metadata
via side-effect imports of the per-schema submodules.
"""

from __future__ import annotations

from sqlalchemy import MetaData

from tts_erp_v2.db.base import Base
from tts_erp_v2.db.models import publishing_daily as publishing_daily
from tts_erp_v2.db.models import publishing_legacy as publishing_legacy
from tts_erp_v2.db.models import runninghub as runninghub
from tts_erp_v2.db.models import video_qc as video_qc
from tts_erp_v2.db.models import video_search as video_search
from tts_erp_v2.db.models.after_sales import (
    Case,
    CaseLine,
    ReasonAlertSend,
    ReasonAlertSendCase,
)
from tts_erp_v2.db.models.commerce import (
    ChannelAccount,
    ChannelProduct,
    ChannelProductVariant,
    SalesOrder,
    SalesOrderLine,
)
from tts_erp_v2.db.models.config import (
    RuntimeConfigItem,
    RuntimeConfigRevision,
    RuntimeConfigSecret,
)
from tts_erp_v2.db.models.finance import (
    Payout,
    SettlementComponent,
    SettlementStatement,
    SettlementTransaction,
)
from tts_erp_v2.db.models.fulfillment import (
    Shipment,
    TrackingEvent,
)
from tts_erp_v2.db.models.fx import (
    ExchangeRate,
    ExchangeRateSnapshot,
)

# Side-effect: import every per-schema module so its tables register on
# Base.metadata. We also re-export the classes for convenience so tests
# can `from tts_erp_v2.db.models import ApiKey` etc.
from tts_erp_v2.db.models.integration import (
    Credentials,
    RawRecord,
    SyncCursor,
    SyncIssue,
    SyncJob,
    TikTokAppCredential,
)
from tts_erp_v2.db.models.intercept import (
    InterceptConfig,
    InterceptedRequest,
    InterceptSession,
    InterceptSyncCursor,
)
from tts_erp_v2.db.models.media import (
    DigitalHuman,
    DigitalHumanAsset,
    MediaAsset,
)
from tts_erp_v2.db.models.miaoshou import (
    MiaoshouPackage,
    MiaoshouPackageGiftItem,
    MiaoshouPackageItem,
    MiaoshouPackageRawRecord,
    MiaoshouPurchaseOrderRawRecord,
    MiaoshouPurchasePrice,
    MiaoshouSyncCursor,
    MiaoshouSyncIssue,
    MiaoshouTiktokPurchaseOrderLink,
)
from tts_erp_v2.db.models.monitor_health import MonitorHealth
from tts_erp_v2.db.models.plugin import (
    AdCampaign,
    AdCoverageDaily,
    AdDaily,
    AdRawLog,
    AdSyncRun,
    AdSyncSnapshot,
    AdSyncSnapshotPart,
    ChromeAfterSale,
    ChromeAfterSaleItem,
    ChromeOrder,
    ChromeOrderLine,
    ChromeSettlement,
    ChromeSettlementDetail,
    ChromeShipment,
    ChromeTrackingEvent,
    PluginLog,
)
from tts_erp_v2.db.models.procurement import (
    ManualProductCost,
    ProcurementAccount,
    ProcurementProduct,
)
from tts_erp_v2.db.models.profit_forecast import (
    ProfitForecastOrder,
    ProfitForecastOutcome,
    ProfitForecastRun,
)
from tts_erp_v2.db.models.reporting import (
    FocusedSpu,
    ShopFeeRateEstimate,
)
from tts_erp_v2.db.models.security import ApiKey
from tts_erp_v2.db.models.video_search import VideoDataset, VideoVector

__all__ = [
    "AdCampaign",
    "AdCoverageDaily",
    "AdDaily",
    "AdRawLog",
    "AdSyncRun",
    "AdSyncSnapshot",
    "AdSyncSnapshotPart",
    "ApiKey",
    "Base",
    "Case",
    "CaseLine",
    "ChannelAccount",
    "ChannelProduct",
    "ChannelProductVariant",
    "ChromeAfterSale",
    "ChromeAfterSaleItem",
    "ChromeOrder",
    "ChromeOrderLine",
    "ChromeSettlement",
    "ChromeSettlementDetail",
    "ChromeShipment",
    "ChromeTrackingEvent",
    "Credentials",
    "DigitalHuman",
    "DigitalHumanAsset",
    "ExchangeRate",
    "ExchangeRateSnapshot",
    "FocusedSpu",
    "InterceptConfig",
    "InterceptSession",
    "InterceptSyncCursor",
    "InterceptedRequest",
    "ManualProductCost",
    "MediaAsset",
    "MiaoshouPackage",
    "MiaoshouPackageGiftItem",
    "MiaoshouPackageItem",
    "MiaoshouPackageRawRecord",
    "MiaoshouPurchaseOrderRawRecord",
    "MiaoshouPurchasePrice",
    "MiaoshouSyncCursor",
    "MiaoshouSyncIssue",
    "MiaoshouTiktokPurchaseOrderLink",
    "MonitorHealth",
    "Payout",
    "PluginLog",
    "ProcurementAccount",
    "ProcurementProduct",
    "ProfitForecastOrder",
    "ProfitForecastOutcome",
    "ProfitForecastRun",
    "RawRecord",
    "ReasonAlertSend",
    "ReasonAlertSendCase",
    "RuntimeConfigItem",
    "RuntimeConfigRevision",
    "RuntimeConfigSecret",
    "SalesOrder",
    "SalesOrderLine",
    "SettlementComponent",
    "SettlementStatement",
    "SettlementTransaction",
    "Shipment",
    "ShopFeeRateEstimate",
    "SyncCursor",
    "SyncIssue",
    "SyncJob",
    "TikTokAppCredential",
    "TrackingEvent",
    "VideoDataset",
    "VideoVector",
]


def load_all_metadata() -> MetaData:
    """Idempotently return Base.metadata (imports have already run above)."""
    return Base.metadata
from tts_erp_v2.db.models import device_agents as device_agents
from tts_erp_v2.db.models import device_routes as device_routes
