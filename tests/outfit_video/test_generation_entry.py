from __future__ import annotations

from tts_erp_v2.accounts.pages import navigation_pages
from tts_erp_v2.accounts.route_pages import required_pages


def test_outfit_video_is_single_visible_generation_entry() -> None:
    pages = navigation_pages(frozenset({"page:runninghub", "page:video-generation"}))

    assert [page.page_id for page in pages if page.group == "内容资产"] == ["runninghub"]


def test_generation_api_accepts_legacy_and_unified_page_permissions() -> None:
    assert required_pages("GET", "/v2/video-generation/batches", {}) == (
        "page:runninghub",
        "page:video-generation",
    )


def test_provider_management_page_has_its_own_permission_and_api_gate() -> None:
    pages = navigation_pages(frozenset({"page:video-providers"}))
    assert [page.page_id for page in pages if page.group == "内容资产"] == ["video-providers"]
    assert required_pages("GET", "/v2/video-generation/providers", {}) == (
        "page:runninghub",
        "page:video-generation",
        "page:video-providers",
    )
    assert required_pages("PUT", "/v2/video-generation/providers/aigate-east1", {}) == (
        "page:runninghub",
        "page:video-generation",
        "page:video-providers",
    )
