"""A claiming phone must learn why nothing is eligible, not just "no work"."""

from __future__ import annotations

import pytest

from tests.publishing_daily.test_repository import (
    _claim,
    _finish,
    _permit,
    _precheck,
    _setup,
)
from tts_erp_v2.db.models.publishing_daily import DailyResourceLease

pytestmark = [pytest.mark.domain_publishing]


def test_claim_reports_a_store_blocked_by_its_precheck(db_session):
    actor, _batch, credentials = _setup(db_session)
    action = _claim(db_session, actor, credentials)["action"]
    assert action["operation"] == "precheck_device"
    _permit(db_session, actor, credentials, action, "observe")
    _finish(db_session, actor, credentials, action, "blocked",
            {"noInFlight": True, "reasonCode": "TEST_ACCOUNT_MISMATCH"})

    result = _claim(db_session, actor, credentials)
    assert result["status"] == "wait"
    assert result["reason"] == "STORE_PRECONDITION_NOT_PASSED"
    assert result["blocked"][0]["deviceSerial"] == "TEST_phone"
    assert result["blocked"][0]["operation"] == "publish_one"


def test_claim_reports_a_quarantined_phone(db_session):
    actor, _batch, credentials = _setup(db_session)
    _precheck(db_session, actor, credentials)
    lease = db_session.get(DailyResourceLease, "device:TEST_phone")
    lease.state = "quarantined"
    db_session.flush()

    result = _claim(db_session, actor, credentials)
    assert result["status"] == "wait"
    assert result["reason"] == "RESOURCE_QUARANTINED"
    assert result["blocked"][0]["deviceSerial"] == "TEST_phone"


def test_claim_still_reports_plain_wait_when_there_is_no_work(db_session):
    actor, batch, credentials = _setup(db_session)
    batch.phase = "complete"
    db_session.flush()

    result = _claim(db_session, actor, credentials)
    assert result["status"] == "wait"
    assert result["reason"] == "NO_ELIGIBLE_WORK"
