"""Tests for reporting.after_sales_reason_labels — 售后原因码中文转译 KV 配置。

Contract under test:
- 校验：payload 必须是扁平 KV 对象；键是非空 reason_code 原文；值是非空中文标签。
- 读取：未发布/停用返回 {}；已发布返回转译映射；异常负载降级为 {}（展示
  增强不阻断页面查询）。
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.config import RuntimeConfigItem, RuntimeConfigRevision
from tts_erp_v2.reporting import after_sales_reason_labels
from tts_erp_v2.reporting.after_sales_reason_labels import (
    load_reason_labels,
    validate_reason_labels,
)

pytestmark = [pytest.mark.domain_after_sales, pytest.mark.layer_integration]


class TestValidateReasonLabels:
    def test_valid_labels(self) -> None:
        labels = validate_reason_labels(
            {
                "package_lost": "包裹丢失",
                "ecom_order_to_ship_canceled_reason_seller_ask_cancel_SEA": "商家申请取消订单",
            }
        )
        assert labels["package_lost"] == "包裹丢失"

    def test_empty_payload_is_valid(self) -> None:
        assert validate_reason_labels({}) == {}

    @pytest.mark.parametrize(
        "payload",
        [
            ["not-a-dict"],
            {"": "空键"},
            {"package_lost": ""},
            {"package_lost": "   "},
            {"package_lost": 1},
            {"x" * 129: "键过长"},
            {"package_lost": "值" * 201},
        ],
    )
    def test_invalid_payloads_rejected(self, payload) -> None:
        with pytest.raises((TypeError, ValueError)):
            validate_reason_labels(payload)

    def test_too_many_labels_rejected(self) -> None:
        payload = {f"code{index}": f"标签{index}" for index in range(501)}
        with pytest.raises(ValueError):
            validate_reason_labels(payload)


class TestLoadReasonLabels:
    def _key(self, monkeypatch: pytest.MonkeyPatch) -> str:
        key = "TEST_after_sales_reason_labels_" + uuid4().hex
        monkeypatch.setattr(after_sales_reason_labels, "REASON_LABELS_CONFIG_KEY", key)
        return key

    def _publish(
        self, db_session: Session, key: str, payload: object
    ) -> None:
        db_session.add(
            RuntimeConfigItem(
                config_key=key,
                display_name="TEST 售后原因中文转译",
                json_schema={},
                published_version=1,
            )
        )
        db_session.flush()
        db_session.add(
            RuntimeConfigRevision(
                config_key=key, version=1, payload=payload, created_by="TEST_actor"
            )
        )
        db_session.commit()

    def test_unpublished_returns_empty(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._key(monkeypatch)
        assert load_reason_labels(db_session) == {}

    def test_published_labels_loaded(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        key = self._key(monkeypatch)
        self._publish(db_session, key, {"package_lost": "包裹丢失"})
        assert load_reason_labels(db_session) == {"package_lost": "包裹丢失"}

    def test_invalid_published_payload_degrades_to_empty(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        key = self._key(monkeypatch)
        self._publish(db_session, key, {"package_lost": 1})
        assert load_reason_labels(db_session) == {}
