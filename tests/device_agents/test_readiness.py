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
from tts_erp_v2.publishing.daily.device_control import issue_session
from tts_erp_v2.publishing.daily.domain import DailyError
from tts_erp_v2.publishing.daily.service import list_device_bindings
from tts_erp_v2.runtime_config.validation import DEVICE_SCHEMA


def test_readiness(db_session: Session, monkeypatch):
    db = db_session
    now = datetime.now(UTC)
    monkeypatch.setattr(
        "tts_erp_v2.publishing.daily.service.database_now", lambda _: now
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
    assert "agentId" not in items(False)[0]
    phone = db.get(DeviceAgentObservation, (node.id, "TESTPHONE0"))
    route = db.get(DeviceRoute, "TESTPHONE0")
    binding = db.get(DailyDeviceBinding, "TESTPHONE0")
    for row, key, value, reason in (
        (node, "last_heartbeat_at", now - timedelta(seconds=90), "HOST_OFFLINE"),
        (node, "channel_seen_at", now - timedelta(seconds=30), "CHANNEL_OFFLINE"),
        (node, "scan_state", "error", "SCAN_FAILED"),
        (binding, "enabled", False, "BINDING_DISABLED"),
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

    node.last_heartbeat_at = now - timedelta(seconds=90)
    monkeypatch.setenv("TTS_ERP_DEVICE_BRIDGE_URL", "https://bridge.invalid")
    monkeypatch.setenv("TTS_ERP_DEVICE_BRIDGE_SECRET", "TEST_" + "x" * 32)
    with pytest.raises(DailyError, match="ROUTE_PENDING"):
        issue_session(db, "TEST_actor", {"deviceSerial": "TESTPHONE0", "force": True})
