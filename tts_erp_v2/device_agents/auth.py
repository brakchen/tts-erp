from __future__ import annotations

import base64
import hashlib
import re
import secrets
from threading import Lock

from fastapi import HTTPException, Request
from sqlalchemy import select

from tts_erp_v2.api.deps import SessionDep
from tts_erp_v2.db.models.device_agents import DeviceAgent
from tts_erp_v2.db.models.device_routes import DeviceAgentCredential
from tts_erp_v2.middleware.rate_limit import SlidingWindow
from tts_erp_v2.publishing.daily.repository import database_now


class Budget:
    def __init__(self, limit: int):
        self.counter = SlidingWindow(limit, 60)
        self.lock = Lock()

    def check(self, key: str) -> None:
        with self.lock:
            retry = self.counter.hit(key)
        if retry:
            raise HTTPException(
                429, {"code": "RATE_LIMITED"}, headers={"Retry-After": str(retry)}
            )


def invalid() -> HTTPException:
    return HTTPException(401, {"code": "INVALID_CREDENTIAL"})


def current_agent(request: Request, session: SessionDep) -> DeviceAgent:
    headers = request.headers.getlist("authorization")
    if not headers:
        raise HTTPException(401, {"code": "AUTH_REQUIRED"})
    if len(headers) != 1 or not re.fullmatch(r"Bearer [A-Za-z0-9_-]{43}", headers[0]):
        raise invalid()
    token = headers[0][7:]
    if (
        base64.urlsafe_b64encode(base64.urlsafe_b64decode(token + "="))
        .decode()
        .rstrip("=")
        != token
    ):
        raise invalid()
    digest = hashlib.sha256(("device-agent:v1:" + token).encode()).hexdigest()
    credential = session.scalar(
        select(DeviceAgentCredential).where(DeviceAgentCredential.token_hash == digest)
    )
    if not credential or not secrets.compare_digest(credential.token_hash, digest):
        raise invalid()
    agent = session.get(DeviceAgent, credential.agent_id, with_for_update=True)
    session.refresh(credential)
    if not agent or agent.status != "active":
        raise HTTPException(403, {"code": "AGENT_REVOKED"})
    if credential.revoked_at or credential.expires_at <= database_now(session):
        raise invalid()
    request.app.state.nodes.check(str(agent.id))
    return agent
