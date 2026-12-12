"""Tests for notify.feishu_channels — 飞书通知渠道 KV 配置。

Contract under test:
- 校验：payload 必须是 KV 对象；类型键为标识符；值只含 url/signKey；
  url 必须是 https://open.feishu.cn 的自定义机器人 webhook；signKey 可选。
- 读取：未发布/停用返回 None；已发布返回按类型索引的渠道。
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.config import RuntimeConfigItem, RuntimeConfigRevision
from tts_erp_v2.notify import feishu_channels
from tts_erp_v2.notify.feishu_channels import (
    load_feishu_channel,
    validate_channels_config,
)

pytestmark = [pytest.mark.domain_notify, pytest.mark.layer_integration]

_HOOK = "https://open.feishu.cn/open-apis/bot/v2/hook/abc123"


class TestValidateChannelsConfig:
    def test_valid_channels(self) -> None:
        channels = validate_channels_config(
            {
                "afterSalesReasonAlert": {"url": _HOOK, "signKey": "sig"},
                "dailyVideoCaptcha": {"url": _HOOK},
            }
        )
        assert channels["afterSalesReasonAlert"].url == _HOOK
        assert channels["afterSalesReasonAlert"].sign_key == "sig"
        assert channels["dailyVideoCaptcha"].sign_key is None

    def test_empty_payload_is_valid(self) -> None:
        assert validate_channels_config({}) == {}

    @pytest.mark.parametrize(
        "payload",
        [
            ["not-a-dict"],
            {"1bad-key": {"url": _HOOK}},
            {"bad key": {"url": _HOOK}},
            {"afterSalesReasonAlert": "not-an-object"},
            {"afterSalesReasonAlert": {}},
            {"afterSalesReasonAlert": {"signKey": "sig"}},
            {"afterSalesReasonAlert": {"url": ""}},
            {"afterSalesReasonAlert": {"url": "http://open.feishu.cn/open-apis/bot/v2/hook/a"}},
            {"afterSalesReasonAlert": {"url": "https://evil.example.com/open-apis/bot/v2/hook/a"}},
            {"afterSalesReasonAlert": {"url": _HOOK + "?x=1"}},
            {"afterSalesReasonAlert": {"url": _HOOK, "signKey": ""}},
            {"afterSalesReasonAlert": {"url": _HOOK, "signKey": 1}},
            {"afterSalesReasonAlert": {"url": _HOOK, "token": "x"}},
        ],
    )
    def test_invalid_payloads_rejected(self, payload) -> None:
        with pytest.raises((TypeError, ValueError)):
            validate_channels_config(payload)

    def test_too_many_channels_rejected(self) -> None:
        payload = {f"type{index}": {"url": _HOOK} for index in range(51)}
        with pytest.raises(ValueError):
            validate_channels_config(payload)


class TestLoadFeishuChannel:
    def _key(self, monkeypatch: pytest.MonkeyPatch) -> str:
        key = "TEST_notification_feishu_" + uuid4().hex
        monkeypatch.setattr(feishu_channels, "CHANNELS_CONFIG_KEY", key)
        return key

    def test_unpublished_returns_none(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._key(monkeypatch)
        assert load_feishu_channel(db_session, "afterSalesReasonAlert") is None

    def test_published_channel_loaded(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        key = self._key(monkeypatch)
        db_session.add(
            RuntimeConfigItem(
                config_key=key,
                display_name="TEST 飞书通知渠道",
                json_schema={},
                published_version=1,
            )
        )
        db_session.flush()
        db_session.add(
            RuntimeConfigRevision(
                config_key=key,
                version=1,
                payload={"afterSalesReasonAlert": {"url": _HOOK, "signKey": "s"}},
                created_by="TEST_actor",
            )
        )
        db_session.commit()
        channel = load_feishu_channel(db_session, "afterSalesReasonAlert")
        assert channel is not None
        assert channel.url == _HOOK
        assert channel.sign_key == "s"
        assert channel.version == 1
        assert load_feishu_channel(db_session, "otherType") is None
