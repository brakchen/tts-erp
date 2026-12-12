"""店铺对比窗口口径：数据 T+1，滚动档截至昨天，不含今天。

纯函数断言，不读数据库；`ComparisonWindow.for_shop` 只依赖各店当地「今天」。
"""

from __future__ import annotations

from datetime import date

from tts_erp_v2.analytics.shop_comparison import ComparisonWindow

TODAY = date(2026, 9, 2)


def test_rolling_presets_end_yesterday_and_exclude_today() -> None:
    week = ComparisonWindow.for_shop("week", TODAY)
    assert (week.start, week.end) == (date(2026, 8, 26), date(2026, 9, 1))
    assert (week.previous_start, week.previous_end) == (date(2026, 8, 19), date(2026, 8, 25))

    month = ComparisonWindow.for_shop("month", TODAY)
    assert (month.start, month.end) == (date(2026, 8, 3), date(2026, 9, 1))
    assert (month.previous_start, month.previous_end) == (date(2026, 7, 4), date(2026, 8, 2))

    for window in (week, month):
        assert window.end is not None and window.end < TODAY
        assert window.start is not None and window.previous_end is not None
        assert (window.end - window.start).days + 1 == (window.previous_end - window.previous_start).days + 1


def test_single_day_presets_and_all_history_keep_their_shape() -> None:
    current = ComparisonWindow.for_shop("today", TODAY)
    assert (current.start, current.end) == (TODAY, TODAY)
    assert (current.previous_start, current.previous_end) == (date(2026, 9, 1), date(2026, 9, 1))

    yesterday = ComparisonWindow.for_shop("yesterday", TODAY)
    assert (yesterday.start, yesterday.end) == (date(2026, 9, 1), date(2026, 9, 1))
    assert (yesterday.previous_start, yesterday.previous_end) == (date(2026, 8, 31), date(2026, 8, 31))

    assert ComparisonWindow.for_shop("all", TODAY) == ComparisonWindow(None, None, None, None)
