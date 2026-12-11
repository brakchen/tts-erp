"""The retired comparison has no page, API, navigation, or scheduled writer."""

from __future__ import annotations

import pytest

from tts_erp_v2.accounts.pages import ALL_PERMISSION_CODES, navigation_pages
from tts_erp_v2.api.v2.frontend_pages import MIGRATED_PAGE_IDS
from tts_erp_v2.sync_worker.registry import JOBS

pytestmark = [pytest.mark.domain_api, pytest.mark.layer_integration]


@pytest.mark.parametrize(
    "path", ["/v2/pages/spu-profit-deterioration", "/v2/analytics/spu-profit-deterioration"]
)
def test_retired_comparison_routes_are_not_registered(api_client, admin_key, path):
    headers = {"Authorization": f"Bearer {admin_key}"}
    assert api_client.get(path, headers=headers).status_code == 404
    paths = api_client.get("/openapi.json", headers=headers).json()["paths"]
    assert path not in paths


def test_retired_comparison_has_no_navigation_permission_module_or_writer():
    assert "spu-profit-deterioration" not in MIGRATED_PAGE_IDS
    assert "page:spu-profit-deterioration" not in ALL_PERMISSION_CODES
    assert "spu-profit-deterioration" not in {page.page_id for page in navigation_pages(None)}
    assert "analytics.spu_profit_deterioration_alert" not in JOBS
