from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.config import RuntimeConfigItem
from tts_erp_v2.db.models.device_agents import (
    DeviceAgent,
    DeviceAgentObservation,
    DeviceAgentShop,
)
from tts_erp_v2.db.models.device_routes import (
    DeviceAgentPolicy,
    DeviceAgentRevision,
    DeviceRoute,
)
from tts_erp_v2.db.models.publishing_daily import DailyDeviceBinding
from tts_erp_v2.device_agents.readiness import control_status
from tts_erp_v2.publishing.daily.device_control import issue_session
from tts_erp_v2.publishing.daily.domain import DailyError
from tts_erp_v2.publishing.daily.service import list_device_bindings
from tts_erp_v2.runtime_config.validation import DEVICE_SCHEMA


def seed_ready(db_session: Session, monkeypatch):
    db = db_session
    now = datetime.now(UTC)
    monkeypatch.setattr(
        "tts_erp_v2.publishing.daily._service_bindings.database_now", lambda _: now
    )
    shop = db.scalar(
        text(
            "INSERT INTO commerce.shops (platform,shop_id) VALUES ('miaoshou','TEST_readiness') RETURNING id"
        )
    )
    old = now - timedelta(seconds=89)
    node = DeviceAgent(
        id=uuid4(),
        installation_id=uuid4(),
        display_name="TEST_node",
        agent_version="1",
        os="linux",
        epoch=2,
        last_seq=1,
        scan_state="ok",
        last_heartbeat_at=old,
        local_remote_allowed=True,
        channel_id=uuid4(),
        channel_epoch=2,
        channel_seen_at=now - timedelta(seconds=29),
    )
    db.add(node)
    db.flush()
    db.add(
        RuntimeConfigItem(
            config_key="device.agent.v1.test_ready",
            display_name="TEST_ready",
            json_schema=DEVICE_SCHEMA,
            published_version=1,
        )
    )
    policy = DeviceAgentPolicy(
        assignment_version=1,
        agent_id=node.id,
        target_version=1,
        applied_version=1,
        is_available=True,
        source_key="device.agent.v1.test_ready",
    )
    db.add_all(
        [
            DeviceAgentShop(agent_id=node.id, shop_pk=shop),
            policy,
            DeviceAgentRevision(
                agent_id=node.id,
                version=1,
                source_key="device.agent.v1.test_ready",
                source_version=1,
                assignment_version=1,
                payload={
                    "remoteAllowed": True,
                    "presenceSeconds": 30,
                    "pollSeconds": 60,
                },
            ),
        ]
    )
    for i in range(100):
        serial = f"TESTPHONE{i}"
        db.add_all(
            [
                DailyDeviceBinding(
                    device_serial=serial,
                    shop_pk=shop,
                    machine_label=serial,
                    machine_index=i + 1,
                    version=1,
                    enabled=True,
                    created_by="TEST",
                    updated_by="TEST",
                ),
                DeviceRoute(
                    device_serial=serial,
                    shop_pk=shop,
                    agent_id=node.id,
                    binding_version=1,
                    generation=1,
                    state="active",
                    changed_by="TEST",
                ),
                DeviceAgentObservation(
                    agent_id=node.id,
                    device_serial=serial,
                    epoch=2,
                    seq=1,
                    present=True,
                    adb_state="device",
                    remote_allowed=True,
                    observed_at=old,
                ),
            ]
        )
    db.flush()

    return now, shop, node, policy


def test_readiness(db_session: Session, monkeypatch):
    db = db_session
    now, shop, node, policy = seed_ready(db, monkeypatch)

    def items(allowed=True):
        db.flush()
        return list_device_bindings(
            db, "TEST_actor", {"shopPk": shop, "mayControl": allowed}
        )["items"]

    queries = []

    def count(*_):
        queries.append(1)

    conn = db.connection()
    event.listen(conn, "before_cursor_execute", count)
    try:
        result = items()
    finally:
        event.remove(conn, "before_cursor_execute", count)
    assert len(result) == 100 and len(queries) <= 14
    assert all(
        x["online"] and x["canControl"] and x["transport"] == "agent-stream-v1"
        for x in result
    )
    assert all(x["connectionHost"] == node.display_name for x in result)
    denied = items(False)[0]
    assert (
        "agentId" not in denied
        and denied["connectionHost"] is None
        and not denied["canControl"]
    )
    phone = db.get(DeviceAgentObservation, (node.id, "TESTPHONE0"))
    route = db.get(DeviceRoute, "TESTPHONE0")
    binding = db.get(DailyDeviceBinding, "TESTPHONE0")
    for row, key, value, reason in (
        (node, "last_heartbeat_at", now - timedelta(seconds=90), "HOST_OFFLINE"),
        (node, "channel_seen_at", now - timedelta(seconds=30), "CHANNEL_OFFLINE"),
        (node, "scan_state", "error", "SCAN_FAILED"),
        (route, "state", "blocked", "ROUTE_PENDING"),
        (phone, "adb_state", "unauthorized", "DEVICE_UNAUTHORIZED"),
        (phone, "epoch", 1, "DEVICE_OFFLINE"),
        (phone, "remote_allowed", False, "LOCAL_PAUSED"),
        (policy, "applied_version", 0, "POLICY_PENDING"),
        (node, "status", "revoked", "HOST_OFFLINE"),
    ):
        before = getattr(row, key)
        setattr(row, key, value)
        item = items()[0]
        assert (
            item["controlReason"] == reason
            and not item["canForce"]
            and not item["canControl"]
        )
        setattr(row, key, before)

    # Disabling or changing a publishing binding doesn't pause the host.
    binding.enabled = False
    binding.version += 1
    assert items()[0]["canControl"]
    route.state = "legacy"
    assert items()[0]["controlReason"] == "BINDING_DISABLED"
    route.state = "active"
    node.last_heartbeat_at = now - timedelta(seconds=90)
    monkeypatch.setenv("TTS_ERP_DEVICE_BRIDGE_URL", "https://bridge.invalid")
    monkeypatch.setenv("TTS_ERP_DEVICE_BRIDGE_SECRET", "TEST_" + "x" * 32)
    with pytest.raises(DailyError, match="HOST_OFFLINE"):
        issue_session(db, "TEST_actor", {"deviceSerial": "TESTPHONE0", "force": True})

    from sqlalchemy import select

    from tts_erp_v2.db.models.device_routes import (
        DeviceAgentCredential,
        DeviceAgentEvent,
    )
    from tts_erp_v2.db.models.publishing_daily import DailyDeviceControlLease
    from tts_erp_v2.device_agents.tickets import consume
    from tts_erp_v2.publishing.daily.device_control import (
        heartbeat,
        refresh_token,
        release,
    )

    monkeypatch.delenv("TTS_ERP_DEVICE_BRIDGE_URL")
    monkeypatch.delenv("TTS_ERP_DEVICE_BRIDGE_SECRET")
    monkeypatch.setenv(
        "TTS_ERP_DEVICE_AGENT_GATEWAY_URL",
        "wss://test.invalid/tts/v2/device-agents/viewer",
    )
    node.last_heartbeat_at = node.channel_seen_at = phone.observed_at = now
    db.add(
        DeviceAgentCredential(
            agent_id=node.id, token_hash="a" * 64, expires_at=now + timedelta(days=1)
        )
    )
    db.flush()
    actor = "TEST_actor"
    params = {"deviceSerial": "TESTPHONE0"}
    first = issue_session(db, actor, params)
    assert first["transport"] == "agent-stream-v1" and "_kick" not in first
    assert datetime.fromisoformat(first["expiresAt"]) - datetime.fromisoformat(
        first["ticketExpiresAt"]
    ) == timedelta(seconds=60)
    db.flush()
    consume(db, first["ticket"])
    with pytest.raises(DailyError, match="TICKET_INVALID"):
        consume(db, first["ticket"])
    with pytest.raises(DailyError, match="OCCUPIED"):
        issue_session(db, actor, params)
    with pytest.raises(DailyError, match="PREEMPTED"):
        heartbeat(db, "TEST_other", first)
    old = refresh_token(db, actor, first)
    db.flush()
    phone.remote_allowed = False
    db.flush()
    with pytest.raises(DailyError, match="LOCAL_PAUSED"):
        issue_session(db, actor, params | {"force": True})
    phone.remote_allowed = True
    db.flush()
    forced = issue_session(db, actor, params | {"force": True})
    db.flush()
    assert db.scalar(
        select(DeviceAgentEvent.id).where(DeviceAgentEvent.reason_code == "PREEMPTED")
    )
    with pytest.raises(DailyError, match="TICKET_INVALID"):
        consume(db, old["ticket"])
    assert not release(db, actor, first)["released"]
    assert heartbeat(db, actor, forced)["generation"] == forced["generation"]
    db.flush()
    node.channel_id = uuid4()
    db.flush()
    with pytest.raises(DailyError, match="PREEMPTED"):
        refresh_token(db, actor, forced)
    lease = db.get(DailyDeviceControlLease, "TESTPHONE0")
    lease.expires_at = now - timedelta(seconds=1)
    db.flush()
    for op in (heartbeat, refresh_token):
        with pytest.raises(DailyError, match="EXPIRED"):
            op(db, actor, forced)
    assert not release(db, actor, forced)["released"]

    from hashlib import sha256

    from tts_erp_v2.db.models.publishing_daily import DailyHold, DailyResourceLease

    resource = "device:TESTPHONE0"
    db.add(DailyResourceLease(resource_key=resource, state="leased"))
    db.flush()
    resource_params = {"resourceId": sha256(resource.encode()).hexdigest()[:24]}
    with pytest.raises(DailyError, match="DEVICE_BUSY"):
        issue_session(db, actor, resource_params)
    hold = DailyHold(
        kind="captcha",
        scope_type="device",
        scope_key="TESTPHONE0",
        status="awaiting_human",
        version=1,
        created_by="TEST",
        facts={},
    )
    db.add(hold)
    db.flush()
    for entry in (resource_params, {"incidentId": str(hold.id)}):
        current = issue_session(db, actor, entry)
        assert current["transport"] == "agent-stream-v1" and current["mode"] == "hold"
        db.flush()
        assert release(db, actor, current)["released"]
        db.flush()
    monkeypatch.setenv("TTS_ERP_DEVICE_BRIDGE_URL", "https://bridge.invalid")
    monkeypatch.setenv("TTS_ERP_DEVICE_BRIDGE_SECRET", "TEST_" + "x" * 32)
    with pytest.raises(DailyError, match="DEVICE_NOT_BOUND"):
        issue_session(db, actor, {"deviceSerial": "TESTNONE", "force": True})


def test_inventory_uses_registered_route_and_never_falls_back_to_legacy(
    db_session, monkeypatch
):
    from tts_erp_v2.db.models.publishing_daily import DailyDevicePresence
    from tts_erp_v2.publishing.daily.inventory_probes import inventory_presence

    db = db_session
    now, _, node, _ = seed_ready(db, monkeypatch)
    serial = "TESTPHONE0"
    binding = db.get(DailyDeviceBinding, serial)
    assert inventory_presence(db, [binding], now)[serial]
    db.add(
        DailyDevicePresence(device_serial=serial, adb_state="device", reported_at=now)
    )
    route = db.get(DeviceRoute, serial)
    for state in ("blocked", "conflict"):
        route.state = state
        db.flush()
        assert not inventory_presence(db, [binding], now)[serial]
    route.state = "active"
    node.last_heartbeat_at = now - timedelta(seconds=91)
    db.flush()
    assert not inventory_presence(db, [binding], now)[serial]


def test_control_without_shop_never_grants_inventory(db_session, monkeypatch):
    from tts_erp_v2.publishing.daily.inventory_probes import inventory_presence

    db = db_session
    now, shop, node, _ = seed_ready(db, monkeypatch)
    serial = "TESTPHONE0"
    binding = db.get(DailyDeviceBinding, serial)
    db.delete(db.get(DeviceAgentShop, (node.id, shop)))
    db.flush()
    assert control_status(db, [serial], now, True)[serial]["canControl"]
    assert not inventory_presence(db, [binding], now)[serial]


def test_auto_control_on_connect(db_session, monkeypatch):
    from fastapi import HTTPException

    from tts_erp_v2.device_agents.routes import _assign_route, auto_candidates

    db = db_session
    now, _, node, policy = seed_ready(db, monkeypatch)
    serial = "TESTPHONE100"
    node.last_seq = 1
    phone = DeviceAgentObservation(
        agent_id=node.id,
        device_serial=serial,
        epoch=node.epoch,
        seq=1,
        present=True,
        adb_state="device",
        remote_allowed=True,
        observed_at=now,
    )
    node.last_heartbeat_at = node.channel_seen_at = now
    db.add(phone)
    db.flush()
    assert db.get(DailyDeviceBinding, serial) is None
    pending = control_status(db, [serial], now, True)[serial]
    assert pending["transport"] == "agent-stream-v1"
    assert pending["controlReason"] == "ROUTE_PENDING" and not pending["canForce"]

    def connect():
        return _assign_route(db, "TEST_auto", node.id, serial, None)

    assert auto_candidates(db, node.id, [serial, "TESTPHONE1"]) == [serial]
    for obj, attr, value in (
        (phone, "remote_allowed", False),
        (node, "local_remote_allowed", False),
        (node, "channel_id", None),
        (policy, "applied_version", 0),
    ):
        old = getattr(obj, attr)
        setattr(obj, attr, value)
        db.flush()
        with pytest.raises(HTTPException):
            connect()
        assert db.get(DeviceRoute, serial) is None
        setattr(obj, attr, old)
        db.flush()
    from tts_erp_v2.db.models.publishing_daily import DailyDevicePresence

    legacy = DailyDevicePresence(
        device_serial=serial, adb_state="offline", reported_at=now
    )
    db.add(legacy)
    db.flush()
    with pytest.raises(HTTPException):
        connect()
    legacy.reported_at = now - timedelta(minutes=2)
    db.flush()
    assert connect()["routeGeneration"] == 1
    db.flush()
    assert not auto_candidates(db, node.id, [serial])
    route = db.get(DeviceRoute, serial)
    assert route.agent_id == node.id and route.state == "active"
    assert route.shop_pk is None and route.binding_version is None
    assert control_status(db, [serial], now, True)[serial]["canControl"]
    devices = list_device_bindings(db, "TEST_actor", {"mayControl": True})
    standalone = next(
        row for row in devices["unboundDevices"] if row["deviceSerial"] == serial
    )
    assert standalone["canControl"] and standalone["shopPk"] is None
    assert not standalone["publishAuthorized"] and not standalone["canPublish"]
    assert all(row["deviceSerial"] != serial for row in devices["items"])
    assert not list_device_bindings(db, "TEST_reader", {})["unboundDevices"]
    assert not list_device_bindings(
        db, "TEST_actor", {"mayControl": True, "shopPk": 1}
    )["unboundDevices"]
    node.last_seq += 1
    db.flush()
    assert not list_device_bindings(db, "TEST_actor", {"mayControl": True})[
        "unboundDevices"
    ]
    node.last_seq -= 1
    db.flush()
    assert (
        control_status(db, [serial], now, False)[serial]["controlReason"]
        == "NO_PERMISSION"
    )
    for state in ("blocked", "legacy"):
        route.state = state
        db.flush()
        assert not control_status(db, [serial], now, True)[serial]["canControl"]
        assert not auto_candidates(db, node.id, [serial])
        with pytest.raises(HTTPException):
            connect()
    route.state = "conflict"
    db.flush()
    assert connect()["routeGeneration"] == 2
    assert route.state == "active"
