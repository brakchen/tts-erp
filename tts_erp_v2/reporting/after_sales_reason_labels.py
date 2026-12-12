"""售后原因码中文转译运行配置。

配置经运行配置键 ``after_sales.reason_labels.v1`` 发布（"运行配置"页维护），
负载为扁平 KV：键是 ``after_sales.cases.reason_code`` 原文（区分大小写精确
匹配，生产码含大小写混合如 ``_SEA`` 后缀），值是页面展示用的中文标签。

售后管理页查询时按 reason_code 注入 ``reasonLabelZh``；配置未发布或码未
收录时返回 ``None``，页面回退展示英文原文——转译只是展示增强，配置缺失
不影响查询主流程，因此已发布负载校验失败时读取侧也降级为空映射。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from tts_erp_v2.db.models.config import RuntimeConfigItem
from tts_erp_v2.runtime_config.repository import published_revision

REASON_LABELS_CONFIG_KEY = "after_sales.reason_labels.v1"

_MAX_LABELS = 500
_MAX_REASON_CODE_LENGTH = 128
_MAX_LABEL_LENGTH = 200


def validate_reason_labels(payload: Any) -> dict[str, str]:
    """Validate one payload into a reason_code → 中文标签 map."""
    if not isinstance(payload, dict):
        raise TypeError("reason labels payload must be an object")
    if len(payload) > _MAX_LABELS:
        raise ValueError(f"reason labels payload allows at most {_MAX_LABELS} entries")
    labels: dict[str, str] = {}
    for reason_code, label in payload.items():
        if (
            not isinstance(reason_code, str)
            or not reason_code
            or len(reason_code) > _MAX_REASON_CODE_LENGTH
        ):
            raise ValueError(f"invalid reason code key: {reason_code!r}")
        if not isinstance(label, str) or not label.strip():
            raise ValueError(f"label for {reason_code} must be a non-empty string")
        if len(label) > _MAX_LABEL_LENGTH:
            raise ValueError(
                f"label for {reason_code} exceeds {_MAX_LABEL_LENGTH} characters"
            )
        labels[reason_code] = label
    return labels


def load_reason_labels(session: Session) -> dict[str, str]:
    """Load the published label map; ``{}`` when absent/retired/unpublished/invalid."""
    item = session.get(RuntimeConfigItem, REASON_LABELS_CONFIG_KEY)
    if item is None or item.retired_at is not None or item.published_version is None:
        return {}
    revision = published_revision(session, item)
    if revision is None:
        return {}
    try:
        return validate_reason_labels(revision.payload)
    except (TypeError, ValueError):
        # 展示增强不阻断页面查询：异常负载按无转译处理，重新发布合法草稿即恢复。
        return {}


__all__ = [
    "REASON_LABELS_CONFIG_KEY",
    "load_reason_labels",
    "validate_reason_labels",
]
