"""把媒体包路由挂载到 /v2/media 主路由（保持挂载顺序在资源与数字人路由之后）。"""


from __future__ import annotations

from tts_erp_v2.api.v2 import media_packs

from ._asset_routes import router

router.include_router(media_packs.router)
