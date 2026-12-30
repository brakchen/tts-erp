"""Provider-neutral video generation API under /v2/video-generation."""

from __future__ import annotations

from tts_erp_v2.api.v2.video_generation import _routes, _schemas
from tts_erp_v2.api.v2.video_generation._routes import (
    gate,
    get_provider_adapter,
    get_store,
    router,
)

__all__ = [
    "_routes",
    "_schemas",
    "gate",
    "get_provider_adapter",
    "get_store",
    "router",
]
