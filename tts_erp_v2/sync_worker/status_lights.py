"""定时任务亮灯阈值：读运行配置 ``sync.status_lights.v1``。

2026-12-11 用户要求：亮灯时长不再硬编码，经「运行配置」页维护。
配置项缺行 / 未发布 / 已下线时回退到 :data:`DEFAULT_THRESHOLDS`
（即改动前的硬编码值），行为保持不变；已发布的载荷经发布时的
JSON Schema 校验，读取侧按同一字段集严格解析（未知字段直接报错，
与 ``reporting.after_sales_alerts`` 的 fail-closed 读取同一约定）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy.orm import Session

from tts_erp_v2.db.models.config import RuntimeConfigItem
from tts_erp_v2.runtime_config.repository import published_revision

STATUS_LIGHTS_CONFIG_KEY = "sync.status_lights.v1"


@dataclass(frozen=True)
class StatusLightThresholds:
    """一套亮灯阈值；字段语义见迁移 0108 播种的 JSON Schema。"""

    #: 落后周期数 ≥ 此值亮黄灯（warn）。
    cycle_warn: float = 1.0
    #: 落后周期数 ≥ 此值亮红灯（crit）。
    cycle_crit: float = 2.0
    #: 通用 staleness 阈值（广告消耗 plugin.ad_daily、SPU ROI 页头四源）。
    default_stale_after: timedelta = timedelta(hours=48)
    #: 广告状态（plugin.ad_campaigns campaign 快照）专用阈值。
    ad_status_stale_after: timedelta = timedelta(hours=2)
    #: 售后（tiktok.after_sales）专用阈值。
    after_sales_stale_after: timedelta = timedelta(hours=12)


DEFAULT_THRESHOLDS = StatusLightThresholds()

_FIELDS = {
    "cycleWarnThreshold",
    "cycleCritThreshold",
    "defaultStaleHours",
    "adStatusStaleHours",
    "afterSalesStaleHours",
}


def _number(payload: dict[str, Any], key: str) -> float | None:
    value = payload.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValueError(f"{STATUS_LIGHTS_CONFIG_KEY}.{key} must be a positive number")
    return float(value)


def parse_status_light_payload(payload: Any) -> StatusLightThresholds:
    """Validate one published payload into typed thresholds (fail-closed)."""
    if not isinstance(payload, dict):
        raise TypeError(f"{STATUS_LIGHTS_CONFIG_KEY} payload must be an object")
    unknown = set(payload) - _FIELDS
    if unknown:
        raise ValueError(
            f"{STATUS_LIGHTS_CONFIG_KEY} payload has unexpected fields: {sorted(unknown)}"
        )
    cycle_warn = _number(payload, "cycleWarnThreshold")
    cycle_crit = _number(payload, "cycleCritThreshold")
    default_hours = _number(payload, "defaultStaleHours")
    ad_status_hours = _number(payload, "adStatusStaleHours")
    after_sales_hours = _number(payload, "afterSalesStaleHours")
    return StatusLightThresholds(
        cycle_warn=cycle_warn if cycle_warn is not None else DEFAULT_THRESHOLDS.cycle_warn,
        cycle_crit=cycle_crit if cycle_crit is not None else DEFAULT_THRESHOLDS.cycle_crit,
        default_stale_after=(
            timedelta(hours=default_hours)
            if default_hours is not None
            else DEFAULT_THRESHOLDS.default_stale_after
        ),
        ad_status_stale_after=(
            timedelta(hours=ad_status_hours)
            if ad_status_hours is not None
            else DEFAULT_THRESHOLDS.ad_status_stale_after
        ),
        after_sales_stale_after=(
            timedelta(hours=after_sales_hours)
            if after_sales_hours is not None
            else DEFAULT_THRESHOLDS.after_sales_stale_after
        ),
    )


def load_status_light_thresholds(session: Session) -> StatusLightThresholds:
    """Load published thresholds; defaults when absent/retired/unpublished."""
    item = session.get(RuntimeConfigItem, STATUS_LIGHTS_CONFIG_KEY)
    if item is None or item.retired_at is not None or item.published_version is None:
        return DEFAULT_THRESHOLDS
    revision = published_revision(session, item)
    if revision is None:
        return DEFAULT_THRESHOLDS
    return parse_status_light_payload(revision.payload)


__all__ = [
    "DEFAULT_THRESHOLDS",
    "STATUS_LIGHTS_CONFIG_KEY",
    "StatusLightThresholds",
    "load_status_light_thresholds",
    "parse_status_light_payload",
]
