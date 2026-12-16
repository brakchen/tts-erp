"""Map an immutable runtime publication to a per-installation delivery version."""

from __future__ import annotations

import re
from uuid import UUID

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from tts_erp_v2.db.models.config import RuntimeConfigItem
from tts_erp_v2.db.models.device_agents import DeviceAgent
from tts_erp_v2.db.models.device_routes import (
    DeviceAdminRequest,
    DeviceAgentEvent,
)
from tts_erp_v2.db.models.device_routes import DeviceAgentPolicy as Policy
from tts_erp_v2.db.models.device_routes import DeviceAgentRevision as Revision
from tts_erp_v2.device_agents.boots import Command
from tts_erp_v2.publishing.daily.repository import advisory_lock
from tts_erp_v2.runtime_config.repository import get_item, published_revision
from tts_erp_v2.runtime_config.validation import (
    DEVICE_PATTERN,
    ConfigValidationError,
    validate_runtime_mutation,
)

DEFAULT_SOURCE = "device.agent.v1.auto_default"


class Assignment(Command):
    source_key: str = Field(alias="sourceKey", pattern=DEVICE_PATTERN)
    expected: int = Field(alias="expectedAssignmentVersion", strict=True, ge=0)


def invalidate(session: Session, key: str) -> None:
    """Called inside the source transaction. Never take a host lock here."""
    if re.fullmatch(DEVICE_PATTERN, key):
        session.execute(
            update(Policy).where(Policy.source_key == key).values(is_available=False)
        )
        session.add(
            DeviceAgentEvent(
                event_type="config_changed", target=key, actor="system:runtime-config"
            )
        )


def interval_only(session, policy, published):
    """Only for an existing lease. New grants still require the exact ACK."""
    if (
        not policy
        or not policy.applied_version
        or not published
        or policy.last_result == "rejected"
    ):
        return False
    old = session.get(Revision, (policy.agent_id, policy.applied_version))
    if (
        not old
        or old.assignment_version != policy.assignment_version
        or old.source_key != policy.source_key
    ):
        return False
    item = get_item(session, policy.source_key)
    source = published_revision(session, item) if item and not item.retired_at else None
    if not source or source.version != published:
        return False
    try:
        validate_runtime_mutation(
            policy.source_key,
            json_schema=item.json_schema,
            payload=source.payload,
            rollout=source.rollout,
        )
    except ConfigValidationError:
        return False
    keys = {"remoteAllowed", "presenceSeconds", "pollSeconds"}
    return all(
        set(p) == keys and p.get("remoteAllowed") is True
        for p in (old.payload, source.payload)
    )


def materialize(
    session: Session, node: DeviceAgent, assignment: Assignment | None = None
) -> Policy | None:
    """Caller holds the agent row lock, followed here by the policy lock."""
    if assignment:
        # Serialize the first assignment with concurrent source retirement/publication.
        session.scalar(
            select(RuntimeConfigItem.config_key)
            .where(RuntimeConfigItem.config_key == assignment.source_key)
            .with_for_update(read=True)
        )
    policy = session.scalar(
        select(Policy)
        .where(Policy.agent_id == node.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if assignment and assignment.expected != (
        policy.assignment_version if policy else 0
    ):
        raise HTTPException(409, {"code": "VERSION_CONFLICT"})
    # Covers older installations and registrations during rolling deployment.
    # An explicitly selected but retired template must never silently fall back.
    automatic = not assignment and (
        not policy or (policy.source_key is None and policy.target_version == 0)
    )
    if automatic:
        if node.status != "active":
            return None
        key = DEFAULT_SOURCE
        session.scalar(
            select(RuntimeConfigItem.config_key)
            .where(RuntimeConfigItem.config_key == key)
            .with_for_update(read=True)
        )
    else:
        key = assignment.source_key if assignment else policy.source_key
    item = get_item(session, key) if key and re.fullmatch(DEVICE_PATTERN, key) else None
    source = published_revision(session, item) if item and not item.retired_at else None
    if source:
        try:
            validate_runtime_mutation(
                key,
                json_schema=item.json_schema,
                payload=source.payload,
                rollout=source.rollout,
            )
        except ConfigValidationError:
            source = None
    if not source:
        if assignment:
            raise HTTPException(409, {"code": "POLICY_UNAVAILABLE"})
        if not policy:
            return None
        policy.is_available = False
        return policy
    if not policy:
        policy = Policy(
            agent_id=node.id, target_version=0, applied_version=0, assignment_version=0
        )
        session.add(policy)
    if (assignment or automatic) and key != policy.source_key:
        policy.source_key = key
        policy.assignment_version += 1
    previous = (
        session.get(Revision, (node.id, policy.target_version))
        if policy.target_version
        else None
    )
    if (
        policy.is_available
        and previous
        and previous.source_key == key
        and previous.source_version == source.version
        and previous.assignment_version == policy.assignment_version
    ):
        return policy
    policy.target_version += 1
    policy.is_available = True
    policy.reason_code = None
    policy.last_result = None
    session.add(
        Revision(
            agent_id=node.id,
            version=policy.target_version,
            source_key=key,
            source_version=source.version,
            assignment_version=policy.assignment_version,
            payload=source.payload,
        )
    )
    session.add(
        DeviceAgentEvent(
            event_type="config_target",
            target=str(node.id),
            actor="system:runtime-config",
        )
    )
    session.flush()
    return policy


def assign(session: Session, actor: str, agent_id: UUID, body: Assignment) -> dict:
    operation = f"policy:{agent_id}"
    advisory_lock(session, f"agent:policy:{actor}:{body.request_id}")
    prior = session.get(DeviceAdminRequest, (actor, operation, body.request_id))
    if prior:
        if prior.body_hash != body.digest():
            raise HTTPException(409, {"code": "IDEMPOTENCY_CONFLICT"})
        return prior.reply_json
    node = session.get(DeviceAgent, agent_id, with_for_update=True)
    if not node or node.status != "active":
        raise HTTPException(404, {"code": "NOT_FOUND"})
    policy = materialize(session, node, body)
    assert policy is not None
    result = {
        "assignmentVersion": policy.assignment_version,
        "targetVersion": policy.target_version,
    }
    session.add(
        DeviceAdminRequest(
            actor=actor,
            operation=operation,
            request_id=body.request_id,
            body_hash=body.digest(),
            reply_json=result,
        )
    )
    session.commit()
    return result
