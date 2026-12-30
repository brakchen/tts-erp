from __future__ import annotations

from datetime import timedelta
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException, Request
from pydantic import ValidationError
from sqlalchemy.orm import Session

from tts_erp_v2.access import Role
from tts_erp_v2.access._policy import required_role
from tts_erp_v2.accounts.route_pages import required_pages
from tts_erp_v2.api.v2 import video_qc as api
from tts_erp_v2.db.models.media import MediaAsset
from tts_erp_v2.db.models.video_qc import QCJob, QCNode
from tts_erp_v2.media.object_store import MinioMediaStore
from tts_erp_v2.video_qc import contracts as c
from tts_erp_v2.video_qc import queue as q


def request(key: str = "TEST_owner") -> Request:
    return Request(
        {
            "type": "http",
            "auth_method": "bearer",
            "api_key_hash": key,
            "api_key_role": "readwrite",
            "headers": [],
        }
    )


def test_access_contract() -> None:
    for method, suffix, role in [
        ("GET", "dashboard", Role.READONLY),
        ("POST", "jobs", Role.READWRITE),
        ("POST", "nodes/123", Role.ADMIN),
        ("POST", "heartbeat", Role.READWRITE),
        ("POST", "jobs/jobid/finish", Role.READWRITE),
    ]:
        route = "/v2/video-qc/" + suffix
        assert required_role(method, route) is role
        assert required_pages(method, route, {}) == ("page:runninghub", "page:video-qc")
    with pytest.raises(HTTPException):
        q.owner(Request({"type": "http", "auth_method": "cookie"}))


def test_result_contract() -> None:
    data = {
        "initial": "可修复",
        "final": "通过",
        "duration": 15.0,
        "retained": 9.0,
        "seconds": 2.0,
        "reason": "TEST_missing",
        "sha256": "b" * 64,
        "version": "TEST_1",
        "rechecked": True,
        "hasReference": True,
        "incidents": [{"start": 5, "end": 6, "reason": "TEST_bad"}],
    }
    result = c.QCResult.model_validate(data)
    j = QCJob(settings=c.Settings().model_dump())
    api.verify(j, result)
    for partial in (
        {"rechecked": False},
        {"initial": "不通过"},
        {"retained": 17},
        {"incidents": [{"start": 6, "end": 20, "reason": "TEST_bad"}]},
        {"seconds": float("nan")},
    ):
        with pytest.raises(ValidationError):
            c.QCResult.model_validate(data | partial)
    with pytest.raises(HTTPException):
        api.verify(j, result.model_copy(update={"retained": 7.5}))
    with pytest.raises(ValidationError):
        c.Settings(maxJoins=2)


def node(db_session: Session) -> QCNode:
    n = QCNode(
        id=uuid4().hex,
        name="TEST_device",
        owner="TEST_owner",
        enabled=True,
        info={},
        seen=q.now(),
    )
    db_session.add(n)
    db_session.flush()
    return n


def test_queue_lease_recovery(db_session: Session) -> None:
    s = db_session
    n = node(s)
    other = node(s)
    a = MediaAsset(
        kind="video",
        filename="TEST_demo.mp4",
        content_type="video/mp4",
        size_bytes=1,
        bucket="TEST_dev",
        object_key="TEST_" + uuid4().hex,
        status="ready",
    )
    s.add(a)
    s.flush()
    j = QCJob(
        id=uuid4().hex,
        name=a.filename,
        actor="TEST_owner",
        source=a.id,
        target=n.id,
        state="queued",
        settings=c.Settings().model_dump(),
    )
    s.add(j)
    s.flush()
    assert q.claim(s, other.id) is None
    assert q.claim(s, n.id) is j
    first = c.Token(nodeId=n.id, lease=j.lease)
    assert q.claim(s, n.id) is j
    assert first.lease == j.lease and j.attempts == 1
    assert q.bound(s, request(), j.id, first) is j
    with pytest.raises(HTTPException):
        q.bound(s, request("TEST_stranger"), j.id, first)
    j.expires = q.now() - timedelta(seconds=1)
    s.flush()
    assert q.claim(s, n.id) is j
    assert j.attempts == 2 and j.lease != first.lease
    with pytest.raises(HTTPException):
        q.bound(s, request(), j.id, first)
    j.expires = q.now() - timedelta(seconds=1)
    j.attempts = 3
    s.flush()
    assert q.claim(s, n.id) is None
    assert j.state == "error"


def test_local_job_never_leased_to_other_node(db_session: Session) -> None:
    n = node(db_session)
    j = QCJob(
        id=uuid4().hex,
        name="TEST_local",
        actor=n.id,
        target=n.id,
        state="queued",
        settings=c.Settings().model_dump(),
    )
    db_session.add(j)
    db_session.flush()
    assert q.claim(db_session, n.id) is None
    n.enabled = False
    db_session.flush()
    with pytest.raises(HTTPException):
        q.access_node(db_session, request(), n.id)


@pytest.mark.parametrize("kind", ["video", "image"])
def test_source_url_uses_media_bucket(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    client = Mock(bucket="TEST_dev")
    client.presign_get.return_value = ("TEST_download", q.now())
    store = MinioMediaStore(client)
    monkeypatch.setattr(q, "_required_store", lambda: store)
    session = Mock(spec=Session)
    asset = MediaAsset(
        kind=kind, bucket="TEST_dev", status="ready", object_key="TEST_asset"
    )
    session.get.return_value = asset
    assert q.source_url(session, 1, kind) == "TEST_download"
    client.presign_get.assert_called_once_with(asset.object_key)
    asset.bucket = "TEST_other"
    with pytest.raises(HTTPException) as rejected:
        q.source_url(session, 1, kind)
    assert rejected.value.status_code == 409
    client.presign_get.assert_called_once()
