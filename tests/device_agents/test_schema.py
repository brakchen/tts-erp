from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import func, insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from tts_erp_v2.db.base import Base


def test_observation_isolation(db_session: Session) -> None:
    agents = Base.metadata.tables["publishing.device_agents"]
    observations = Base.metadata.tables["publishing.device_agent_observations"]
    ids = [uuid4(), uuid4()]
    for agent_id in ids:
        db_session.execute(
            insert(agents).values(
                id=agent_id,
                installation_id=uuid4(),
                display_name="TEST_agent",
                os="linux",
                agent_version="TEST_1",
            )
        )
        row = {
            "agent_id": agent_id,
            "device_serial": "TESTPHONE01",
            "adb_state": "device",
            "present": True,
            "remote_allowed": False,
            "observed_at": func.now(),
            "epoch": 1,
            "seq": 1,
        }
        db_session.execute(insert(observations).values(**row))
    assert (
        db_session.scalar(
            select(func.count())
            .select_from(observations)
            .where(observations.c.agent_id.in_(ids))
        )
        == 2
    )
    for change in (
        {},
        {"device_serial": "TESTPHONE02", "adb_state": "broken"},
        {"device_serial": "TESTPHONE02", "seq": -1},
    ):
        with pytest.raises(IntegrityError), db_session.begin_nested():
            db_session.execute(insert(observations).values(**(row | change)))
    with pytest.raises(IntegrityError), db_session.begin_nested():
        db_session.execute(
            agents.update().where(agents.c.id == ids[0]).values(status="bad")
        )


def test_upgrade_keeps_binding(db_session: Session) -> None:
    """Run frozen upgrade in an isolated namespace alongside an existing binding."""
    import runpy
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import text

    conn = db_session.connection()
    conn.execute(text("CREATE SCHEMA test_agent_upgrade"))
    conn.execute(
        text(
            "INSERT INTO commerce.shops (platform, shop_id) VALUES ('tiktok','TEST_agent_upgrade')"
        )
    )
    conn.execute(
        text("""
        INSERT INTO publishing.daily_device_bindings
        (device_serial,shop_pk,machine_label,machine_index,enabled,version,created_by,updated_by)
        SELECT 'TESTPHONE03',id,'TEST_old',1,true,1,'TEST','TEST'
        FROM commerce.shops WHERE shop_id='TEST_agent_upgrade'
    """)
    )
    path = (
        Path(__file__).resolve().parents[2] / "alembic/versions/0122_device_agents.py"
    )
    upgrade = runpy.run_path(str(path))["upgrade"]
    conn.execution_options(schema_translate_map={"publishing": "test_agent_upgrade"})
    try:
        with Operations.context(MigrationContext.configure(conn)):
            upgrade()
    finally:
        conn.execution_options(schema_translate_map=None)
    assert (
        conn.scalar(
            text(
                "SELECT machine_label FROM publishing.daily_device_bindings WHERE device_serial='TESTPHONE03'"
            )
        )
        == "TEST_old"
    )
