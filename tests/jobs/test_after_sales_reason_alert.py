"""Tests for jobs.after_sales_reason_alert — 飞书通知作业。

Contract under test:
- 配置缺失 / 未发布 / 未启用 / webhook secret 缺失 → skipped，不发送、不写台账。
- 命中阈值组：sender 被调用一次，落 'sent' 台账 + 案例关联；重跑不再重复发送。
- 发送失败：落 'failed' 台账但**不**关联案例，下轮自动重试同一批。
- 消息内容含 SPU / 原因 / 命中次数（经 sender 调用参数捕获）。
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.reporting.test_after_sales_alerts import _add_case, _seed_shop_and_spu
from tts_erp_v2.db.models import ReasonAlertSend, ReasonAlertSendCase
from tts_erp_v2.db.models.config import RuntimeConfigItem, RuntimeConfigRevision
from tts_erp_v2.jobs import after_sales_reason_alert as job
from tts_erp_v2.publishing.daily.notification_transport import NotificationError
from tts_erp_v2.reporting import after_sales_alerts
from tts_erp_v2.runtime_config.repository import upsert_secret

pytestmark = [pytest.mark.domain_after_sales, pytest.mark.layer_integration]

_NOW = datetime(2026, 12, 11, 3, 0, tzinfo=UTC)


@pytest.fixture()
def alert_config(db_session: Session, monkeypatch: pytest.MonkeyPatch):
    """Publish a TEST_ alert config; returns (config_key, payload mutator)."""
    key = "TEST_after_sales_reason_alert_" + uuid4().hex
    monkeypatch.setattr(after_sales_alerts, "ALERT_CONFIG_KEY", key)
    secret_name = "test_alert_hook_" + uuid4().hex
    upsert_secret(
        db_session,
        name=secret_name,
        value="https://open.feishu.cn/open-apis/bot/v2/hook/TEST_hook",
    )
    payload = {
        "enabled": True,
        "webhookUrlRef": f"secret://{secret_name}",
        "reasonCodes": ["ecom_reason_size_issue"],
        "hitThreshold": 2,
        "maxSendsPerDay": 1,
    }
    db_session.add(
        RuntimeConfigItem(
            config_key=key,
            display_name="TEST 售后原因飞书通知",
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
    return key, payload, secret_name


def _seed_hits(db_session: Session, count: int) -> dict[str, int]:
    base = _seed_shop_and_spu(db_session, "JOB")
    case_pks = [
        _add_case(
            db_session,
            shop_pk=base["shop_pk"],
            spu_pk=base["spu_pk"],
            suffix=f"JOB{index}",
        )
        for index in range(count)
    ]
    db_session.commit()
    return {
        "shop_pk": base["shop_pk"],
        "spu_pk": base["spu_pk"],
        "case_pks": case_pks,
    }


def _sends(db_session: Session) -> list[ReasonAlertSend]:
    return list(
    db_session.scalars(
        select(ReasonAlertSend).order_by(ReasonAlertSend.id)
    ).all()
    )


def test_missing_config_skips(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        after_sales_alerts, "ALERT_CONFIG_KEY", "TEST_missing_" + uuid4().hex
    )
    result = job.run_scheduled(db_session, sender=lambda *a: 200, now=_NOW)
    assert result["status"] == "skipped"
    assert result["reason"] == "config_missing"


def test_disabled_config_skips(db_session: Session, alert_config) -> None:
    key, payload, _ = alert_config
    payload["enabled"] = False
    db_session.add(
        RuntimeConfigRevision(
            config_key=key, version=2, payload=payload, created_by="TEST_actor"
        )
    )
    item = db_session.get(RuntimeConfigItem, key)
    item.published_version = 2
    db_session.commit()
    result = job.run_scheduled(db_session, sender=lambda *a: 200, now=_NOW)
    assert result["status"] == "skipped"
    assert result["reason"] == "disabled"


def test_threshold_group_sends_once_and_records_ledger(
    db_session: Session, alert_config
) -> None:
    seeded = _seed_hits(db_session, 2)
    calls: list[tuple] = []
    result = job.run_scheduled(
        db_session, sender=lambda *args: calls.append(args) or 200, now=_NOW
    )
    assert result["status"] == "succeeded"
    assert result["sent"] == 1
    assert len(calls) == 1
    url, signing_secret, text, event_id = calls[0]
    assert url.endswith("/TEST_hook")
    assert signing_secret is None
    assert "TEST_ALERT_SPU_JOB" in text
    assert "累计命中：2 次" in text
    assert event_id.startswith(f"asa:{seeded['spu_pk']}:")

    sends = _sends(db_session)
    assert len(sends) == 1
    assert sends[0].status == "sent"
    assert sends[0].hit_count == 2
    assert sends[0].config_version == 1
    linked = db_session.scalars(
        select(ReasonAlertSendCase.case_id).where(
            ReasonAlertSendCase.send_id == sends[0].id
        )
    ).all()
    assert sorted(linked) == sorted(seeded["case_pks"])

    # 上面的查询挂着 autobegin 读事务，先收尾再重跑。
    db_session.rollback()
    # 重跑：案例已被 sent 台账归档，无候选 → 不重复发送。
    again = job.run_scheduled(
        db_session, sender=lambda *args: calls.append(args) or 200, now=_NOW
    )
    assert again["status"] == "succeeded"
    assert again["sent"] == 0
    assert len(calls) == 1


def test_failed_send_retries_next_tick_without_links(
    db_session: Session, alert_config
) -> None:
    _seed_hits(db_session, 2)

    def broken(*args):
        raise NotificationError("WEBHOOK_HTTP_500")

    result = job.run_scheduled(db_session, sender=broken, now=_NOW)
    assert result["status"] == "succeeded"
    assert result["sent"] == 0
    assert result["failed"] == 1
    sends = _sends(db_session)
    assert len(sends) == 1
    assert sends[0].status == "failed"
    assert sends[0].error == "WEBHOOK_HTTP_500"
    assert (
        db_session.scalar(
            select(ReasonAlertSendCase).where(
                ReasonAlertSendCase.send_id == sends[0].id
            )
        )
        is None
    )

    # 收尾断言查询遗留的 autobegin 读事务，再重跑。
    db_session.rollback()
    calls: list[tuple] = []
    retry = job.run_scheduled(
        db_session, sender=lambda *args: calls.append(args) or 200, now=_NOW
    )
    assert retry["sent"] == 1
    assert len(calls) == 1


def test_missing_webhook_secret_skips(db_session: Session, alert_config) -> None:
    key, payload, _ = alert_config
    payload["webhookUrlRef"] = "secret://test_alert_missing_secret"
    db_session.add(
        RuntimeConfigRevision(
            config_key=key, version=2, payload=payload, created_by="TEST_actor"
        )
    )
    item = db_session.get(RuntimeConfigItem, key)
    item.published_version = 2
    db_session.commit()
    _seed_hits(db_session, 2)
    result = job.run_scheduled(db_session, sender=lambda *a: 200, now=_NOW)
    assert result["status"] == "skipped"
    assert result["reason"] == "NOTIFICATION_SECRET_UNAVAILABLE"
