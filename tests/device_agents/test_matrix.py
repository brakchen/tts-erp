"""Simulated E12–E14. No ADB, production host or publishing operation."""

import hashlib
import secrets
import time
from contextlib import ExitStack
from datetime import timedelta
from uuid import uuid4

from fastapi import Request
from fastapi.testclient import TestClient

from tests.device_agents.test_gateway import HELLO, URL, gateway_app, register
from tests.device_agents.test_readiness import seed_ready
from tts_erp_v2.api.v2.device_agents import Revoke, revoke
from tts_erp_v2.db.models.config import RuntimeConfigRevision
from tts_erp_v2.db.models.device_agents import DeviceAgentObservation, DeviceAgentShop
from tts_erp_v2.db.models.device_routes import (
    DeviceAgentCredential,
    DeviceAgentPolicy,
    DeviceAgentRevision,
    DeviceRoute,
)
from tts_erp_v2.db.models.publishing_daily import (
    DailyDeviceBinding,
    DailyDeviceControlLease,
)
from tts_erp_v2.db.models.security import ApiKey
from tts_erp_v2.publishing.daily.device_control import (
    issue_session,
    refresh_token,
    release,
)


def test_matrix(db_session, monkeypatch):
    db = db_session
    app = gateway_app(db)
    now, shop, a, policy = seed_ready(db, monkeypatch)
    b, _, headers_b = register(db)
    a.last_heartbeat_at = b.last_heartbeat_at = now
    b.scan_state = "ok"
    b.local_remote_allowed = True
    key = secrets.token_hex(32)
    actor = "key:" + key
    token = secrets.token_urlsafe(32)
    headers_a = {"Authorization": "Bearer " + token}
    payload = {"presenceSeconds": 30, "pollSeconds": 60, "remoteAllowed": True}
    db.add_all(
        [
            DeviceAgentCredential(
                agent_id=a.id,
                token_hash=hashlib.sha256(
                    ("device-agent:v1:" + token).encode()
                ).hexdigest(),
                expires_at=now + timedelta(days=1),
            ),
            ApiKey(key_hash=key, key_prefix="TEST", role="readwrite", status="active"),
            RuntimeConfigRevision(
                config_key=policy.source_key,
                version=1,
                payload=payload,
                created_by="TEST",
            ),
            DeviceAgentShop(agent_id=b.id, shop_pk=shop),
            DeviceAgentPolicy(
                agent_id=b.id,
                assignment_version=1,
                target_version=1,
                applied_version=1,
                is_available=True,
                source_key=policy.source_key,
            ),
            DeviceAgentRevision(
                agent_id=b.id,
                version=1,
                source_key=policy.source_key,
                source_version=1,
                assignment_version=1,
                payload=payload,
            ),
        ]
    )
    for i in range(4):
        serial = f"TESTPHONE{i}"
        phone = db.get(DeviceAgentObservation, (a.id, serial))
        phone.observed_at = now
        if i >= 2:
            phone.present = False
            db.get(DeviceRoute, serial).agent_id = b.id
            db.add(
                DeviceAgentObservation(
                    agent_id=b.id,
                    device_serial=serial,
                    epoch=1,
                    seq=1,
                    present=True,
                    adb_state="device",
                    remote_allowed=True,
                    observed_at=now,
                )
            )
    db.commit()
    viewer = "/v2/device-agents/viewer"
    monkeypatch.setenv("TTS_ERP_DEVICE_AGENT_ORIGINS", "https://test.invalid")
    monkeypatch.setenv("TTS_ERP_DEVICE_AGENT_GATEWAY_URL", "wss://testserver" + viewer)
    with TestClient(app) as client, ExitStack() as stack:

        def socket(path, headers):
            return stack.enter_context(client.websocket_connect(path, headers=headers))

        ca = socket(URL, headers_a)
        cb = socket(URL, headers_b)
        for ch, epoch in ((ca, 2), (cb, 1)):
            ch.send_json(HELLO | {"epoch": epoch})
            assert ch.receive_json()["type"] == "ready"

        def command(fn):
            with app.state.gateway_db() as session:
                result = fn(session)
                session.commit()
                return result

        def start(serial, ch, headers, retry=None):
            result = command(
                lambda db: (
                    refresh_token(db, actor, retry)
                    if retry
                    else issue_session(db, actor, {"deviceSerial": serial})
                )
            )
            web = socket(viewer, {"origin": "https://test.invalid"})
            web.send_json({"type": "attach", "ticket": result["ticket"]})
            opened = ch.receive_json()
            assert opened["serial"] == serial
            stream = socket("/v2/device-agents/me/stream", headers)
            stream.send_json(
                {
                    k: opened[k]
                    for k in ("streamId", "channelId", "sid", "generation", "epoch")
                }
                | {"type": "bind"}
            )
            meta = {
                "type": "meta",
                "codec": "avc1.64001e",
                "width": 640,
                "height": 360,
                "rotation": 0,
                "displayVersion": 1,
            }
            stream.send_json(meta)
            assert web.receive_json() == meta | {
                "flowControl": "ack-v1",
                "frameSync": "probe-v1",
            }
            report = {
                "type": "close",
                "reason": "network",
                "streamId": opened["streamId"],
                "sid": opened["sid"],
            }
            return web, stream, result, report

        # Loss of the upload alone can retain the lease, not the ticket.
        aw, stream, first, report = start("TESTPHONE0", ca, headers_a)
        ca.send_json(report)
        stream.close(code=1006)
        assert aw.receive()["code"] == 1001
        assert ca.receive_json()["type"] == "close"
        aw, stream, renewed, fresh = start("TESTPHONE0", ca, headers_a, first)
        assert renewed["sessionId"] == first["sessionId"]
        assert renewed["ticket"] != first["ticket"]
        assert fresh["streamId"] != report["streamId"]
        # Another agent, the previous stream and the wrong session cannot
        # turn an old agent's unclassified disconnect into a retry.
        cb.send_json(fresh)
        ca.send_json(report)
        ca.send_json(fresh | {"sid": str(uuid4())})
        stream.close(code=1006)
        assert aw.receive()["code"] == 4004
        assert ca.receive_json()["type"] == "close"
        assert not command(lambda db: release(db, actor, renewed))["released"]

        bw, bs, _, _ = start("TESTPHONE2", cb, headers_b)

        # A change to publishing should not close this long-lived control stream.
        def disable_publishing(db):
            binding = db.get(DailyDeviceBinding, "TESTPHONE2")
            binding.enabled = False
            binding.version += 1

        command(disable_publishing)
        for seq, cause in enumerate(
            ["pause", "disable", "unplug", "route", "force", "revoke"], 1
        ):
            aw, stream, old, report = start("TESTPHONE0", ca, headers_a)
            event = {"type": "key", "key": "back", "seq": 1}
            aw.send_json(event)
            assert stream.receive_json() == event

            def change(db, cause=cause):
                if cause == "force":
                    return issue_session(
                        db, actor, {"deviceSerial": "TESTPHONE0", "force": True}
                    )
                if cause == "revoke":
                    return revoke(
                        a.id,
                        Revoke(requestId=str(uuid4()), reason="TEST"),
                        Request({"type": "http", "user_id": 1}),
                        db,
                    )
                if cause == "pause":
                    a.local_remote_allowed = False
                if cause == "route":
                    db.get(DeviceRoute, "TESTPHONE0").state = "blocked"
                phone = db.get(DeviceAgentObservation, (a.id, "TESTPHONE0"))
                if cause == "disable":
                    phone.remote_allowed = False
                if cause == "unplug":
                    phone.present = False

            t = time.monotonic()
            replacement = command(change)
            if cause in ("pause", "unplug", "revoke"):
                ca.send_json(report)
                stream.close(code=1006)
            code = aw.receive()["code"]
            elapsed = time.monotonic() - t
            print(f"TEST_MATRIX {cause} {code} {elapsed:.3f}s")
            assert elapsed < 5
            assert code == {"force": 4001, "unplug": 4004}.get(cause, 4003)
            assert ca.receive_json()["type"] == "close"
            assert not command(lambda db, old=old: release(db, actor, old))["released"]
            if cause == "force":
                assert command(
                    lambda db, replacement=replacement: release(db, actor, replacement)
                )["released"]

            def reset(db):
                a.local_remote_allowed = True
                db.get(DeviceRoute, "TESTPHONE0").state = "active"
                phone = db.get(DeviceAgentObservation, (a.id, "TESTPHONE0"))
                phone.present = phone.remote_allowed = True
                for spare in ("TESTPHONE0", "TESTPHONE1", "TESTPHONE3"):
                    assert not db.get(DailyDeviceControlLease, spare)

            if cause != "revoke":
                command(reset)
            probe = {"type": "key", "key": "home", "seq": seq}
            bw.send_json(probe)
            assert bs.receive_json() == probe
