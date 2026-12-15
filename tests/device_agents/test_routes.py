from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from tts_erp_v2.db.base import Base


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

