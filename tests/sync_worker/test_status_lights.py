"""sync_worker.status_lights — 亮灯阈值运行配置的解析与读取。

读取约定（与 reporting.after_sales_alerts 一致）：缺行 / 未发布 / 已下线
回退代码默认值；已发布载荷严格解析，未知字段与非法值直接报错。
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.config import RuntimeConfigItem, RuntimeConfigRevision
from tts_erp_v2.sync_worker.status_lights import (
    DEFAULT_THRESHOLDS,
    STATUS_LIGHTS_CONFIG_KEY,
    load_status_light_thresholds,
    parse_status_light_payload,
)

pytestmark = [pytest.mark.domain_sync, pytest.mark.layer_integration]


# ---------- 纯函数：载荷解析 ----------


def test_parse_empty_payload_falls_back_to_defaults() -> None:
    assert parse_status_light_payload({}) == DEFAULT_THRESHOLDS


def test_parse_full_payload() -> None:
    out = parse_status_light_payload(
        {
            "cycleWarnThreshold": 2,
            "cycleCritThreshold": 5,
            "defaultStaleHours": 24,
            "adStatusStaleHours": 1,
            "afterSalesStaleHours": 6,
        }
    )
    assert out.cycle_warn == 2.0
    assert out.cycle_crit == 5.0
    assert out.default_stale_after == timedelta(hours=24)
    assert out.ad_status_stale_after == timedelta(hours=1)
    assert out.after_sales_stale_after == timedelta(hours=6)


def test_parse_partial_payload_keeps_other_defaults() -> None:
    out = parse_status_light_payload({"afterSalesStaleHours": 6})
    assert out.after_sales_stale_after == timedelta(hours=6)
    assert out.cycle_crit == DEFAULT_THRESHOLDS.cycle_crit
    assert out.default_stale_after == DEFAULT_THRESHOLDS.default_stale_after


def test_parse_rejects_unknown_fields() -> None:
    with pytest.raises(ValueError, match="unexpected fields"):
        parse_status_light_payload({"TEST_unknown": 1})


@pytest.mark.parametrize("value", [0, -1, "12", True, -1.5])
def test_parse_rejects_non_positive_or_non_number(value: object) -> None:
    with pytest.raises(ValueError, match="positive number"):
        parse_status_light_payload({"afterSalesStaleHours": value})


def test_parse_rejects_non_object() -> None:
    with pytest.raises(TypeError):
        parse_status_light_payload([1, 2, 3])


# ---------- DB：读取与回退 ----------


@pytest.fixture()
def seeded_config(db_engine) -> Iterator[None]:
    """Insert a published TEST-owned config row; restore absence afterwards."""
    with Session(db_engine) as sess:
        sess.execute(
            delete(RuntimeConfigRevision).where(
                RuntimeConfigRevision.config_key == STATUS_LIGHTS_CONFIG_KEY
            )
        )
        sess.execute(
            delete(RuntimeConfigItem).where(
                RuntimeConfigItem.config_key == STATUS_LIGHTS_CONFIG_KEY
            )
        )
        sess.add(
            RuntimeConfigItem(
                config_key=STATUS_LIGHTS_CONFIG_KEY,
                display_name="TEST_定时任务亮灯阈值",
                json_schema={"type": "object"},
                draft_version=1,
                published_version=1,
            )
        )
        sess.add(
            RuntimeConfigRevision(
                config_key=STATUS_LIGHTS_CONFIG_KEY,
                version=1,
                payload={"afterSalesStaleHours": 6, "cycleCritThreshold": 5},
                rollout=[],
                created_by="TEST_status_lights",
            )
        )
        sess.commit()
    yield
    with Session(db_engine) as sess:
        sess.execute(
            delete(RuntimeConfigRevision).where(
                RuntimeConfigRevision.config_key == STATUS_LIGHTS_CONFIG_KEY
            )
        )
        sess.execute(
            delete(RuntimeConfigItem).where(
                RuntimeConfigItem.config_key == STATUS_LIGHTS_CONFIG_KEY
            )
        )
        sess.commit()


def test_load_without_row_returns_defaults(db_engine) -> None:
    with Session(db_engine) as sess:
        sess.execute(
            delete(RuntimeConfigRevision).where(
                RuntimeConfigRevision.config_key == STATUS_LIGHTS_CONFIG_KEY
            )
        )
        sess.execute(
            delete(RuntimeConfigItem).where(
                RuntimeConfigItem.config_key == STATUS_LIGHTS_CONFIG_KEY
            )
        )
        sess.commit()
        assert load_status_light_thresholds(sess) == DEFAULT_THRESHOLDS


def test_load_reads_published_payload(db_engine, seeded_config: None) -> None:
    with Session(db_engine) as sess:
        out = load_status_light_thresholds(sess)
    assert out.after_sales_stale_after == timedelta(hours=6)
    assert out.cycle_crit == 5.0
    # 未配置的字段仍回退默认值。
    assert out.default_stale_after == DEFAULT_THRESHOLDS.default_stale_after
