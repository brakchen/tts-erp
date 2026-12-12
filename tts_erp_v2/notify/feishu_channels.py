"""飞书通知渠道运行配置：按通知类型维护自定义机器人 webhook。

配置经运行配置键 ``notification.feishu.v1`` 发布（"运行配置"页维护），
负载为 KV：键是通知类型（如 ``afterSalesReasonAlert``），值是
``{"url": 机器人完整 webhook 地址, "signKey": 签名密钥（可选）}``。

url/signKey 以明文保存在已发布配置中：运行配置的读写均要求 readwrite
角色，渠道值直接维护省去逐类型建 secret 的步骤；secret:// 引用机制继续
保留给接入凭证类配置。webhook 地址的合法性（https + open.feishu.cn +
自定义机器人路径）在配置读取与发送两侧都校验，共用
``publishing.daily.feishu_notification.validate_destination`` 单一口径。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from tts_erp_v2.db.models.config import RuntimeConfigItem
from tts_erp_v2.publishing.daily.feishu_notification import HOST as FEISHU_HOST
from tts_erp_v2.publishing.daily.feishu_notification import validate_destination
from tts_erp_v2.publishing.daily.notification_transport import NotificationError
from tts_erp_v2.runtime_config.repository import published_revision

CHANNELS_CONFIG_KEY = "notification.feishu.v1"

ALLOWED_HOSTS = [FEISHU_HOST]

# 通知类型键：字母开头的标识符；多个通知作业共享同一配置键，按类型各取渠道。
_TYPE_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")

_MAX_CHANNELS = 50
_MAX_SIGN_KEY_LENGTH = 1024
_CHANNEL_FIELDS = {"url", "signKey"}


@dataclass(frozen=True, slots=True)
class FeishuChannel:
    """One validated custom-bot destination for a notification type."""

    notify_type: str
    url: str
    sign_key: str | None
    version: int | None = None


def validate_channels_config(
    payload: Any, *, version: int | None = None
) -> dict[str, FeishuChannel]:
    """Validate one published payload into typed channels keyed by type."""
    if not isinstance(payload, dict):
        raise TypeError("channels payload must be an object")
    if len(payload) > _MAX_CHANNELS:
        raise ValueError(f"channels payload allows at most {_MAX_CHANNELS} types")
    channels: dict[str, FeishuChannel] = {}
    for notify_type, value in payload.items():
        if not _TYPE_KEY.fullmatch(notify_type):
            raise ValueError(f"invalid notification type key: {notify_type!r}")
        if not isinstance(value, dict):
            raise TypeError(f"channel {notify_type} must be an object")
        unknown = set(value) - _CHANNEL_FIELDS
        if unknown:
            raise ValueError(
                f"channel {notify_type} has unexpected fields: {sorted(unknown)}"
            )
        url = value.get("url")
        if not isinstance(url, str) or not url:
            raise ValueError(f"channel {notify_type} url must be a non-empty string")
        try:
            validate_destination(url, ALLOWED_HOSTS)
        except NotificationError:
            raise ValueError(
                f"channel {notify_type} url must be an https://{FEISHU_HOST} "
                "custom-bot webhook"
            ) from None
        sign_key = value.get("signKey")
        if sign_key is not None and (
            not isinstance(sign_key, str)
            or not sign_key
            or len(sign_key) > _MAX_SIGN_KEY_LENGTH
        ):
            raise ValueError(
                f"channel {notify_type} signKey must be a non-empty string "
                f"within {_MAX_SIGN_KEY_LENGTH} characters"
            )
        channels[notify_type] = FeishuChannel(notify_type, url, sign_key, version)
    return channels


def load_channels(session: Session) -> dict[str, FeishuChannel] | None:
    """Load the published channel map; ``None`` when absent/retired/unpublished."""
    item = session.get(RuntimeConfigItem, CHANNELS_CONFIG_KEY)
    if item is None or item.retired_at is not None or item.published_version is None:
        return None
    revision = published_revision(session, item)
    if revision is None:
        return None
    return validate_channels_config(revision.payload, version=revision.version)


def load_feishu_channel(session: Session, notify_type: str) -> FeishuChannel | None:
    """返回 ``notify_type`` 的已发布渠道；未配置时返回 ``None``。"""
    channels = load_channels(session)
    if channels is None:
        return None
    return channels.get(notify_type)


__all__ = [
    "ALLOWED_HOSTS",
    "CHANNELS_CONFIG_KEY",
    "FeishuChannel",
    "load_channels",
    "load_feishu_channel",
    "validate_channels_config",
]
