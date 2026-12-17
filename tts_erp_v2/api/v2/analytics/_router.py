"""共享 APIRouter（prefix=/v2/analytics/sync），各端点模块在同一实例上挂路由。"""


from __future__ import annotations



from fastapi import APIRouter



# ═════════════════════════════════════════════════════════════════════
# SPU 实际 ROI 看板（D6/D7/D8，2026-09-07）
# ═════════════════════════════════════════════════════════════════════

from tts_erp_v2.analytics.cockpit import router as cockpit_router  # noqa: F401 — re-export
from tts_erp_v2.analytics.spu_roi import roi_router  # noqa: F401 — re-export


# ─── Router ───────────────────────────────────────────────────────────


router = APIRouter(prefix="/v2/analytics/sync", tags=["analytics"])
