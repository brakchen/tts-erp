from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from tts_erp_v2.db.models.publishing_daily import DailyExecutionSession
from tts_erp_v2.publishing.daily import service
from tests.publishing_daily.test_repository import _claim, _setup

pytestmark = [pytest.mark.domain_publishing]


@pytest.mark.parametrize("waiting", [True, False])
def test_new_poll_refreshes_presence_but_cached_replay_does_not(db_session, monkeypatch, waiting):
    actor, batch, credentials = _setup(db_session)
    if waiting:
        batch.phase = "complete"
    else:
        _claim(db_session, actor, credentials)
    owner = db_session.get(DailyExecutionSession, UUID(credentials["executionSessionId"]))
    now = datetime.now(UTC)
    owner.last_seen_at = now - timedelta(hours=1)
    db_session.flush()
    monkeypatch.setattr(service, "database_now", lambda _session: now)
    request = {**credentials, "requestId": str(uuid4())}
    result = service.claim_work(db_session, actor, request)
    assert result["status"] == ("wait" if waiting else "action")
    db_session.flush()
    db_session.expire(owner)
    assert owner.last_seen_at == now

    later = now + timedelta(seconds=5)
    monkeypatch.setattr(service, "database_now", lambda _session: later)
    assert service.claim_work(db_session, actor, request) == result
    assert owner.last_seen_at == now
    service.claim_work(db_session, actor, {**credentials, "requestId": str(uuid4())})
    db_session.flush()
    db_session.expire(owner)
    assert owner.last_seen_at == later
