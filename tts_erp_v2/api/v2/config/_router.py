"""共享 APIRouter（prefix=/v2/config），各端点模块在同一实例上挂路由。"""


from __future__ import annotations



from fastapi import APIRouter



router = APIRouter(prefix="/v2/config", tags=["config"])
