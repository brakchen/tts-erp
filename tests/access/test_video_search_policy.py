from __future__ import annotations

from tts_erp_v2.access import Role
from tts_erp_v2.access._policy import required_role
from tts_erp_v2.accounts.pages import PAGE_BY_ID
from tts_erp_v2.accounts.route_pages import required_pages


def test_video_search_routes_are_readonly_and_page_scoped() -> None:
    assert PAGE_BY_ID["video-search"].permission_code == "page:video-search"
    assert required_role("GET", "/v2/video-search/seed") is Role.READONLY
    assert required_role("GET", "/v2/video-search/thumbnail") is Role.READONLY
    assert required_role("POST", "/v2/video-search/rank") is Role.READONLY
    assert required_role("POST", "/v2/video-search/upload") is Role.READONLY
    assert required_role("POST", "/v2/video-search/drive-link") is Role.READWRITE
    assert required_pages("GET", "/v2/video-search/seed", {}) == ("page:video-search",)
    assert required_pages("GET", "/v2/video-search/thumbnail", {}) == ("page:video-search",)
    assert required_pages("POST", "/v2/video-search/rank", {}) == ("page:video-search",)
    assert required_pages("POST", "/v2/video-search/upload", {}) == ("page:video-search",)
    assert required_pages("POST", "/v2/video-search/drive-link", {}) == ("page:video-search",)
