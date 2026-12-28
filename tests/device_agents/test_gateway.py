import hashlib
import logging
import re
import secrets
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from threading import Lock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tts_erp_v2.db.models.device_agents import DeviceAgent
from tts_erp_v2.db.models.device_routes import DeviceAgentCredential
from tts_erp_v2.device_agents.app import create_app
from tts_erp_v2.device_agents.gateway import clear

URL = "/v2/device-agents/me/channel"
HELLO = {"type": "hello", "epoch": 1, "protocol": 1}


def register(db):
    token = secrets.token_urlsafe(32)
    node = DeviceAgent(
        installation_id=uuid4(),
        display_name="TEST",
        os="linux",
        agent_version="1",
        epoch=1,
    )
    db.add(node)
    db.flush()
    cred = DeviceAgentCredential(
        agent_id=node.id,
        token_hash=hashlib.sha256(("device-agent:v1:" + token).encode()).hexdigest(),
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    db.add(cred)
    db.commit()
    return node, cred, {"Authorization": "Bearer " + token}


def gateway_app(db_session):
    db = db_session
    app = create_app(enabled=True)
    # The isolated fixture shares one outer transaction. Serialize only that
    # connection, like a pool with capacity one.
    lock = Lock()

    @contextmanager
    def factory():
        with lock:
            try:
                yield db
            finally:
                db.rollback()

    app.state.gateway_db = factory
    return app


def test_channel(db_session):
    db = db_session
    app = gateway_app(db)
    node, cred, headers = register(db)
    other, _, second = register(db)
    with TestClient(app) as client:
        for invalid in (
            {},
            headers | {"cookie": "TEST"},
            headers | {"origin": "https://test.invalid"},
        ):
            with (
                pytest.raises(WebSocketDisconnect),
                client.websocket_connect(URL, headers=invalid),
            ):
                pytest.fail("invalid credentials")
        for msg in (HELLO | {"epoch": 2}, HELLO | {"extra": 1}, {"type": "ping"}):
            with client.websocket_connect(URL, headers=headers) as ws:
                ws.send_json(msg)
                assert ws.receive()["code"] == 4003
        with client.websocket_connect(URL, headers=headers) as first:
            first.send_json(HELLO)
            assert first.receive_json()["type"] == "ready"
            db.refresh(node)
            stale = node.channel_id
            with (
                client.websocket_connect(URL, headers=second) as peer,
                client.websocket_connect(URL, headers=headers) as new,
            ):
                peer.send_json(HELLO)
                assert peer.receive_json()["type"] == "ready"
                new.send_json(HELLO)
                ready = new.receive_json()
                assert ready["directVideo"] == "rtc-v1"
                assert ready["atomicTap"] == "tap-v1"
                assert first.receive()["code"] == 4001
                clear(db, node.id, stale)
                db.commit()
                db.refresh(node)
                assert str(node.channel_id) == ready["channelId"] != str(stale)
                assert node.channel_epoch == 1 and node.channel_seen_at
                for ch in (peer, new):
                    ch.send_json({"type": "ping"})
                    assert ch.receive_json() == {"type": "pong"}
                cred.expires_at = datetime.now(UTC) - timedelta(seconds=2)
                db.commit()
                new.send_json({"type": "ping"})
                assert new.receive()["code"] == 4003
                peer.send_json({"type": "ping"})
                assert peer.receive_json() == {"type": "pong"}
        assert not app.state.hub.nodes
    db.refresh(node)
    db.refresh(other)
    assert node.channel_id is None and other.channel_id is None

    # A fresh ASGI process has no inherited socket and must allocate a new ID.
    restarted = create_app(enabled=True)
    restarted.state.gateway_db = app.state.gateway_db
    with TestClient(restarted) as client:
        with client.websocket_connect(URL, headers=second) as ws:
            ws.send_json(HELLO)
            assert ws.receive_json()["channelId"] != ready["channelId"]
            ws.send_json({"type": "ping"})
            assert ws.receive_json() == {"type": "pong"}
        with client.websocket_connect(URL, headers=headers) as ws:
            ws.send_json(HELLO)
            assert ws.receive()["code"] == 4003


def test_relay(db_session, monkeypatch, caplog):
    from tests.device_agents.test_readiness import seed_ready
    from tts_erp_v2.db.models.config import RuntimeConfigRevision
    from tts_erp_v2.db.models.device_agents import DeviceAgentObservation
    from tts_erp_v2.db.models.device_routes import DeviceRoute
    from tts_erp_v2.db.models.publishing_daily import (
        DailyDeviceBinding,
        DailyDeviceControlLease,
    )
    from tts_erp_v2.device_agents import relay
    from tts_erp_v2.publishing.daily.device_control import issue_session

    caplog.set_level(logging.INFO, logger=relay._logger.name)
    monkeypatch.setattr(relay, "_log_budget", relay.SlidingWindow(60, 60))
    db = db_session
    app = gateway_app(db)
    now, shop, node, policy = seed_ready(db, monkeypatch)
    _, _, wrong = register(db)
    token = secrets.token_urlsafe(32)
    headers = {"Authorization": "Bearer " + token}
    node.last_heartbeat_at = now
    # The WebSocket exchange below must work without any publishing binding.
    serial = "TESTUNBOUND"
    db.add(
        DeviceAgentObservation(
            agent_id=node.id,
            device_serial=serial,
            epoch=node.epoch,
            seq=1,
            present=True,
            adb_state="device",
            remote_allowed=True,
            observed_at=now,
        )
    )
    db.add(
        DeviceRoute(
            device_serial=serial,
            agent_id=node.id,
            generation=1,
            state="active",
            changed_by="TEST",
        )
    )
    db.add(
        DeviceAgentCredential(
            agent_id=node.id,
            token_hash=hashlib.sha256(
                ("device-agent:v1:" + token).encode()
            ).hexdigest(),
            expires_at=now + timedelta(days=1),
        )
    )
    db.add(
        RuntimeConfigRevision(
            config_key=policy.source_key,
            version=1,
            payload={"presenceSeconds": 30, "pollSeconds": 60, "remoteAllowed": True},
            created_by="TEST",
        )
    )
    db.commit()
    viewer = "/v2/device-agents/viewer"
    stream = "/v2/device-agents/me/stream"
    origin = {"origin": "https://test.invalid"}
    monkeypatch.setenv("TTS_ERP_DEVICE_AGENT_ORIGINS", origin["origin"])
    monkeypatch.setenv(
        "TTS_ERP_DEVICE_AGENT_GATEWAY_URL", "wss://testserver:443" + viewer
    )
    with (
        TestClient(app) as client,
        client.websocket_connect(URL, headers=headers) as channel,
    ):
        channel.send_json(HELLO | {"epoch": 2})
        assert channel.receive_json()["type"] == "ready"
        from tts_erp_v2.db.models.security import ApiKey

        key_hash = secrets.token_hex(32)
        db.add(
            ApiKey(
                key_hash=key_hash, key_prefix="TEST", role="readwrite", status="active"
            )
        )
        assert db.get(DailyDeviceBinding, serial) is None
        result = issue_session(db, "key:" + key_hash, {"deviceSerial": serial})
        db.commit()
        from sqlalchemy import text

        from tts_erp_v2.device_agents.relay import grant, review

        # Inspect a stream in a savepoint without consuming the real attach ticket.
        with db.begin_nested() as probe:
            active = grant(db, result["ticket"])
            assert review(db, [active])[active.id] == active.until
            db.execute(
                text("UPDATE commerce.shops SET platform='tiktok' WHERE id=:shop"),
                {"shop": shop},
            )
            binding = DailyDeviceBinding(
                device_serial=serial,
                shop_pk=shop,
                machine_label=serial,
                machine_index=101,
                enabled=False,
                created_by="TEST",
                updated_by="TEST",
            )
            db.add(binding)
            db.flush()
            assert review(db, [active])[active.id] == active.until
            binding.deleted_at = now
            db.flush()
            assert review(db, [active])[active.id] == active.until
            db.get(DeviceAgentObservation, (node.id, serial)).remote_allowed = False
            db.flush()
            assert review(db, [active])[active.id] == 4003
            probe.rollback()
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect(
                viewer, headers={**origin, "host": "testserver:8443"}
            ),
        ):
            pytest.fail("port")
        attach = {"type": "attach", "ticket": result["ticket"]}
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect(
                viewer, headers={"origin": "https://evil.invalid"}
            ),
        ):
            pytest.fail("origin")
        # Race two attaches. Disconnect the winning viewer before the node binds.
        with (
            client.websocket_connect(viewer, headers=origin) as a,
            client.websocket_connect(viewer, headers=origin) as b,
        ):
            a.send_json(attach)
            b.send_json(attach)
            opening = channel.receive_json()
            assert opening["type"] == "open"
            a.close()
            b.close()
            assert channel.receive_json()["type"] == "close"
            assert sorted([a.receive()["code"], b.receive()["code"]]) == [4003, 4004]
        with app.state.gateway_db() as db:
            assert db.get(DailyDeviceControlLease, serial) is None
            result = issue_session(db, "key:" + key_hash, {"deviceSerial": serial})
            db.commit()
        attach["ticket"] = result["ticket"]
        with client.websocket_connect(viewer, headers=origin) as browser:
            browser.send_json(attach)
            opening = channel.receive_json()
            assert opening["type"] == "open" and opening["serial"] == serial
            bind = {
                k: opening[k]
                for k in ("streamId", "channelId", "sid", "generation", "epoch")
            } | {"type": "bind"}
            with client.websocket_connect(viewer, headers=origin) as replay:
                replay.send_json(attach)
                assert replay.receive()["code"] == 4003
            for creds, msg in ((wrong, bind), (headers, bind | {"generation": 99})):
                with client.websocket_connect(stream, headers=creds) as fake:
                    fake.send_json(msg)
                    assert fake.receive()["code"] == 4003
            with client.websocket_connect(stream, headers=headers) as phone:
                phone.send_json(bind)
                meta = {
                    "type": "meta",
                    "directVideo": "rtc-v1",
                    "atomicTap": "tap-v1",
                    "codec": "avc1.64001e",
                    "width": 640,
                    "height": 360,
                    "rotation": 0,
                    "displayVersion": 1,
                }
                phone.send_json(meta)
                assert browser.receive_json() == meta | {
                    "flowControl": "ack-v1",
                    "frameSync": "probe-v1",
                }
                phone.send_bytes(CONFIG)
                phone.send_bytes(KEY)
                assert browser.receive_bytes() == CONFIG
                assert browser.receive_bytes() == KEY
                browser.send_json({"type": "videoAck", "count": 1})
                probe = {"type": "videoProbe", "count": 1, "id": 2, "displayVersion": 1}
                browser.send_json(probe | {"displayVersion": 2})
                browser.send_json(probe)
                assert browser.receive_json() == probe | {"type": "videoCurrent"}
                browser.send_json(OFFER)
                assert phone.receive_json() == OFFER
                phone.send_json(ANSWER)
                assert browser.receive_json() == ANSWER
                # Extra negotiation packets are ignored in both directions.
                browser.send_json(OFFER)
                phone.send_json(ANSWER)
                phone.send_bytes(DELTA)
                assert browser.receive_bytes() == DELTA
                browser.send_json({"type": "videoAck", "count": 2})
                # ACKs and probes are local to this viewer and do not use input seq.
                key = {"type": "key", "key": "back", "seq": 1}
                browser.send_json(key)
                assert phone.receive_json() == key
                enter = {"type": "key", "key": "enter", "seq": 2}
                browser.send_json(enter)
                assert phone.receive_json() == enter
                text = {"type": "text", "text": "A闹🙂", "seq": 3}
                browser.send_json(text)
                assert phone.receive_json() == text
                first = TAP | {"seq": 4}
                browser.send_json(first)
                assert phone.receive_json() == first
                # Rotation retires direct video but can negotiate taps again.
                rotated = meta | {"rotation": 90, "displayVersion": 2}
                del rotated["directVideo"]
                phone.send_json(rotated)
                assert browser.receive_json() == rotated | {
                    "flowControl": "ack-v1",
                    "frameSync": "probe-v1",
                }
                second = TAP | {"seq": 5, "displayVersion": 2}
                browser.send_json(second)
                assert phone.receive_json() == second
                del rotated["atomicTap"]
                phone.send_json(rotated | {"displayVersion": 3, "rotation": 180})
                assert "atomicTap" not in browser.receive_json()
                browser.send_json(TAP | {"seq": 6, "displayVersion": 3})
                assert browser.receive()["code"] == 4004
                assert channel.receive_json()["type"] == "close"
            with app.state.gateway_db() as db:
                assert db.get(DailyDeviceControlLease, serial) is None
            with client.websocket_connect(stream, headers=headers) as late:
                late.send_json(bind)
                assert late.receive()["code"] == 4003

    messages = [r.getMessage() for r in caplog.records if r.name == relay._logger.name]
    attempts = {}
    for message in messages:
        match = re.fullmatch(
            r"device_relay attempt=(\d+) event=([a-z_]+) stage=([a-z_]+) "
            r"reason=([a-z_]+) elapsed_ms=\d+",
            message,
        )
        assert match
        attempts.setdefault(match[1], []).append(match[2])
    logs = "\n".join(messages)
    assert "stage=handshake reason=rejected" in logs
    assert "stage=ticket_check reason=rejected" in logs
    assert "event=bind_failed stage=node_check reason=rejected" in logs
    assert "event=end stage=stream reason=viewer_input_rejected" in logs
    assert [
        "start",
        "accepted",
        "ticket_ok",
        "open_sent",
        "bind_failed",
        "bind_failed",
        "node_bound",
        "end",
    ] in attempts.values()
    for private in (
        serial,
        token,
        key_hash,
        result["ticket"],
        bind["sid"],
        bind["channelId"],
        bind["streamId"],
        "TEST_PRIVATE_SDP",
        "192.168.10.12",
        text["text"],
        origin["origin"],
        "testserver",
    ):
        assert private not in logs


def test_upload_recovery_requires_current_channel_and_no_stop(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from tts_erp_v2.device_agents import gateway, relay

    async def run():
        hub = gateway.Hub()
        channel = gateway.Channel(None, 2)
        agent = uuid4()
        hub.nodes[agent] = channel
        ws = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(hub=hub)))
        stream = relay.Stream(
            uuid4(), 1, "TEST", agent, 2, 1, channel.id, "actor", datetime.now(UTC)
        )
        hub.streams[stream.id] = stream
        stream.ready.set()
        close = {"type": "close", "sid": str(stream.sid), "streamId": stream.id}
        report = close | {"reason": "network"}
        channel.epoch += 1
        gateway._close_stream(hub, agent, channel, report)
        channel.epoch -= 1
        hub.nodes[agent] = gateway.Channel(None, 2)
        gateway._close_stream(hub, agent, channel, report)
        assert not stream.upload_failed.is_set() and not stream.done.is_set()
        hub.nodes[agent] = channel

        async def review_during_stop(*args):
            # An ordinary (legacy or deliberate) close wins during review.
            gateway._close_stream(hub, agent, channel, close)
            return datetime.now(UTC) + timedelta(seconds=30)

        monkeypatch.setattr(relay, "run_db", review_during_stop)
        recovery = asyncio.create_task(relay._recover_upload(ws, stream))
        await asyncio.sleep(0)
        gateway._close_stream(hub, agent, channel, report)
        assert await recovery == "upload_recovery_denied"
        assert stream.code == 4004 and stream.done.is_set()

    asyncio.run(run())


def test_relay_diagnostics_budget_and_exit_reason(monkeypatch, caplog):
    from types import SimpleNamespace

    from tts_erp_v2.device_agents import relay

    caplog.set_level(logging.INFO, logger=relay._logger.name)
    monkeypatch.setattr(relay, "_log_budget", relay.SlidingWindow(1, 60))
    for _ in range(5):
        trace = relay._Trace()
        trace.log("start", "handshake")
        trace.log("end", "ticket_check", relay._failure(ValueError("TEST_PRIVATE")))
    messages = [r.getMessage() for r in caplog.records if r.name == relay._logger.name]
    assert len(messages) == 2
    assert "event=end stage=ticket_check reason=rejected" in messages[1]
    assert "TEST_PRIVATE" not in messages[1]
    stream = SimpleNamespace(code=4008)
    assert relay._relay_exit(stream, [], set()) == "node_bind_timeout"
    stopped = object()
    assert relay._relay_exit(stream, [stopped], {stopped}) == "lease_expired"
    video = SimpleNamespace(cancelled=lambda: False, exception=lambda: TimeoutError())
    assert (
        relay._relay_exit(stream, [None, None, None, video], [video])
        == "node_video_timeout"
    )


CONFIG = b"\1" + bytes(8) + b"\0\0\0\1\x67"
KEY = b"\2" + bytes(8) + b"\0\0\0\1\x65"
DELTA = b"\3" + bytes(8) + b"\0\0\0\1\x41"
MEDIA = (
    "m=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\n"
    "c=IN IP4 0.0.0.0\r\na=sctp-port:5000\r\na=ice-ufrag:TEST_PRIVATE_SDP\r\n"
)
HOST = "a=candidate:123 1 udp 1234567 192.168.10.12 50000 typ host ufrag test generation 0\r\n"
OFFER = {"type": "rtcOffer", "sdp": "v=0\r\n" + MEDIA}
ANSWER = {"type": "rtcAnswer", "sdp": "v=0\r\na=ice-lite\r\n" + MEDIA + HOST}
TAP = {"type": "touch", "phase": "tap", "x": 0.5, "y": 0, "displayVersion": 1, "seq": 1}


def test_direct_signaling_data_only_and_private_candidates():
    from tts_erp_v2.device_agents.relay import _valid_signal, valid_meta

    meta = {
        "type": "meta",
        "width": 640,
        "height": 360,
        "codec": "avc1.64001e",
        "displayVersion": 1,
        "rotation": 0,
    }
    assert valid_meta(meta) and valid_meta(meta | {"directVideo": "rtc-v1"})
    assert valid_meta(meta | {"atomicTap": "tap-v1"})
    for invalid in (True, None, 1, "tap-v2", ["tap-v1"]):
        assert not valid_meta(meta | {"atomicTap": invalid})
    assert not valid_meta(meta | {"directVideo": "rtc-v2"})
    assert not valid_meta(meta | {"directVideo": "rtc-v1", "extra": True})
    for msg, answer in ((OFFER, False), (ANSWER, True)):
        assert _valid_signal(msg, answer=answer)
        assert not _valid_signal(msg | {"seq": 1}, answer=answer)
        for bad in (
            None,
            [],
            "",
            "v=0\r\n",
            msg["sdp"] + MEDIA,
            msg["sdp"] + "m=video\r\n",
            msg["sdp"] + "a=" + "x" * 4096,
        ):
            assert not _valid_signal(msg | {"sdp": bad}, answer=answer)
    for line in (
        HOST,
        HOST.upper(),
        "a=remote-candidates:1 192.168.1.2 80",
        "a=ice-lite",
    ):
        assert not _valid_signal(OFFER | {"sdp": OFFER["sdp"] + line})
    for bad in (
        "8.8.8.8",
        "169.254.1.2",
        "127.0.0.1",
        "172.32.1.2",
        "test.local",
        "::1",
    ):
        sdp = ANSWER["sdp"] + HOST.replace("192.168.10.12", bad)
        assert not _valid_signal(ANSWER | {"sdp": sdp}, answer=True)
    for bad in (
        "",
        HOST.replace("udp", "tcp"),
        HOST.replace("host", "relay"),
        HOST.replace("50000", "65536"),
    ):
        assert not _valid_signal(
            ANSWER | {"sdp": ANSWER["sdp"].replace(HOST, bad)}, answer=True
        )


def test_direct_offer_accepts_one_canonical_lan_candidate_at_the_end():
    from tts_erp_v2.device_agents.relay import _valid_signal

    host = "a=candidate:1 1 UDP 2130706431 192.168.10.12 32768 typ host\r\n"
    for ip in ("192.168.10.12", "172.16.0.2", "172.31.0.2", "10.0.0.1"):
        for port in ("32768", "65535"):
            line = host.replace("192.168.10.12", ip).replace("32768", port)
            assert _valid_signal(OFFER | {"sdp": OFFER["sdp"] + line})
    assert _valid_signal(
        ANSWER | {"sdp": ANSWER["sdp"].replace("a=ice-lite\r\n", "")}, answer=True
    )
    for line in (
        host + host,
        host + "a=end-of-candidates\r\n",
        host.replace("\r\n", "\n"),
        host.replace("UDP", "udp"),
        host.replace("2130706431", "42"),
        host.replace("1 1", "1 2"),
        host.replace("host", "host generation 0"),
        host.replace("32768", "32767"),
        host.replace("32768", "65536"),
        *(
            host.replace("192.168.10.12", ip)
            for ip in (
                "192.168.10.0",
                "192.168.10.255",
                "192.168.01.2",
                "127.0.0.1",
                "8.8.8.8",
                "169.254.1.2",
                "172.32.1.2",
                "test.local",
                "::1",
            )
        ),
    ):
        assert not _valid_signal(OFFER | {"sdp": OFFER["sdp"] + line})


def test_direct_offer_needs_negotiation_and_does_not_consume_input_sequence():
    import asyncio
    import json
    from types import SimpleNamespace

    from tts_erp_v2.device_agents.relay import Frames, inputs

    async def run():
        frames = Frames()
        stream = SimpleNamespace(ready=asyncio.Event(), outbound=asyncio.Queue())
        packets = asyncio.Queue()
        ws = SimpleNamespace(receive=packets.get)
        reader = asyncio.create_task(inputs(ws, stream, frames))

        def send(msg):
            packets.put_nowait({"type": "websocket.receive", "text": json.dumps(msg)})

        async def verify_input(seq):
            key = {"type": "key", "key": "home", "seq": seq}
            send(key)
            assert await asyncio.wait_for(stream.outbound.get(), 1) == key

        try:
            stream.ready.set()
            send(OFFER)  # Old assistant, no negotiated capability.
            await verify_input(1)
            frames.direct = "available"
            send(OFFER | {"sdp": "invalid"})
            await verify_input(2)
            send(OFFER)
            assert await asyncio.wait_for(stream.outbound.get(), 1) == OFFER
            send(OFFER)
            await verify_input(3)
            send(OFFER)
            with pytest.raises(ValueError):
                await asyncio.wait_for(reader, 1)
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)

    asyncio.run(run())


def test_viewer_ack_legacy_and_strict_credit():
    from tts_erp_v2.device_agents.relay import ViewerWindow

    window = ViewerWindow()
    ack = {"type": "videoAck", "count": 1}
    with pytest.raises(ValueError):
        window.ack(ack)
    for _ in range(512):
        assert not window.full(100_000)
        window.sending(100_000)
    assert len(window.flight) == 128
    for invalid in (
        ack | {"seq": 1},
        {"type": "videoAck"},
        *(ack | {"count": n} for n in (True, 0, -1, "1", 1.0, 513)),
    ):
        with pytest.raises(ValueError):
            window.ack(invalid)
    window.ack(ack | {"count": 510})
    assert window.bytes == 200_000 and window.full(1)
    with pytest.raises(ValueError):
        window.ack(ack | {"count": 510})
    window.ack(ack | {"count": 512})
    assert not window.full(200_000)
    window.sending(200_000)
    assert window.full(1)
    window.ack(ack | {"count": 513})
    window.sending(16 * 1024)
    assert not window.full(8 * 1024)
    assert window.full(8 * 1024 + 1)


def test_viewer_adapts_to_delayed_acks_and_recovers_gradually(monkeypatch):
    from types import SimpleNamespace

    from tts_erp_v2.device_agents import relay

    now = 10
    monkeypatch.setattr(relay, "time", SimpleNamespace(monotonic=lambda: now))
    window = relay.ViewerWindow()

    def ack():
        window.ack({"type": "videoAck", "count": window.sent})

    def sample(delay=0.050):
        nonlocal now
        assert not window.full(1024)
        window.sending(1024)
        now += delay
        ack()

    sample()
    window.sending(1024)
    assert not window.full(1024)
    now += 0.250
    assert window.full(1024) and window.slow_acks == 0
    ack()
    assert window.slow_acks == 1
    assert not window.full(100_000)
    for _ in range(11):
        sample()
    sample(0.150)  # Break the fast streak without counting another slow ACK.
    for _ in range(11):
        sample()
    window.sending(1024)
    assert window.full(1)
    ack()
    for limit in (2, 3, 4, 4):
        window.sending(1024)
        assert not window.full(limit * 8192 - 1024)
        assert window.full(limit * 8192 - 1024 + 1)
        ack()
        for _ in range(11):
            sample()
    # A slow ACK must also shrink the window without a concurrent writer.
    sample(0.250)
    assert window.slow_acks == 2
    window.sending(1024)
    assert window.full(1)


def test_viewer_startup_backlog_cannot_inflate_window(monkeypatch):
    from types import SimpleNamespace

    from tts_erp_v2.device_agents import relay

    now = 10
    monkeypatch.setattr(relay, "time", SimpleNamespace(monotonic=lambda: now))
    window = relay.ViewerWindow()
    window.sending(1024)
    now += 1
    for _ in range(128):
        window.sending(1024)
    for count in range(1, 130):
        window.ack({"type": "videoAck", "count": count})
    # No RTT estimate for the evicted frame. No growth from queued ACKs.
    assert window.slow_acks == 0 and window.bytes == 0
    for _ in range(3):
        assert not window.full(1024)
        window.sending(1024)
    assert window.full(1024)


def test_slow_viewer_keeps_latest_chain_and_credit_across_rotation():
    import asyncio
    from types import SimpleNamespace

    from tts_erp_v2.device_agents.relay import Frames, write_viewer

    async def run():
        frames = Frames()
        packets = asyncio.Queue()
        ws = SimpleNamespace(send_bytes=packets.put, send_text=packets.put)
        writer = asyncio.create_task(write_viewer(ws, frames))

        async def receive(*expected):
            for packet in expected:
                assert await asyncio.wait_for(packets.get(), 1) == packet

        def ack(count):
            frames.window.ack({"type": "videoAck", "count": count})

        try:
            frames.push(CONFIG)
            frames.push(KEY)
            await receive(CONFIG, KEY)
            ack(1)
            for _ in range(10):
                frames.push(DELTA)
            await receive(*[DELTA] * 3)
            await asyncio.sleep(0)
            assert frames.window.sent == 4 and frames.queued == 7
            # Replace even the delta currently waiting for browser credit.
            frames.push(KEY + b"new")
            frames.push(DELTA + b"final")
            assert frames.discarded == 7
            ack(4)
            await receive(CONFIG, KEY + b"new", DELTA + b"final")
            assert frames.queued == 0
            # A large keyframe must wait for all previous data to drain.
            frames.reset()
            frames.put("rotated")
            frames.push(CONFIG + b"2")
            large = KEY + bytes(100_000)
            frames.push(large)
            frames.push(DELTA)
            await receive("rotated")
            ack(6)
            await receive(CONFIG + b"2", large)
            assert frames.window.full(len(DELTA))
            ack(7)
            await receive(DELTA)
            assert frames.window.sent == 8 and frames.window.peak_frames == 3
        finally:
            writer.cancel()
            await asyncio.gather(writer, return_exceptions=True)

    asyncio.run(run())


def test_viewer_ack_timeout_and_anonymous_flow_log(monkeypatch, caplog):
    import asyncio
    from types import SimpleNamespace

    from tts_erp_v2.device_agents import relay

    now = 10
    monkeypatch.setattr(relay, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(relay, "_log_budget", relay.SlidingWindow(1, 60))
    caplog.set_level(logging.INFO, logger=relay._flow_logger.name)
    frames = relay.Frames()
    frames.push(CONFIG)
    frames.push(KEY)
    frames.window.sending(len(KEY))
    now += 0.25
    frames.window.ack({"type": "videoAck", "count": 1})
    frames.window.sending(100_000)
    now += 9
    frames.push(b"\3" + (250_000).to_bytes(8, "big") + DELTA[9:] + b"TEST_PRIVATE")
    with pytest.raises(TimeoutError):
        asyncio.run(frames.reserve(len(DELTA)))
    frames.log(SimpleNamespace(number=17))
    assert "device_flow attempt=17" in caplog.text
    assert "upload_peak_ms=9000" in caplog.text
    assert "ack_peak_ms=250" in caplog.text
    assert "TEST_PRIVATE" not in caplog.text


def test_video_probe_requires_fully_drained_current_display():
    from tts_erp_v2.device_agents.relay import Frames

    frames = Frames()
    frames.display_version = 1
    req = {"type": "videoProbe", "count": 1, "id": 1, "displayVersion": 1}
    for bad in ({"extra": 1}, {"count": False}, {"id": 0}, {"displayVersion": 2**53}):
        with pytest.raises(ValueError):
            frames.probe(req | bad)
    frames.window.sending(500)
    frames.waiting = False
    frames.last_pts = 123
    assert not frames.current(req)
    frames.window.ack({"type": "videoAck", "count": 1})
    assert frames.current(req)
    assert not frames.current(req | {"count": 2})
    for field, value in {
        "last_pts": None,
        "waiting": True,
        "queued": 1,
        "writing_config": True,
        "upload_ms": 500,
    }.items():
        old = getattr(frames, field)
        setattr(frames, field, value)
        frames.probe(req)
        assert frames.q.empty()
        setattr(frames, field, old)
    frames.probe(req)
    frames.probe(req)
    assert frames.q.qsize() == 1
    # An intervening frame invalidates the unsent confirmation. A display
    # reset must discard it, never replay it as the new stream's meta.
    confirm = frames.q.get_nowait()
    frames.push(DELTA)
    assert not frames.current(confirm)
    frames.q.put_nowait(confirm)
    assert frames.reset() is None
    assert frames.size == 0 and frames.q.empty()


def test_atomic_tap_requires_current_display_and_strict_coordinates():
    from tts_erp_v2.device_agents.relay import allow_input

    assert not allow_input(TAP)
    assert not allow_input(TAP, tap_version=2)
    assert allow_input(TAP, tap_version=1)
    assert allow_input(TAP | {"x": 1, "y": 1.0}, tap_version=1)
    for phase in ("down", "move", "up", "cancel"):
        assert allow_input(TAP | {"phase": phase})
    for invalid in (
        {"x": False},
        {"x": -0.1},
        {"y": 1.01},
        {"y": float("nan")},
        {"y": float("inf")},
        {"seq": True},
        {"displayVersion": True},
        {"displayVersion": 1.0},
        {"serial": "TESTPHONE1"},
        {"atomicTap": "tap-v1"},
    ):
        assert not allow_input(TAP | invalid, tap_version=1)


def test_atomic_tap_consumes_two_actions_and_one_sequence(monkeypatch):
    import asyncio
    import json
    from types import SimpleNamespace

    from tts_erp_v2.device_agents import relay

    monkeypatch.setattr(relay, "time", SimpleNamespace(monotonic=lambda: 10))

    async def rejected_after(packets, accepted, tap_version):
        frames = relay.Frames()
        frames.tap_version = tap_version
        stream = SimpleNamespace(ready=asyncio.Event(), outbound=asyncio.Queue())
        stream.ready.set()
        pending = asyncio.Queue()
        for packet in packets:
            pending.put_nowait(
                {"type": "websocket.receive", "text": json.dumps(packet)}
            )
        ws = SimpleNamespace(receive=pending.get)
        with pytest.raises(ValueError):
            await asyncio.wait_for(relay.inputs(ws, stream, frames), 1)
        assert stream.outbound.qsize() == accepted
        assert [stream.outbound.get_nowait() for _ in range(accepted)] == packets[
            :accepted
        ]

    asyncio.run(rejected_after([TAP], 0, None))
    asyncio.run(rejected_after([TAP], 0, 2))
    asyncio.run(rejected_after([TAP, TAP], 1, 1))
    asyncio.run(rejected_after([TAP | {"seq": n} for n in range(1, 62)], 60, 1))


def test_input_whitelist():
    from tts_erp_v2.device_agents.relay import allow_input

    for key in (
        "back",
        "home",
        "recent",
        "enter",
        "backspace",
        "delete",
        "tab",
        "escape",
        "up",
        "down",
        "left",
        "right",
        "cursorHome",
        "cursorEnd",
        "pageUp",
        "pageDown",
        "insert",
    ):
        assert allow_input({"type": "key", "key": key, "seq": 1})
    assert allow_input({"type": "text", "text": "A闹🙂", "seq": 1})
    assert allow_input({"type": "text", "text": "🙂" * 300, "seq": 1})
    assert not allow_input({"type": "text", "text": "A" * 301, "seq": 1})
    assert not allow_input({"type": "text", "text": "", "seq": 1})
    assert not allow_input({"type": "text", "text": "TEST\x00", "seq": 1})
    assert not allow_input({"type": "text", "text": 1, "seq": 1})
    assert not allow_input({"type": "text", "text": "TEST\ud800", "seq": 1})
    assert not allow_input(
        {"type": "text", "text": "TEST", "seq": 1, "serial": "TESTPHONE1"}
    )
    assert not allow_input({"type": "key", "key": "power", "seq": 1})
    assert not allow_input({"type": "key", "key": "back", "text": "TEST", "seq": 1})
    assert not allow_input(
        {
            "type": "touch",
            "phase": "down",
            "x": 0.5,
            "y": 0.5,
            "displayVersion": 1,
            "seq": 1,
            "text": "TEST",
        }
    )


def test_bounded_video():
    from tts_erp_v2.device_agents.relay import Frames

    frames = Frames()
    frames.put("meta")
    frames.push(CONFIG)
    frames.push(KEY)
    for _ in range(128):
        frames.push(DELTA)
    assert frames.waiting
    frames.push(KEY)
    assert [frames.q.get_nowait() for _ in range(3)] == ["meta", CONFIG, KEY]
    with pytest.raises(ValueError):
        frames.push(bytes((4 << 20) + 1))
    with pytest.raises(ValueError):
        for _ in range(400):
            frames.push(KEY)


def test_still_frame_waits_for_lease(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from tts_erp_v2.device_agents.relay import Frames, video

    timeouts = []

    async def wait_for(coro, timeout):
        timeouts.append(timeout)
        return await coro

    async def receive():
        return {"type": "websocket.disconnect", "code": 1000}

    monkeypatch.setattr(asyncio, "wait_for", wait_for)
    stream = SimpleNamespace(node=SimpleNamespace(receive=receive))
    frames = Frames()
    with pytest.raises(WebSocketDisconnect):
        asyncio.run(video(stream, frames))
    frames.push(CONFIG)
    frames.push(KEY)
    with pytest.raises(WebSocketDisconnect):
        asyncio.run(video(stream, frames))
    assert timeouts == [20, None]


def test_bind_suppresses_disconnect_when_node_transport_closed(monkeypatch):
    import asyncio
    import json
    from types import SimpleNamespace
    from typing import ClassVar
    from uuid import uuid4

    from starlette.datastructures import Headers

    from tts_erp_v2.device_agents import relay

    bind_msg = {
        "type": "bind",
        "streamId": str(uuid4()),
        "channelId": str(uuid4()),
        "sid": str(uuid4()),
        "generation": 1,
        "epoch": 1,
    }

    class Done:
        def is_set(self):
            return False

        async def wait(self):
            return None

    class Stream:
        node = None
        ready = SimpleNamespace(set=lambda: None)
        done = Done()
        code = 4004

        def bind(self):
            return bind_msg

    stream = Stream()
    stream.id = bind_msg["streamId"]

    class Socket:
        app = SimpleNamespace(
            state=SimpleNamespace(
                hub=SimpleNamespace(
                    streams={bind_msg["streamId"]: stream},
                    handshakes=SimpleNamespace(check=lambda _client: None),
                )
            )
        )
        scope: ClassVar[dict[str, bytes]] = {"query_string": b""}
        headers = Headers({"authorization": "Bearer " + "A" * 43})
        client = SimpleNamespace(host="127.0.0.1")

        async def accept(self):
            return None

        async def receive(self):
            return {"type": "websocket.receive", "text": json.dumps(bind_msg)}

        async def close(self, code):
            raise WebSocketDisconnect(code=1006)

    async def run_db(_ws, _fn, *_args):
        return None

    monkeypatch.setattr(relay, "run_db", run_db)
    asyncio.run(relay.bind(Socket()))
