"""Tests for reporting.after_sales_alerts — 配置校验、候选查询与发送决策。

Contract under test:
- 配置：reasonCodes 去重小写化；hitThreshold/maxSendsPerDay 边界；webhook
  渠道不在本键（旧 webhookUrlRef/signingSecretRef 字段一律按未知字段拒绝）。
- 候选：reason_code 不区分大小写精确命中；已处理 (handled_at) 排除；
  同层级已 sent 的案例排除；可归因 SPU 的案例按 (店铺, SPU, 原因) 分组，
  无法归因 SPU 的案例按 (店铺, 原因) 落入店铺级组（spu_pk 为 None）。
- 决策：低于阈值不发；达到阈值发；每日上限（UTC+7 日界）达限当天不再发，
  店铺级组的日限按 (店铺, 原因) 独立计数。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tts_erp_v2.db.models import ReasonAlertSend, ReasonAlertSendCase
from tts_erp_v2.reporting.after_sales_alerts import (
    ALERT_DAY_TIMEZONE,
    ReasonAlertConfig,
    alert_day_bounds,
    build_alert_message,
    decide_alert_groups,
    find_alert_candidates,
    validate_alert_config,
)

pytestmark = [pytest.mark.domain_after_sales, pytest.mark.layer_integration]

_VALID_PAYLOAD = {
    "enabled": True,
    "reasonCodes": ["ECOM_Reason_Not_As_Described", "ecom_reason_size_issue"],
    "hitThreshold": 3,
    "maxSendsPerDay": 1,
}


def _config(**overrides) -> ReasonAlertConfig:
    payload = {**_VALID_PAYLOAD, **overrides}
    return validate_alert_config(payload)


class TestValidateAlertConfig:
    def test_valid_payload_normalizes_reason_codes(self) -> None:
        config = _config()
        assert config.enabled is True
        assert config.reason_codes == frozenset(
            {"ecom_reason_not_as_described", "ecom_reason_size_issue"}
        )
        assert config.hit_threshold == 3
        assert config.max_sends_per_day == 1

    @pytest.mark.parametrize(
        "payload",
        [
            {"enabled": "yes"},
            {"webhookUrlRef": "secret://after-sales-feishu-webhook"},
            {"signingSecretRef": "secret://after-sales-feishu-signing"},
            {"reasonCodes": []},
            {"reasonCodes": ["  "]},
            {"hitThreshold": 0},
            {"hitThreshold": True},
            {"maxSendsPerDay": 0},
            {"maxSendsPerDay": 101},
            {"unknownField": 1},
        ],
    )
    def test_invalid_payloads_rejected(self, payload: dict) -> None:
        with pytest.raises(ValueError):
            _config(**payload)


class TestAlertDayBounds:
    def test_utc7_day_boundary(self) -> None:
        # 2026-12-11 00:30 UTC+7 == 2026-12-10 17:30 UTC → 日界属于 12-11。
        now = datetime(2026, 12, 10, 17, 30, tzinfo=UTC)
        start, end = alert_day_bounds(now)
        assert start == datetime(2026, 12, 10, 17, 0, tzinfo=UTC)
        assert end == datetime(2026, 12, 11, 17, 0, tzinfo=UTC)
        assert ALERT_DAY_TIMEZONE.utcoffset(None) == timedelta(hours=7)


def _seed_shop_and_spu(
    session: Session, suffix: str, *, with_spu: bool = True
) -> dict[str, int | None]:
    shop_pk = int(
        session.execute(
            text(
                "INSERT INTO commerce.shops "
                "(platform, shop_id, account_name, status) "
                "VALUES ('tiktok', :shop_id, :shop_id, 'active') RETURNING id"
            ),
            {"shop_id": f"TEST_ALERT_SHOP_{suffix}"},
        ).scalar_one()
    )
    spu_pk = (
        int(
            session.execute(
                text(
                    "INSERT INTO commerce.products_spu "
                    "(shop_pk, spu_id, title, status) "
                    "VALUES (:shop_pk, :spu_id, 'TEST Alert Polo', 'ACTIVATE') "
                    "RETURNING id"
                ),
                {"shop_pk": shop_pk, "spu_id": f"TEST_ALERT_SPU_{suffix}"},
            ).scalar_one()
        )
        if with_spu
        else None
    )
    return {"shop_pk": shop_pk, "spu_pk": spu_pk}


def _add_case(
    session: Session,
    *,
    shop_pk: int,
    spu_pk: int | None,
    suffix: str,
    reason_code: str = "ecom_reason_size_issue",
    handled: bool = False,
) -> int:
    order_pk = int(
        session.execute(
            text(
                "INSERT INTO commerce.sales_orders "
                "(shop_pk, order_id, status, currency, total_amount) "
                "VALUES (:shop_pk, :order_id, 'COMPLETED', 'VND', 100000) "
                "RETURNING id"
            ),
            {"shop_pk": shop_pk, "order_id": f"TEST_ALERT_ORDER_{suffix}"},
        ).scalar_one()
    )
    line_pk = int(
        session.execute(
            text(
                "INSERT INTO commerce.sales_order_lines "
                "(order_pk, external_line_id, product_name_snapshot, "
                " variant_name_snapshot, quantity, spu_pk) "
                "VALUES (:order_pk, :ext, 'TEST Polo', '黑色 3XL', 1, :spu_pk) "
                "RETURNING id"
            ),
            {
                "order_pk": order_pk,
                "ext": f"TEST_ALERT_LINE_{suffix}",
                "spu_pk": spu_pk,
            },
        ).scalar_one()
    )
    case_pk = int(
        session.execute(
            text(
                "INSERT INTO after_sales.cases "
                "(shop_pk, order_pk, external_case_id, case_type, status, "
                " reason_code, reason_text, refund_amount, currency, "
                " created_at_source, handled_at, handled_by) "
                "VALUES (:shop_pk, :order_pk, :ext, 'RETURN_AND_REFUND', "
                " 'AWAITING_BUYER_SHIP', :reason, 'TEST size issue', 528687, "
                " 'VND', :created, :handled_at, :handled_by) RETURNING id"
            ),
            {
                "shop_pk": shop_pk,
                "order_pk": order_pk,
                "ext": f"TEST_ALERT_CASE_{suffix}",
                "reason": reason_code,
                "created": datetime(2026, 12, 10, 2, 0, tzinfo=UTC),
                "handled_at": datetime(2026, 12, 10, 3, 0, tzinfo=UTC)
                if handled
                else None,
                "handled_by": "TEST_operator" if handled else None,
            },
        ).scalar_one()
    )
    session.execute(
        text(
            "INSERT INTO after_sales.case_lines "
            "(case_id, sales_order_line_id, external_case_line_id, "
            " quantity, refund_amount, currency) "
            "VALUES (:case_pk, :line_pk, :ext, 1, 528687, 'VND')"
        ),
        {
            "case_pk": case_pk,
            "line_pk": line_pk,
            "ext": f"TEST_ALERT_CL_{suffix}",
        },
    )
    return case_pk


def _seed_case(
    session: Session,
    suffix: str,
    *,
    reason_code: str = "ecom_reason_size_issue",
    handled: bool = False,
    with_spu: bool = True,
) -> dict[str, int]:
    """One shop + one SPU + one hitting case (single-case scenarios)."""
    base = _seed_shop_and_spu(session, suffix, with_spu=with_spu)
    case_pk = _add_case(
        session,
        shop_pk=base["shop_pk"],
        spu_pk=base["spu_pk"],
        suffix=suffix,
        reason_code=reason_code,
        handled=handled,
    )
    return {
        "shop_pk": base["shop_pk"],
        "spu_pk": base["spu_pk"] if base["spu_pk"] is not None else -1,
        "case_pk": case_pk,
    }


class TestFindAlertCandidates:
    def test_groups_hits_by_spu_and_reason(self, db_session: Session) -> None:
        base = _seed_shop_and_spu(db_session, "A")
        for index in range(2):
            _add_case(
                db_session,
                shop_pk=base["shop_pk"],
                spu_pk=base["spu_pk"],
                suffix=f"A{index}",
            )
        groups = find_alert_candidates(db_session, _config())
        assert len(groups) == 1
        group = groups[0]
        assert group.reason_code == "ecom_reason_size_issue"
        assert group.hit_count == 2
        assert group.spu_id == "TEST_ALERT_SPU_A"
        assert all(fact.order_id.startswith("TEST_ALERT_ORDER_") for fact in group.cases)

    def test_reason_match_is_case_insensitive(self, db_session: Session) -> None:
        _seed_case(db_session, "B1", reason_code="ECOM_REASON_SIZE_ISSUE")
        groups = find_alert_candidates(db_session, _config())
        assert len(groups) == 1

    def test_handled_cases_are_excluded(self, db_session: Session) -> None:
        _seed_case(db_session, "C1", handled=True)
        assert find_alert_candidates(db_session, _config()) == []

    def test_unattributable_cases_fall_back_to_shop_group(
        self, db_session: Session
    ) -> None:
        _seed_case(db_session, "D1", with_spu=False)
        groups = find_alert_candidates(db_session, _config())
        assert len(groups) == 1
        group = groups[0]
        assert group.spu_pk is None
        assert group.spu_id is None
        assert group.hit_count == 1

    def test_spu_attributed_case_does_not_enter_shop_group(
        self, db_session: Session
    ) -> None:
        _seed_case(db_session, "D2")
        groups = find_alert_candidates(db_session, _config())
        assert len(groups) == 1
        assert groups[0].spu_pk is not None

    def test_already_sent_cases_are_excluded(self, db_session: Session) -> None:
        seeded = _seed_case(db_session, "E1")
        send = ReasonAlertSend(
            shop_pk=seeded["shop_pk"],
            spu_pk=seeded["spu_pk"],
            reason_code="ecom_reason_size_issue",
            hit_count=1,
            status="sent",
        )
        db_session.add(send)
        db_session.flush()
        db_session.add(
            ReasonAlertSendCase(send_id=send.id, case_id=seeded["case_pk"])
        )
        db_session.flush()
        assert find_alert_candidates(db_session, _config()) == []

    def test_failed_send_does_not_retire_cases(self, db_session: Session) -> None:
        seeded = _seed_case(db_session, "F1")
        send = ReasonAlertSend(
            shop_pk=seeded["shop_pk"],
            spu_pk=seeded["spu_pk"],
            reason_code="ecom_reason_size_issue",
            hit_count=1,
            status="failed",
            error="WEBHOOK_HTTP_500",
        )
        db_session.add(send)
        db_session.flush()
        groups = find_alert_candidates(db_session, _config())
        assert len(groups) == 1

    def test_shop_level_sent_retires_shop_group(self, db_session: Session) -> None:
        seeded = _seed_case(db_session, "F2", with_spu=False)
        send = ReasonAlertSend(
            shop_pk=seeded["shop_pk"],
            spu_pk=None,
            reason_code="ecom_reason_size_issue",
            hit_count=1,
            status="sent",
        )
        db_session.add(send)
        db_session.flush()
        db_session.add(
            ReasonAlertSendCase(send_id=send.id, case_id=seeded["case_pk"])
        )
        db_session.flush()
        assert find_alert_candidates(db_session, _config()) == []

    def test_spu_send_does_not_retire_shop_group(self, db_session: Session) -> None:
        base = _seed_shop_and_spu(db_session, "F3")
        case_pk = _add_case(
            db_session, shop_pk=base["shop_pk"], spu_pk=None, suffix="F3"
        )
        send = ReasonAlertSend(
            shop_pk=base["shop_pk"],
            spu_pk=base["spu_pk"],
            reason_code="ecom_reason_size_issue",
            hit_count=1,
            status="sent",
        )
        db_session.add(send)
        db_session.flush()
        db_session.add(ReasonAlertSendCase(send_id=send.id, case_id=case_pk))
        db_session.flush()
        groups = find_alert_candidates(db_session, _config())
        assert len(groups) == 1
        assert groups[0].spu_pk is None


class TestDecideAlertGroups:
    def _due(self, db_session: Session, count: int, **config_overrides):
        base = _seed_shop_and_spu(db_session, "G")
        for index in range(count):
            _add_case(
                db_session,
                shop_pk=base["shop_pk"],
                spu_pk=base["spu_pk"],
                suffix=f"G{index}",
            )
        config = _config(**config_overrides)
        candidates = find_alert_candidates(db_session, config)
        now = datetime(2026, 12, 11, 3, 0, tzinfo=UTC)  # 10:00 UTC+7
        return decide_alert_groups(db_session, config, candidates, now=now)

    def test_below_threshold_not_due(self, db_session: Session) -> None:
        assert self._due(db_session, 2, hitThreshold=3) == []

    def test_at_threshold_is_due(self, db_session: Session) -> None:
        due = self._due(db_session, 3, hitThreshold=3)
        assert len(due) == 1
        assert due[0].hit_count == 3

    def test_daily_cap_blocks_second_send_same_day(self, db_session: Session) -> None:
        seeded = _seed_case(db_session, "H1")
        send = ReasonAlertSend(
            shop_pk=seeded["shop_pk"],
            spu_pk=seeded["spu_pk"],
            reason_code="ecom_reason_size_issue",
            hit_count=3,
            status="sent",
            sent_at=datetime(2026, 12, 11, 1, 0, tzinfo=UTC),  # 08:00 UTC+7 同日
        )
        db_session.add(send)
        db_session.flush()
        config = _config(hitThreshold=1, maxSendsPerDay=1)
        candidates = find_alert_candidates(db_session, config)
        now = datetime(2026, 12, 11, 3, 0, tzinfo=UTC)
        assert decide_alert_groups(db_session, config, candidates, now=now) == []

    def test_yesterdays_send_does_not_count_against_cap(
        self, db_session: Session
    ) -> None:
        seeded = _seed_case(db_session, "I1")
        # 2026-12-10 16:30 UTC = 2026-12-10 23:30 UTC+7（前一 UTC+7 日）
        send = ReasonAlertSend(
            shop_pk=seeded["shop_pk"],
            spu_pk=seeded["spu_pk"],
            reason_code="ecom_reason_size_issue",
            hit_count=3,
            status="sent",
            sent_at=datetime(2026, 12, 10, 16, 30, tzinfo=UTC),
        )
        db_session.add(send)
        db_session.flush()
        config = _config(hitThreshold=1, maxSendsPerDay=1)
        candidates = find_alert_candidates(db_session, config)
        now = datetime(2026, 12, 11, 3, 0, tzinfo=UTC)
        assert len(decide_alert_groups(db_session, config, candidates, now=now)) == 1

    def test_daily_cap_applies_to_shop_group(self, db_session: Session) -> None:
        seeded = _seed_case(db_session, "I2", with_spu=False)
        send = ReasonAlertSend(
            shop_pk=seeded["shop_pk"],
            spu_pk=None,
            reason_code="ecom_reason_size_issue",
            hit_count=1,
            status="sent",
            sent_at=datetime(2026, 12, 11, 1, 0, tzinfo=UTC),  # 08:00 UTC+7 同日
        )
        db_session.add(send)
        db_session.flush()
        config = _config(hitThreshold=1, maxSendsPerDay=1)
        candidates = find_alert_candidates(db_session, config)
        now = datetime(2026, 12, 11, 3, 0, tzinfo=UTC)
        assert decide_alert_groups(db_session, config, candidates, now=now) == []

    def test_shop_group_daily_cap_is_per_shop(self, db_session: Session) -> None:
        capped = _seed_case(db_session, "I3", with_spu=False)
        other = _seed_case(db_session, "I4", with_spu=False)
        send = ReasonAlertSend(
            shop_pk=capped["shop_pk"],
            spu_pk=None,
            reason_code="ecom_reason_size_issue",
            hit_count=1,
            status="sent",
            sent_at=datetime(2026, 12, 11, 1, 0, tzinfo=UTC),
        )
        db_session.add(send)
        db_session.flush()
        config = _config(hitThreshold=1, maxSendsPerDay=1)
        candidates = find_alert_candidates(db_session, config)
        now = datetime(2026, 12, 11, 3, 0, tzinfo=UTC)
        due = decide_alert_groups(db_session, config, candidates, now=now)
        assert len(due) == 1
        assert due[0].shop_pk == other["shop_pk"]


class TestBuildAlertMessage:
    def test_message_contains_spu_reason_and_hits(
        self, db_session: Session
    ) -> None:
        _seed_case(db_session, "J1")
        config = _config(hitThreshold=1)
        group = find_alert_candidates(db_session, config)[0]
        message = build_alert_message(group, config)
        assert "TEST_ALERT_SPU_J1" in message
        assert "ecom_reason_size_issue" in message
        assert "累计命中：1 次" in message
        assert "TEST_ALERT_CASE_J1" in message
        assert "528,687.00 VND" in message
        assert "售后管理" in message

    def test_shop_group_message_marks_shop_level(self, db_session: Session) -> None:
        _seed_case(db_session, "J2", with_spu=False)
        config = _config(hitThreshold=1)
        group = find_alert_candidates(db_session, config)[0]
        message = build_alert_message(group, config)
        assert "店铺级" in message
        assert "SPU：" not in message
        assert "TEST_ALERT_CASE_J2" in message

    def test_message_prefers_zh_label_and_drops_spu_title(
        self, db_session: Session
    ) -> None:
        _seed_case(db_session, "J3")
        config = _config(hitThreshold=1)
        group = find_alert_candidates(db_session, config)[0]
        message = build_alert_message(
            group, config, {"ecom_reason_size_issue": "尺码问题"}
        )
        assert "原因：尺码问题（ecom_reason_size_issue）" in message
        assert "TEST size issue" not in message
        # SPU 标题（多语言全文描述）不进告警正文，只保留 SPU id
        assert "TEST Alert Polo" not in message
        assert f"SPU：{group.spu_id}" in message

    def test_message_falls_back_to_reason_text_without_label(
        self, db_session: Session
    ) -> None:
        _seed_case(db_session, "J4")
        config = _config(hitThreshold=1)
        group = find_alert_candidates(db_session, config)[0]
        message = build_alert_message(group, config, {})
        assert "原因：TEST size issue（ecom_reason_size_issue）" in message

    def test_message_uses_shop_alias_over_account_name(
        self, db_session: Session
    ) -> None:
        seeded = _seed_case(db_session, "J5")
        db_session.execute(
            text(
                "UPDATE commerce.shops SET shop_alias = 'TEST 港湾小店' "
                "WHERE id = :shop_pk"
            ),
            {"shop_pk": seeded["shop_pk"]},
        )
        db_session.flush()
        config = _config(hitThreshold=1)
        group = next(
            item
            for item in find_alert_candidates(db_session, config)
            if item.shop_pk == seeded["shop_pk"]
        )
        message = build_alert_message(group, config)
        assert "售后原因预警｜TEST 港湾小店" in message
        assert "TEST_ALERT_SHOP_J5" not in message
