"""alibaba-collector（1688 买家订单采集插件）数据持久化。

插件从 1688 mtop 网关抓取的原始响应经 /v2/alibaba-sync/dumps 上报，
在此解析为结构化数据幂等落库。接口逆向文档：miaoshou 仓库
docs/1688-order-api.md。
"""

from tts_erp_v2.plugin.alibaba.intake import (
    DumpDomain,
    DumpIntakeOutcome,
    DumpIntakeRequest,
    IntakeStatus,
    intake_dump,
)
from tts_erp_v2.plugin.alibaba.repository import (
    has_data_bulk,
    upsert_order_detail,
    upsert_orders,
    upsert_refunds,
)

__all__ = [
    "DumpDomain",
    "DumpIntakeOutcome",
    "DumpIntakeRequest",
    "IntakeStatus",
    "intake_dump",
    "has_data_bulk",
    "upsert_order_detail",
    "upsert_orders",
    "upsert_refunds",
]
