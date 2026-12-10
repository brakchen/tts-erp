"""Vietnam day boundaries are shared by every profitability scope."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from tts_erp_v2.analytics.spu_profitability import REPORTING_TIMEZONE, ProfitScope
from tts_erp_v2.analytics.spu_profitability import _implementation as impl
from tts_erp_v2.analytics.spu_profitability._projection import ProjectionPolicy

pytestmark = [pytest.mark.domain_reporting, pytest.mark.layer_unit]


def test_cross_shop_calendar_and_default_boundaries_are_vietnam():
    assert impl._scope_reporting_timezone(None, ProfitScope(shop_pk=None)) == REPORTING_TIMEZONE
    assert impl._window_dates(date(2026, 9, 1), date(2026, 9, 1)) == (
        datetime(2026, 8, 31, 17, tzinfo=UTC),
        datetime(2026, 9, 1, 17, tzinfo=UTC),
    )


@pytest.mark.parametrize("lookback", [30, 90])
def test_projection_uses_vietnam_midnight_even_before_the_utc_date_changes(lookback):
    policy = ProjectionPolicy(lookback_days=lookback)
    before = policy.window(datetime(2026, 10, 5, 16, 59, 59, tzinfo=UTC), REPORTING_TIMEZONE)
    after = policy.window(datetime(2026, 10, 5, 17, tzinfo=UTC), REPORTING_TIMEZONE)
    assert before.as_of == date(2026, 10, 4)
    assert after.as_of == date(2026, 10, 5)
    assert after.sample_end == date(2026, 9, 28)
    assert (after.sample_end - after.sample_start).days == lookback - 1
