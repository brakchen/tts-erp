from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from tts_erp_v2.db.base import Base


def test_auto_route_without_platform_credentials_or_host_shop_scope(
    db_session: Session, monkeypatch
) -> None:
    from tests.device_agents.test_readiness import seed_ready
    from tts_erp_v2.db.models.device_agents import (
        DeviceAgentObservation,
        DeviceAgentShop,
    )
    from tts_erp_v2.db.models.device_routes import DeviceRoute
    from tts_erp_v2.db.models.publishing_daily import DailyDeviceBinding
    from tts_erp_v2.device_agents.routes import (
        _assign_route,
        auto_candidates,
        read_hosts,
    )

    db = db_session
    now, _, node, _ = seed_ready(db, monkeypatch)
    node.last_heartbeat_at = node.channel_seen_at = now
    serial = "TESTUSBREMOTE"
    shop = db.scalar(
        text(
            "INSERT INTO commerce.shops (platform,shop_id) VALUES ('tiktok','TEST_no_app') RETURNING id"
        )
    )
    binding = DailyDeviceBinding(
        device_serial=serial,
        shop_pk=shop,
        machine_label="TEST_slot",
        machine_index=1,
        version=1,
        enabled=True,
        created_by="TEST",
        updated_by="TEST",
    )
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
    db.add_all([binding, phone])
    db.flush()
    assert auto_candidates(db, node.id, [serial]) == [serial]
    assert _assign_route(db, "TEST_auto", node.id, serial, None)["routeGeneration"] == 1
    db.flush()
    assert db.get(DeviceAgentShop, (node.id, shop)) is None
    assert binding.version == 1 and binding.enabled
    route = db.get(DeviceRoute, serial)
    assert route.shop_pk is None and route.binding_version is None
    for disabled in (False, True):
        if disabled:
            binding.enabled = False
            binding.version += 1
            db.flush()
        assert not auto_candidates(db, node.id, [serial])
        host = read_hosts(db, 1, 0, node.id)
        device = next(d for d in host["devices"] if d["deviceSerial"] == serial)
        assert device["routeState"] == "active" and device["routeGeneration"] == 1
        assert device["shopPk"] is None and device["bindingVersion"] == 0


def test_route_history_and_legacy(db_session: Session) -> None:
    tables = Base.metadata.tables
    leases = tables["publishing.daily_device_control_leases"]
    assert (
        db_session.execute(
            leases.insert()
            .values(
                device_serial="TESTPHONE04",
                session_id=uuid4(),
                holder_actor="TEST_actor",
                generation=1,
                expires_at=func.now(),
            )
            .returning(
                leases.c.agent_id,
                leases.c.agent_epoch,
                leases.c.route_generation,
                leases.c.channel_id,
            )
        ).one()
        == (None,) * 4
    )
    agent = uuid4()
    db_session.execute(
        tables["publishing.device_agents"]
        .insert()
        .values(
            id=agent,
            installation_id=uuid4(),
            display_name="TEST_host",
            os="linux",
            agent_version="TEST_1",
        )
    )
    shop = db_session.scalar(
        text(
            "INSERT INTO commerce.shops (platform,shop_id) VALUES ('tiktok','TEST_route') RETURNING id"
        )
    )
    route = (
        tables["publishing.device_routes"]
        .insert()
        .values(
            device_serial="TESTPHONE04",
            agent_id=agent,
            shop_pk=shop,
            binding_version=1,
            generation=1,
            state="active",
            changed_by="TEST_admin",
        )
    )
    db_session.execute(route)
    # A competing transaction must wait for the unique key, even before commit.
    with db_session.connection().engine.connect() as contender:
        contender.execute(text("SET LOCAL lock_timeout = '250ms'"))
        with pytest.raises(OperationalError) as error:
            contender.execute(route.values(generation=2))
        assert error.value.orig.sqlstate == "55P03"
    with pytest.raises(IntegrityError), db_session.begin_nested():
        db_session.execute(route.values(generation=2))
    credential = (
        tables["publishing.device_agent_credentials"]
        .insert()
        .values(agent_id=agent, expires_at=func.now(), token_hash="TEST_old")
    )
    db_session.execute(credential)
    with pytest.raises(IntegrityError), db_session.begin_nested():
        db_session.execute(credential.values(token_hash="TEST_new"))
    revisions = tables["publishing.device_agent_revisions"]
    for version in (1, 2):
        db_session.execute(
            revisions.insert().values(
                agent_id=agent,
                version=version,
                source_key="TEST_policy",
                source_version=version,
                assignment_version=1,
                payload={"version": version},
            )
        )
    assert db_session.scalars(
        select(revisions.c.payload)
        .where(revisions.c.agent_id == agent)
        .order_by(revisions.c.version)
    ).all() == [{"version": 1}, {"version": 2}]
