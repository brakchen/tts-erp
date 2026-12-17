"""兼容重导出：拆分后子模块内函数级 ``from .pagination import ...`` 解析到本包，真实实现位于 ``tts_erp_v2.jobs.tiktok.pagination``。"""

from __future__ import annotations

from ..pagination import Page, walk_pages

__all__ = ["Page", "walk_pages"]
