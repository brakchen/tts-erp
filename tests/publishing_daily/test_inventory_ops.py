from uuid import UUID

import pytest

from tts_erp_v2.publishing.daily import notifications
from tts_erp_v2.publishing.daily.domain import DailyError

from .test_inventory_scope import ACTOR, scope  # noqa: F401
from .test_submit_boundary import observe, permit, prepared

pytestmark = pytest.mark.domain_publishing


def test_summary(db_session, scope, monkeypatch):
    db = db_session
    params, facts, task = prepared(db)
    monkeypatch.setenv("DAILY_INVENTORY_SUBMIT", "1")
    grant = permit(db, params, "submit")
    monkeypatch.setenv("DAILY_INVENTORY_SUBMIT", "0")
    with pytest.raises(DailyError):
        permit(db, params, "submit")
    observe(db, params, 3, "submit", {**facts, "grantId": grant["grantId"], "clickReturned": True})
    report = notifications.inventory_summary(db, ACTOR)
    assert report["unscanned"] == 1 and report["knownExpected"] > 0
    assert "TEST_run" not in str(report)
    assert notifications.inventory_alerts(db, report) == 0
    assert notifications.inventory_alerts(db, report, lambda _: 1 / 0) == 0
    sent = []
    assert notifications.inventory_alerts(db, report, sent.append) > 0
    assert notifications.inventory_alerts(db, report, sent.append) == 0
    assert len({v["key"] for v in sent}) == len(sent)
    assert UUID(report["batchId"]) == task.batch_id
