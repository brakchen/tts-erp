from datetime import UTC, datetime, timedelta

import pytest

from tts_erp_v2.db.models.publishing_daily import DailyHold, DailyResourceLease
from tts_erp_v2.publishing.daily.resources import device_blocked
from tts_erp_v2.publishing.repository import claim_one

pytestmark = [pytest.mark.domain_api]


def test_expired_daily_lease_still_blocks_manual_claim(db_session):
    serial = "TEST_daily_manual_phone"
    db_session.add(DailyResourceLease(resource_key="device:" + serial, state="leased",
        lease_expires_at=datetime.now(UTC) - timedelta(hours=1)))
    db_session.flush()
    assert device_blocked(db_session, serial)
    assert claim_one(db_session, "TEST_manual", serial) is None
    assert not device_blocked(db_session, "TEST_other_phone")


def test_captcha_hold_survives_idle_resource_and_acknowledgement(db_session):
    serial = "TEST_captcha_manual_phone"
    db_session.add(DailyResourceLease(resource_key="device:" + serial, state="idle"))
    hold = DailyHold(kind="captcha", scope_type="device", scope_key=serial,
                     created_by="TEST_actor", status="awaiting_human", acknowledged_by="TEST_actor")
    db_session.add(hold)
    db_session.flush()
    assert device_blocked(db_session, serial)
    hold.status = "resolved"
    db_session.flush()
    assert not device_blocked(db_session, serial)
