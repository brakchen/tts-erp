from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from tts_erp_v2.db.models.publishing_daily import DailyHold, DailyResourceLease
from tts_erp_v2.db.models.publishing_legacy import VideoPublishTask
from tts_erp_v2.publishing.daily.repository import manual_task_busy
from tts_erp_v2.publishing.daily.resources import device_blocked

pytestmark = [pytest.mark.domain_api]


def test_expired_daily_lease_still_blocks_manual_claim(db_session):
    serial = "TEST_daily_manual_phone"
    db_session.add(DailyResourceLease(resource_key="device:" + serial, state="leased",
        lease_expires_at=datetime.now(UTC) - timedelta(hours=1)))
    db_session.flush()
    # An expired lease still owns the phone until it is reconciled.
    assert device_blocked(db_session, serial)
    # The manual publisher is retired: the legacy table only carries leftovers,
    # and those still keep the phone busy for the daily chain.
    db_session.add(VideoPublishTask(
        client_request_id=uuid4(),
        caption="TEST_manual",
        original_filename="TEST_manual.mp4",
        content_type="video/mp4",
        size_bytes=1,
        object_bucket="TEST_video",
        object_key="TEST_manual_" + uuid4().hex,
        target_device_serial=serial,
        target_app_package="TEST_app",
        status="running",
        stage="downloading",
        lease_owner="TEST_lease_owner",
    ))
    db_session.flush()
    assert manual_task_busy(db_session, serial)
    assert not manual_task_busy(db_session, "TEST_other_phone")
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
