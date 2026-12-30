"""Global media assets and shared video packs under ``/v2/media``."""

from __future__ import annotations

from ._asset_routes import router
from ._pack_routes import media_packs as media_packs

__all__ = ["router"]
