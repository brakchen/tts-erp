"""Stable Windows channel. Only the offline signer can supply executable content."""

import base64
import hashlib
import json
import re
import time
from pathlib import Path
from typing import Literal

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.hashes import SHA256
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import Field
from sqlalchemy import select, text

from tts_erp_v2.api.deps import SessionDep
from tts_erp_v2.db.models.device_agents import DeviceAgentShop as Scope
from tts_erp_v2.db.models.device_routes import DeviceRoute
from tts_erp_v2.db.models.publishing_daily import DailyDeviceBinding as Binding
from tts_erp_v2.device_agents.boots import Command, Node
from tts_erp_v2.publishing.daily.repository import (
    manual_task_busy,
    try_lock_device_slot,
)
from tts_erp_v2.publishing.daily.resources import device_blocked

router = APIRouter(prefix="/me/updates")
STORE = Path("/srv/tts-device-releases")
PUBLISHER = "MIIEOjCCAqKgAwIBAgIQIvEF8us++JFH852Vry/X2DANBgkqhkiG9w0BAQsFADA1MTMwMQYDVQQDDCpUVFMgRVJQIERldmljZSBBZ2VudCBJbnRlcm5hbCBSZWxlYXNlIDIwMjYwHhcNMjYxMjE2MTQ0NDEyWhcNMzExMjE2MTQ1NDExWjA1MTMwMQYDVQQDDCpUVFMgRVJQIERldmljZSBBZ2VudCBJbnRlcm5hbCBSZWxlYXNlIDIwMjYwggGiMA0GCSqGSIb3DQEBAQUAA4IBjwAwggGKAoIBgQDXiwvQQO2biIGyM6cd4sjKcdnmwZ25S2ucUjP3Jhj5f3HU08YbIqA+V2pd1QxDM3KemNdYbVpEmLF7b6t19xVN9SJZkQ1J9/cY/FiyPuiUJE56j+L8cpPdWjehn2bXUa7hl4CtUanm3gsG9+bPsFDWNWinweBObtukzAs65DxvOquYkYUyNdzZBOdzOMgnH2yzLu6d+X2zk0RsZpyNPPfYEeLakuI7zbAkE25RVHcH1t43RitrXePct/RQ4CZy0fHYZHQ2ICbgrqtTNzzcWkUdO4jyw9PCH8DWe/bReM9Hr1P3G441f5NZ6ZtbSWSPmN/AQHTOTlO5BO+WFlKMyHC2qEbhzezFqSnIVWQYQCSvhRUCAk4rU9ZkNuZZI/b4pkEVnaFqSxmkeJAtc3qvWpdhgjhknBX9Wbj6joZaLP45UfaTMu0ZdHZWHEcf3kA3KgvLmBqgHYrtumuLwgkAukfmytnfHjzmvvp5Yu/JHIUjODpY14r2sHOOVP/8O253CsUCAwEAAaNGMEQwDgYDVR0PAQH/BAQDAgeAMBMGA1UdJQQMMAoGCCsGAQUFBwMDMB0GA1UdDgQWBBR2X5STA9T4g+tkIPEJAiXgiO3LMzANBgkqhkiG9w0BAQsFAAOCAYEAx62Km13RMOhgzyaJgrNeLs+6b+ec016Eie9uKjBFp4EEMWkMOI6yXR040cFUu5lS7YXW4zfOR/nbJsV5QhuDTgOsapzH6+jewmyKuHwcUibSWn4Mf9edFgiPsp3Db3fLmdhC/z2wKuaZZzvMIROrMTCOsq12jSzf6c/1qbAis7zv5rY5UETZUVKugbW4HRtuuQ6MCLOSQKdzzTmn/MepndcTkJHnsvyr+wVxIIViMtqVyg+yiSt/dQG9xNRpLis7mqG3olgsDbU3z0GI7YyqmpFhZriP/8GpsYRLDl22bTanLqV7AiSYQ633OoFPOm3kcNaF0niR+wuXPVFLoGxSjYVbzF8EGjEr+RJfzBnVUOKrEgwjWfaZAA/g0lPhNjW0YCZ3PALSR8LKy6YkNXxKPOvC1x1dc9LfQA+BTrlqSBSlI9jErWOYysHZ6wtFDLJZJ1EzPRqcUrCcLlA+ncQw42Ehh3XqZqkmK/jouu4ZQcHiXzBBOeh1W8RK/bKAj3jz"
VERSION = r"(?:0|[1-9][0-9]{0,3})(?:\.(?:0|[1-9][0-9]{0,3})){2}"


def sequence(version):
    if not re.fullmatch(VERSION, version):
        return 0
    a, b, c = map(int, version.split("."))
    return a * 100000000 + b * 10000 + c


def package(version):
    try:
        if not sequence(version):
            raise ValueError
        envelope = json.loads((STORE / f"{version}.json").read_bytes())
        raw = base64.b64decode(envelope["body"], validate=True)
        signature = base64.b64decode(envelope["signature"], validate=True)
        key = x509.load_der_x509_certificate(base64.b64decode(PUBLISHER)).public_key()
        key.verify(signature, raw, padding.PKCS1v15(), SHA256())
        meta = json.loads(raw)
        if (
            meta["product"] != "TtsDeviceAgent"
            or meta["platform"] != "windows-amd64"
            or meta["channel"] != "stable"
            or meta["protocol"] != 1
            or meta["version"] != version
            or meta["sequence"] != sequence(version)
            or not meta["issued"] <= time.time() < meta["expires"]
            or not re.fullmatch("[0-9a-f]{64}", meta["sha256"])
            or not 0 < meta["size"] <= 67108864
            or (STORE / (meta["sha256"] + ".zip")).stat().st_size != meta["size"]
        ):
            raise ValueError
        return meta, envelope
    except (OSError, ValueError, TypeError, KeyError, InvalidSignature):
        raise HTTPException(409, {"code": "RELEASE_INVALID"}) from None


def latest(db):
    return (
        db.execute(
            text(
                "SELECT * FROM publishing.agent_rollouts ORDER BY generation DESC LIMIT 1"
            )
        )
        .mappings()
        .first()
    )


class Rollout(Command):
    generation: int = Field(ge=0, lt=2**63)
    version: str = Field(pattern="^" + VERSION + "$")
    state: Literal["active", "withdrawn"]


def console(db):
    versions = []
    for file in STORE.glob("*.json"):
        try:
            package(file.stem)
            versions.append(file.stem)
        except HTTPException:
            continue
    hosts = (
        db.execute(
            text("""
        SELECT a.id,a.display_name,a.agent_version,e.stage,e.version,e.created_at,
          EXISTS(SELECT 1 FROM publishing.agent_maintenance m WHERE m.agent_id=a.id
                 AND m.expires_at>clock_timestamp()) AS maintenance
        FROM publishing.device_agents a LEFT JOIN LATERAL (
          SELECT * FROM publishing.agent_update_events WHERE agent_id=a.id ORDER BY id DESC LIMIT 1
        ) e ON true WHERE a.os='windows' AND a.status='active' ORDER BY a.display_name
    """)
        )
        .mappings()
        .all()
    )
    policy = latest(db)
    return {
        "versions": sorted(versions, key=sequence, reverse=True),
        "policy": dict(policy) if policy else None,
        "hosts": [dict(row) for row in hosts],
    }


def publish(db, body, actor):
    db.execute(text("SELECT pg_advisory_xact_lock(882017018)"))
    old = latest(db)
    if old and old.request_id == body.request_id:
        return console(db)
    if (old.generation if old else 0) != body.generation:
        raise HTTPException(409, {"code": "STALE_RELEASE"})
    if body.state == "active":
        meta, _ = package(body.version)
        digest = meta["sha256"]
        with (STORE / (digest + ".zip")).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise HTTPException(409, {"code": "RELEASE_INVALID"})
        if db.scalar(
            text("""SELECT EXISTS(SELECT 1 FROM publishing.agent_rollouts
            WHERE version=:version AND digest<>:digest)"""),
            {"version": body.version, "digest": digest},
        ):
            raise HTTPException(409, {"code": "RELEASE_IMMUTABLE"})
    else:
        if not old or old.version != body.version or old.state == "withdrawn":
            raise HTTPException(409, {"code": "STALE_RELEASE"})
        digest = old.digest

    db.execute(
        text("""INSERT INTO publishing.agent_rollouts
        (request_id,actor,version,digest,state)
        VALUES (:request_id,:actor,:version,:digest,:state)"""),
        {**body.model_dump(), "actor": actor, "digest": digest},
    )
    db.commit()
    return console(db)


def decision(db, node):
    row = latest(db)
    if (
        not row
        or row.state != "active"
        or node.os != "windows"
        or not sequence(node.agent_version)
        or sequence(node.agent_version) >= sequence(row.version)
    ):
        return None
    meta, envelope = package(row.version)
    if row.digest != meta["sha256"]:
        raise HTTPException(409, {"code": "RELEASE_CHANGED"})
    return row, envelope


@router.get("")
def check(node: Node, session: SessionDep):
    offer = decision(session, node)
    session.commit()
    return {"generation": offer[0].generation, "release": offer[1]} if offer else {}


@router.get("/package")
def download(node: Node, session: SessionDep):
    offer = decision(session, node)
    if not offer:
        raise HTTPException(404)
    digest = offer[0].digest
    session.commit()
    return FileResponse(STORE / (digest + ".zip"), headers={"ETag": f'"{digest}"'})


class Attempt(Command):
    generation: int = Field(ge=0, lt=2**63)
    version: str = Field(pattern="^" + VERSION + "$")


class Event(Attempt):
    stage: Literal[
        "最新",
        "下载中",
        "等待空闲",
        "维护中",
        "已更新",
        "已回退",
        "验签失败",
        "下载失败",
        "已延期",
        "恢复失败",
        "安装失败",
        "等待任务结束",
    ]


@router.post("/events")
def events(body: Event, node: Node, session: SessionDep):
    session.execute(
        text("""INSERT INTO publishing.agent_update_events
        (agent_id,request_id,generation,stage,version) VALUES (:agent,:request_id,:generation,:stage,:version)
        ON CONFLICT DO NOTHING"""),
        {**body.model_dump(), "agent": node.id},
    )
    if body.stage in ("已更新", "已回退", "安装失败"):
        session.execute(
            text("DELETE FROM publishing.agent_maintenance WHERE agent_id=:agent"),
            {"agent": node.id},
        )
    session.commit()
    return {"ok": True}


@router.post("/prepare")
def prepare(body: Attempt, node: Node, session: SessionDep):
    session.execute(text("SELECT pg_advisory_xact_lock_shared(882017018)"))
    offer = decision(session, node)
    if (
        not offer
        or offer[0].generation != body.generation
        or offer[0].version != body.version
    ):
        return {"allowed": False, "withdrawn": True}
    serials = session.scalars(
        select(DeviceRoute.device_serial)
        .join(Binding, Binding.device_serial == DeviceRoute.device_serial)
        .join(Scope, (Scope.shop_pk == Binding.shop_pk) & (Scope.agent_id == node.id))
        .where(
            DeviceRoute.agent_id == node.id,
            DeviceRoute.state == "active",
            DeviceRoute.shop_pk == Binding.shop_pk,
            DeviceRoute.binding_version == Binding.version,
            Binding.deleted_at.is_(None),
            Binding.enabled.is_(True),
        )
    )
    for serial in sorted(serials):
        if (
            not try_lock_device_slot(session, serial)
            or manual_task_busy(session, serial)
            or device_blocked(session, serial, owner=node.id)
        ):
            session.rollback()
            return {"allowed": False}
        session.execute(
            text("""INSERT INTO publishing.agent_maintenance VALUES
            (:serial,:agent,clock_timestamp()+interval '180 seconds')
            ON CONFLICT(serial) DO UPDATE SET agent_id=excluded.agent_id,expires_at=excluded.expires_at"""),
            {"serial": serial, "agent": node.id},
        )
    session.commit()
    return {"allowed": True}
