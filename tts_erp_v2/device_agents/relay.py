"""Viewer-to-node relay. One stream owns the single writer of each data socket."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import time
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import count
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import anyio
from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from tts_erp_v2.accounts.models import Role, RolePermission, User, UserRole
from tts_erp_v2.commerce.shop_access import authorized_shop_clause
from tts_erp_v2.db.models.commerce import ChannelAccount
from tts_erp_v2.db.models.device_agents import DeviceAgent
from tts_erp_v2.db.models.device_routes import (
    DeviceAgentCredential,
    DeviceAgentEvent,
    DeviceRoute,
)
from tts_erp_v2.db.models.publishing_daily import DailyDeviceBinding
from tts_erp_v2.db.models.publishing_daily import DailyDeviceControlLease as Lease
from tts_erp_v2.db.models.security import ApiKey
from tts_erp_v2.device_agents import tickets
from tts_erp_v2.device_agents.auth import current_agent
from tts_erp_v2.device_agents.gateway import node_headers, run_db, text_frame
from tts_erp_v2.device_agents.readiness import binding_status
from tts_erp_v2.middleware.rate_limit import SlidingWindow
from tts_erp_v2.publishing.daily.repository import database_now
from tts_erp_v2.publishing.device_lock import _lock_device_slot

router = APIRouter()
FAILURES = (
    ValueError,
    TypeError,
    KeyError,
    RecursionError,
    HTTPException,
    TimeoutError,
    RuntimeError,
    WebSocketDisconnect,
    OSError,
    SQLAlchemyError,
)


# The standalone service disables uvicorn.access. Use its configured stderr
# logger and a separate, process-local log budget, never the handshake quota.
_logger = logging.getLogger("uvicorn.error.device_relay")
_attempts = count(1)
_log_budget = SlidingWindow(60, 60)


def _failure(exc):
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, WebSocketDisconnect):
        return "disconnected"
    if isinstance(exc, SQLAlchemyError):
        return "database_error"
    if isinstance(exc, HTTPException) and exc.status_code == 429:
        return "rate_limited"
    if isinstance(exc, (RuntimeError, OSError)):
        return "transport_error"
    return "rejected"


class _Trace:
    def __init__(self):
        self.number = next(_attempts)
        self.start = time.monotonic()

    def log(self, event, stage, reason="ok"):
        # Only fixed event names and reasons, never peer data or exception text.
        if _log_budget.hit(event):
            return
        _logger.info(
            "device_relay attempt=%d event=%s stage=%s reason=%s elapsed_ms=%d",
            self.number,
            event,
            stage,
            reason,
            (time.monotonic() - self.start) * 1000,
        )


@dataclass
class Stream:
    sid: UUID
    generation: int
    serial: str
    agent: UUID
    epoch: int
    route: int
    channel: UUID
    actor: str
    until: datetime
    id: str = field(default_factory=lambda: str(uuid4()))
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    done: asyncio.Event = field(default_factory=asyncio.Event)
    node: WebSocket | None = None
    code: int = 4004
    outbound: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(64))
    trace: _Trace | None = field(default=None, repr=False, compare=False)

    def stop(self, code):
        if not self.done.is_set():
            self.code = code
            self.done.set()

    def bind(self):
        return {
            "type": "bind",
            "streamId": self.id,
            "channelId": str(self.channel),
            "sid": str(self.sid),
            "generation": self.generation,
            "epoch": self.epoch,
        }

    def opening(self):
        return self.bind() | {
            "type": "open",
            "routeGeneration": self.route,
            "serial": self.serial,
            "actorLabel": self.actor if self.actor.startswith("user:") else "ERP",
            "leaseUntil": self.until.isoformat(),
        }


def authorized(db, actors):
    """Recheck the effective page union and write tier without request caches."""
    users = [int(a[5:]) for a in actors if re.fullmatch("user:[0-9]{1,18}", a)]
    keys = [a[4:] for a in actors if a.startswith("key:")]
    allowed = set()
    if users:
        tiers = set()
        pages = set()
        for uid, tier, page in db.execute(
            select(User.id, Role.api_tier, RolePermission.permission_code)
            .join(UserRole, UserRole.user_id == User.id)
            .join(Role, Role.code == UserRole.role_code)
            .outerjoin(RolePermission, RolePermission.role_code == Role.code)
            .where(User.id.in_(users), User.status == "active")
        ):
            if tier in ("readwrite", "admin"):
                tiers.add(uid)
            if page in ("page:daily-video", "page:daily-video-devices"):
                pages.add(uid)
        allowed.update(f"user:{uid}" for uid in tiers & pages)
    if keys:
        allowed.update(
            "key:" + k
            for k in db.scalars(
                select(ApiKey.key_hash).where(
                    ApiKey.key_hash.in_(keys),
                    ApiKey.role.in_(("admin", "readwrite")),
                    ApiKey.status == "active",
                    (ApiKey.last_used_at.is_(None))
                    | (ApiKey.last_used_at >= datetime(1970, 1, 1, tzinfo=UTC)),
                )
            )
        )
    return allowed


def grant(db, token):
    lease = tickets.consume(db, token)
    if lease.holder_actor not in authorized(db, [lease.holder_actor]):
        raise ValueError
    stream = Stream(
        lease.session_id,
        lease.generation,
        lease.device_serial,
        lease.agent_id,
        lease.agent_epoch,
        lease.route_generation,
        lease.channel_id,
        lease.holder_actor,
        lease.expires_at,
    )
    db.add(
        DeviceAgentEvent(
            event_type="viewer_open",
            actor=stream.actor,
            target=stream.serial,
            sid=stream.sid,
        )
    )
    return stream


def finish(db, s, release):
    _lock_device_slot(db, s.serial)
    lease = db.get(Lease, s.serial)
    if (
        release
        and lease
        and lease.session_id == s.sid
        and lease.generation == s.generation
    ):
        db.delete(lease)
    db.add(
        DeviceAgentEvent(
            event_type="viewer_close",
            actor=s.actor,
            target=s.serial,
            sid=s.sid,
            reason_code=str(s.code),
        )
    )


def check_node(db, ws, s):
    n = current_agent(ws, db)
    if (n.id, n.channel_id, n.epoch) != (s.agent, s.channel, s.epoch):
        raise ValueError
    lease = db.get(Lease, s.serial)
    if not lease or lease.session_id != s.sid or lease.generation != s.generation:
        raise ValueError
    tickets.validate(db, lease, database_now(db))


def review(db, streams):
    now = database_now(db)
    serials = [s.serial for s in streams]
    rows = db.scalars(
        select(DailyDeviceBinding)
        .join(ChannelAccount, ChannelAccount.id == DailyDeviceBinding.shop_pk)
        .where(
            text(authorized_shop_clause()),
            DailyDeviceBinding.device_serial.in_(serials),
            DailyDeviceBinding.deleted_at.is_(None),
        )
    ).all()
    status = binding_status(db, rows, now, True, ongoing=True)
    current = {
        lease.device_serial: (lease, route, node)
        for lease, route, node in db.execute(
            select(Lease, DeviceRoute, DeviceAgent)
            .join(DeviceRoute, DeviceRoute.device_serial == Lease.device_serial)
            .join(DeviceAgent, DeviceAgent.id == DeviceRoute.agent_id)
            .join(
                DeviceAgentCredential, DeviceAgentCredential.agent_id == DeviceAgent.id
            )
            .where(
                Lease.device_serial.in_(serials),
                DeviceAgentCredential.revoked_at.is_(None),
                DeviceAgentCredential.expires_at > now,
            )
        )
    }
    allowed = authorized(db, {s.actor for s in streams})
    replies = {}
    for s in streams:
        item = current.get(s.serial)
        state = status.get(s.serial, {})
        if not item or s.actor not in allowed:
            replies[s.id] = 4003
            continue
        lease, route, node = item
        if (lease.session_id, lease.generation, lease.holder_actor) != (
            s.sid,
            s.generation,
            s.actor,
        ):
            replies[s.id] = 4001
        elif lease.expires_at <= now:
            replies[s.id] = 4008
        elif (node.id, node.epoch, node.channel_id, route.generation) != (
            s.agent,
            s.epoch,
            s.channel,
            s.route,
        ):
            replies[s.id] = 4003
        elif not (state.get("canControl") or state.get("canForce")):
            replies[s.id] = (
                4004
                if state.get("controlReason")
                in {"DEVICE_OFFLINE", "SCAN_FAILED", "DEVICE_UNAUTHORIZED"}
                else 4003
            )
        else:
            replies[s.id] = lease.expires_at
    return replies


def watermark(db):
    return db.scalar(select(func.max(DeviceAgentEvent.id))) or 0


async def monitor(ws, hub):
    previous = -1
    due = 0
    try:
        while hub.streams:
            mark = await asyncio.wait_for(run_db(ws, watermark), 2)
            if previous != mark or time.monotonic() >= due:
                previous = mark
                due = time.monotonic() + 2
                streams = list(hub.streams.values())
                answers = await asyncio.wait_for(run_db(ws, review, streams), 2)
                for s in streams:
                    result = answers[s.id]
                    if isinstance(result, int):
                        s.stop(result)
                    elif result > s.until:
                        s.until = result
                        if s.outbound.full():
                            s.stop(4004)
                        else:
                            s.outbound.put_nowait(
                                {"type": "lease", "leaseUntil": result.isoformat()}
                            )
            await asyncio.sleep(0.5)
    except FAILURES:
        for s in list(hub.streams.values()):
            s.stop(4003)
    finally:
        hub.watcher = None


KEYS = frozenset(
    {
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
    }
)


def allow_input(msg):
    seq = msg.get("seq")
    if type(seq) is not int or not 0 < seq <= 2**53 - 1:
        return False
    kind = msg.get("type")
    if kind == "key":
        return set(msg) == {"type", "seq", "key"} and msg["key"] in KEYS
    if kind == "text":
        value = msg.get("text")
        return (
            set(msg) == {"type", "seq", "text"}
            and type(value) is str
            and 1 <= len(value) <= 300
            and "\x00" not in value
            and not any(0xD800 <= ord(c) <= 0xDFFF for c in value)
        )
    return (
        set(msg) == {"type", "seq", "phase", "x", "y", "displayVersion"}
        and kind == "touch"
        and msg["phase"] in ("down", "move", "up", "cancel")
        and type(msg["displayVersion"]) is int
        and msg["displayVersion"] > 0
        and all(
            type(msg[k]) in (int, float) and 0 <= msg[k] <= 1 and math.isfinite(msg[k])
            for k in ("x", "y")
        )
    )


class Rate:
    def __init__(self, limit):
        self.limit = limit
        self.remaining = limit
        self.start = time.monotonic()

    def accept(self, size):
        now = time.monotonic()
        self.remaining = (
            min(self.limit, self.remaining + (now - self.start) * self.limit) - size
        )
        self.start = now
        return self.remaining >= 0


async def inputs(ws, s):
    rate = Rate(120)
    seq = 0
    while True:
        msg = await text_frame(ws, None)
        if (
            not s.ready.is_set()
            or not allow_input(msg)
            or msg["seq"] <= seq
            or not rate.accept(1)
            or s.outbound.full()
        ):
            raise ValueError
        seq = msg["seq"]
        s.outbound.put_nowait(msg)


async def write_node(s):
    while True:
        msg = await s.outbound.get()
        await asyncio.wait_for(s.node.send_json(msg), 1)


def valid_meta(m):
    return (
        isinstance(m, dict)
        and set(m) == {"type", "width", "height", "codec", "rotation", "displayVersion"}
        and m["type"] == "meta"
        and isinstance(m["codec"], str)
        and re.fullmatch("avc1[.][0-9a-fA-F]{6}", m["codec"])
        and all(type(m[k]) is int and 0 < m[k] <= 1024 for k in ("width", "height"))
        and type(m["rotation"]) is int
        and m["rotation"] in (0, 90, 180, 270)
        and type(m["displayVersion"]) is int
        and m["displayVersion"] > 0
    )


class Frames:
    def __init__(self):
        self.q = asyncio.Queue(128)
        self.size = 0
        self.config = None
        self.waiting = True
        self.drops = 0

    def push(self, data):
        if (
            len(data) < 13
            or len(data) > 4 << 20
            or data[0] not in (1, 2, 3)
            or data[1] >= 128
            or not data[9:].startswith((b"\x00\x00\x01", b"\x00\x00\x00\x01"))
        ):
            raise ValueError
        if data[0] == 1:
            self.config = data
            self.waiting = True
            return
        if (
            self.size
            + len(data)
            + (len(self.config) if self.waiting and self.config else 0)
            > 8 << 20
            or self.q.qsize() >= 126
        ):
            pending_meta = self.reset()
            if pending_meta:
                self.put(pending_meta)
            self.drops += 1
            if self.drops >= 3:
                raise ValueError
        if self.waiting:
            if data[0] != 2 or not self.config:
                return
            self.put(self.config)
            self.waiting = False
        self.put(data)

    def reset(self):
        meta = None
        while not self.q.empty():
            item = self.q.get_nowait()
            if isinstance(item, str):
                meta = item
        self.size = 0
        self.waiting = True
        return meta

    def put(self, b):
        if self.size + len(b) > 8 << 20:
            raise ValueError
        self.q.put_nowait(b)
        self.size += len(b)


async def video(s, frames):
    rate = Rate(8 << 20)
    version = 0
    while True:
        # A still screen has no new frames. After the initial keyframe,
        # disconnect, transport liveness and the lease monitor own teardown.
        packet = await asyncio.wait_for(
            s.node.receive(), 20 if frames.waiting else None
        )
        if packet["type"] == "websocket.disconnect":
            raise WebSocketDisconnect(packet["code"])
        text = packet.get("text")
        if text:
            if len(text.encode()) > 8192:
                raise ValueError
            meta = json.loads(text)
            if not valid_meta(meta) or meta["displayVersion"] <= version:
                raise ValueError
            version = meta["displayVersion"]
            frames.reset()
            frames.config = None
            frames.put(text)
        else:
            data = packet["bytes"]
            if not version or not rate.accept(len(data)):
                raise ValueError
            frames.push(data)


async def write_viewer(ws, frames):
    while True:
        data = await frames.q.get()
        frames.size -= len(data)
        send = ws.send_text if isinstance(data, str) else ws.send_bytes
        await asyncio.wait_for(send(data), 2)


def _relay_exit(s, tasks, done):
    if not done:
        return "node_bind_timeout"
    for task, source in zip(
        tasks[1:],
        ("viewer_input", "node_send", "node_video", "viewer_send"),
        strict=False,
    ):
        if task in done and not task.cancelled() and (exc := task.exception()):
            return f"{source}_{_failure(exc)}"
    return {
        4001: "replaced",
        4003: "access_lost",
        4004: "stream_stopped",
        4008: "lease_expired",
    }.get(s.code, "stopped")


async def relay(ws, s):
    frames = Frames()
    tasks = [
        asyncio.create_task(fn) for fn in (s.done.wait(), inputs(ws, s), s.ready.wait())
    ]
    try:
        done, _ = await asyncio.wait(
            tasks, timeout=15, return_when=asyncio.FIRST_COMPLETED
        )
        if tasks[1] in done and isinstance(tasks[1].exception(), WebSocketDisconnect):
            if getattr(tasks[1].exception(), "code", None) in (1001, 1006):
                s.stop(1001)
            return _relay_exit(s, tasks, done)
        if tasks[2] not in done or s.done.is_set():
            return _relay_exit(s, tasks, done)
        tasks.pop()
        if s.trace:
            s.trace.log("node_bound", "stream")
        tasks.extend(
            asyncio.create_task(fn)
            for fn in (write_node(s), video(s, frames), write_viewer(ws, frames))
        )
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if tasks[1] in done and isinstance(tasks[1].exception(), WebSocketDisconnect):
            s.stop(1001)
        return _relay_exit(s, tasks, done)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@router.websocket("/me/stream")
async def bind(ws: WebSocket):
    hub = ws.app.state.hub
    trace = _Trace()
    stage = "node_handshake"
    try:
        node_headers(ws)
        await ws.accept()
        stage = "node_bind"
        msg = await text_frame(ws, 5)
        s = hub.streams.get(msg.get("streamId"))
        if s and getattr(s, "trace", None):
            trace = s.trace
        if (
            not s
            or msg != s.bind()
            or type(msg["generation"]) is not int
            or type(msg["epoch"]) is not int
        ):
            raise ValueError
        stage = "node_check"
        await run_db(ws, check_node, ws, s)
        if s.node or s.done.is_set() or hub.streams.get(s.id) is not s:
            raise ValueError
        s.node = ws
        s.ready.set()
        await s.done.wait()
    except FAILURES as exc:
        trace.log("bind_failed", stage, _failure(exc))
        with suppress(RuntimeError, OSError, WebSocketDisconnect):
            await ws.close(4003)
        return
    with suppress(RuntimeError, OSError, WebSocketDisconnect):
        await ws.close(s.code)


def origin(ws):
    origins = os.getenv("TTS_ERP_DEVICE_AGENT_ORIGINS", "").split(",")
    values = ws.headers.getlist("origin")
    hosts = ws.headers.getlist("host")
    gateway = urlsplit(tickets.gateway_url())
    expected = gateway.netloc.lower().removesuffix(":443")
    valid_hosts = {expected}
    if gateway.port in (None, 443):
        valid_hosts.add(expected + ":443")
    if (
        ws.scope["query_string"]
        or len(values) != 1
        or values[0] not in origins
        or not values[0].startswith("https://")
        or len(hosts) != 1
        or hosts[0].lower() not in valid_hosts
    ):
        raise ValueError
    ws.app.state.hub.handshakes.check(ws.client.host if ws.client else "unknown")


async def expire_gap(ws, hub, s):
    try:
        await asyncio.sleep(15)
        async with hub.attach_lock:
            if hub.gaps.get(s.sid) is s:
                hub.gaps.pop(s.sid, None)
                with suppress(*FAILURES):
                    await run_db(ws, finish, s, True)
    finally:
        hub.timers.discard(asyncio.current_task())


@router.websocket("/viewer")
async def viewer(ws: WebSocket):
    hub = ws.app.state.hub
    s = None
    trace = _Trace()
    stage = "handshake"
    reason = "interrupted"
    trace.log("start", stage)
    try:
        origin(ws)
        await ws.accept()
        stage = "ticket_read"
        trace.log("accepted", stage)
        msg = await text_frame(ws, 5)
        if set(msg) != {"type", "ticket"} or msg["type"] != "attach":
            raise ValueError
        stage = "ticket_check"
        async with hub.attach_lock:
            s = await run_db(ws, grant, msg["ticket"])
            s.trace = trace
            hub.gaps.pop(s.sid, None)
        stage = "node_lookup"
        trace.log("ticket_ok", stage)
        ch = hub.nodes.get(s.agent)
        if not ch or ch.id != s.channel or ch.epoch != s.epoch:
            reason = "channel_missing" if not ch else "channel_changed"
            return
        stage = "node_open"
        for previous in list(hub.streams.values()):
            if previous.serial == s.serial:
                previous.stop(4001)
                if previous.channel == s.channel:
                    await ch.send(
                        {
                            "type": "close",
                            "streamId": previous.id,
                            "sid": str(previous.sid),
                        }
                    )
        hub.streams[s.id] = s
        if not hub.watcher:
            hub.watcher = asyncio.create_task(monitor(ws, hub))
        await ch.send(s.opening())
        stage = "node_wait"
        trace.log("open_sent", stage)
        reason = await relay(ws, s)
    except FAILURES as exc:
        reason = _failure(exc)
    finally:
        with anyio.CancelScope(shield=True):
            if s:
                s.stop(4004)
                hub.streams.pop(s.id, None)
                ch = hub.nodes.get(s.agent)
                if ch and ch.id == s.channel:
                    with suppress(*FAILURES):
                        await ch.send(
                            {"type": "close", "streamId": s.id, "sid": str(s.sid)}
                        )
                if s.code == 1001 and not any(
                    x.sid == s.sid for x in hub.streams.values()
                ):
                    hub.gaps[s.sid] = s
                    hub.timers.add(asyncio.create_task(expire_gap(ws, hub, s)))
                with suppress(*FAILURES):
                    await run_db(ws, finish, s, s.code not in (1001, 4001))
            with suppress(*FAILURES):
                await ws.close(s.code if s else 4003)
            if s and s.ready.is_set():
                stage = "stream"
            trace.log("end", stage, reason)
