"""Drive two compiled Go workers against the isolated ASGI API and Postgres."""

import hashlib
import itertools
import json
import os
import secrets
import subprocess
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tts_erp_v2.api.deps import get_session
from tts_erp_v2.db.models.config import RuntimeConfigItem
from tts_erp_v2.db.models.device_agents import DeviceAgent
from tts_erp_v2.db.models.device_routes import DeviceAgentCredential, DeviceAgentPolicy
from tts_erp_v2.device_agents.app import create_app
from tts_erp_v2.runtime_config.repository import publish, save_draft
from tts_erp_v2.runtime_config.validation import DEVICE_SCHEMA


@pytest.mark.skipif(
    not os.getenv("ASTRA_LOOP_BIN"), reason="needs Linux go test -c ./internal/agent"
)
def test_policy_loop(db_session):
    db = db_session
    app = create_app(enabled=True)
    app.dependency_overrides[get_session] = lambda: db
    payload = {"presenceSeconds": 30, "pollSeconds": 60, "remoteAllowed": True}

    def release(item, seconds):
        publish(
            db,
            item=item,
            payload=payload | {"presenceSeconds": seconds},
            comment="TEST",
            actor="TEST",
        )
        db.commit()
        db.refresh(item)

    with ExitStack() as stack:

        def node(suffix, seconds):
            key = "device.agent.v1.test_loop_" + suffix
            item = RuntimeConfigItem(
                config_key=key, display_name="TEST_" + suffix, json_schema=DEVICE_SCHEMA
            )
            agent = DeviceAgent(
                installation_id=uuid4(),
                display_name="TEST_" + suffix,
                os="linux",
                agent_version="1",
            )
            db.add_all([item, agent])
            db.flush()
            release(item, seconds)
            token = secrets.token_urlsafe(32)
            policy = DeviceAgentPolicy(
                agent_id=agent.id, source_key=key, assignment_version=1
            )
            db.add_all(
                [
                    policy,
                    DeviceAgentCredential(
                        agent_id=agent.id,
                        token_hash=hashlib.sha256(
                            ("device-agent:v1:" + token).encode()
                        ).hexdigest(),
                        expires_at=datetime.now(UTC) + timedelta(days=1),
                    ),
                ]
            )
            db.commit()
            client = TestClient(app, headers={"Authorization": "Bearer " + token})
            proc = stack.enter_context(
                subprocess.Popen(
                    [
                        os.environ["ASTRA_LOOP_BIN"],
                        "-test.run=^TestPolicyLoop$",
                        "-test.timeout=60s",
                    ],
                    env={"ASTRA_POLICY_LOOP": "1"},
                    text=True,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                )
            )
            stack.callback(proc.kill)

            def send(data):
                proc.stdin.write(json.dumps(data) + "\n")
                proc.stdin.flush()

            def step(at, version, period, available=True, offline=False):
                send({"at": at, "offline": offline})
                while True:
                    event = json.loads(proc.stdout.readline())
                    if "path" not in event:
                        break
                    path = event["path"]
                    assert path in (
                        "/v2/device-agents/me/config",
                        "/v2/device-agents/me/config-acks",
                    )
                    if event["body"]:
                        response = client.post(path, json=json.loads(event["body"]))
                        assert response.status_code == 200
                    else:
                        response = client.get(
                            path, headers={"If-None-Match": event["etag"]}
                        )
                    send(
                        {
                            "status": response.status_code,
                            "body": response.text,
                            "etag": response.headers.get("etag", ""),
                        }
                    )
                db.refresh(policy)
                assert event["version"] == policy.applied_version == version
                assert (
                    policy.last_result == "applied"
                    and policy.last_ack_at
                    and not event["pending"]
                )
                assert event["remote"] is available
                times = event["sent"]
                assert len(times) >= 2 and all(
                    b - a == period for a, b in itertools.pairwise(times)
                )

            return item, step

        first, a = node("a", 30)
        _, b = node("b", 20)
        a(0, 1, 30)
        b(0, 1, 20)
        save_draft(db, item=first, payload=payload | {"presenceSeconds": 15})
        db.commit()
        a(120, 1, 30)
        release(first, 15)
        a(240, 2, 15)
        b(240, 1, 20)
        release(first, 30)
        a(360, 2, 15, False, True)
        a(480, 3, 30)
        first.retired_at = datetime.now(UTC)
        db.commit()
        a(600, 3, 30, False)
        b(600, 1, 20)
