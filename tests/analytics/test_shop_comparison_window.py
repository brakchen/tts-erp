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
    assert week.start is not None and week.end is not None
    assert (week.end - week.start).days + 1 == 7

    month = ComparisonWindow.for_shop("month", TODAY)
    assert (month.start, month.end) == (date(2026, 8, 3), date(2026, 9, 1))
    assert month.start is not None and month.end is not None
    assert (month.end - month.start).days + 1 == 30

    for window in (week, month):
        assert window.end is not None and window.end < TODAY


def test_single_day_presets_and_all_history_keep_their_shape() -> None:
    current = ComparisonWindow.for_shop("today", TODAY)
    assert (current.start, current.end) == (TODAY, TODAY)

    yesterday = ComparisonWindow.for_shop("yesterday", TODAY)
    assert (yesterday.start, yesterday.end) == (date(2026, 9, 1), date(2026, 9, 1))

    assert ComparisonWindow.for_shop("all", TODAY) == ComparisonWindow(None, None)


def test_explicit_range_keeps_the_absolute_dates() -> None:
    window = ComparisonWindow.for_range(date(2026, 9, 1), date(2026, 9, 2))
    assert (window.start, window.end) == (date(2026, 9, 1), date(2026, 9, 2))
    assert window.label() == "2026-09-01 至 2026-09-02"
    assert ComparisonWindow.for_shop("all", TODAY).label() == "全部历史"
