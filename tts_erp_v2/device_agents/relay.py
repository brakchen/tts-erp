"""Viewer-to-node relay. One stream owns the single writer of each data socket."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import time
from collections import deque
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from ipaddress import IPv4Address, IPv4Network
from itertools import count
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import anyio
from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from tts_erp_v2.accounts.models import Role, RolePermission, User, UserRole
from tts_erp_v2.db.models.device_agents import DeviceAgent
from tts_erp_v2.db.models.device_routes import (
    DeviceAgentCredential,
    DeviceAgentEvent,
    DeviceRoute,
)
from tts_erp_v2.db.models.publishing_daily import DailyDeviceControlLease as Lease
from tts_erp_v2.db.models.security import ApiKey
from tts_erp_v2.device_agents import tickets
from tts_erp_v2.device_agents.auth import current_agent
from tts_erp_v2.device_agents.gateway import node_headers, run_db, text_frame
from tts_erp_v2.device_agents.readiness import control_status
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
_flow_logger = logging.getLogger("uvicorn.error.device_flow")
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
    upload_failed: asyncio.Event = field(default_factory=asyncio.Event)
    upload_failed_at: float = 0

    def report_upload_failure(self):
        self.upload_failed_at = time.monotonic()
        self.upload_failed.set()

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
    status = control_status(db, serials, now, True, ongoing=True)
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
                DeviceRoute.state == "active",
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


def allow_input(msg, *, tap_version=None):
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
        and type(msg["displayVersion"]) is int
        and msg["displayVersion"] > 0
        and (
            msg["phase"] in ("down", "move", "up", "cancel")
            or (msg["phase"] == "tap" and msg["displayVersion"] == tap_version)
        )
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


_LAN = tuple(
    IPv4Network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
_DATA = "m=application 9 UDP/DTLS/SCTP webrtc-datachannel"


def _private_host(line, answer):
    # No related address, relay, mDNS, server-reflexive, loopback or
    # link-local candidates. The agent checks its network prefix as well.
    pattern = (
        r"a=candidate:[0-9]{1,10} [12] [uU][dD][pP] [0-9]{1,10} ([0-9.]+) ([1-9][0-9]{0,4}) typ host"
        r"(?: (?:ufrag|generation) [a-zA-Z0-9+/_-]+)*"
        if answer
        else r"a=candidate:1 1 UDP 2130706431 ([0-9.]+) ([0-9]{5}) typ host"
    )
    match = re.fullmatch(pattern, line)
    if not match or not (1 if answer else 32768) <= int(match[2]) <= 65535:
        return False
    try:
        address = IPv4Address(match[1])
    except ValueError:
        return False
    return (answer or address.packed[-1] not in (0, 255)) and any(
        address in network for network in _LAN
    )


def _valid_signal(msg, *, answer=False):
    sdp = msg.get("sdp")
    if (
        set(msg) != {"type", "sdp"}
        or msg["type"] != ("rtcAnswer" if answer else "rtcOffer")
        or not isinstance(sdp, str)
        or not 0 < len(sdp) <= 4096
        or not sdp.isascii()
    ):
        return False
    lines = sdp.replace("\r\n", "\n").rstrip("\n").split("\n")
    if (
        lines[0] != "v=0"
        or [line for line in lines if line.startswith("m=")] != [_DATA]
        or "a=sctp-port:5000" not in lines
    ):
        return False
    candidates = 0
    for index, line in enumerate(lines):
        if not re.fullmatch(r"[a-z]=[ -~]+", line):
            return False
        if line.startswith(("c=", "o=")) and not line.endswith(
            ("IP4 0.0.0.0", "IP4 127.0.0.1")
        ):
            return False
        if not line.startswith("a="):
            continue
        key = line[2:].partition(":")[0].strip().lower()
        if key.startswith("remote-candidates") or (key == "ice-lite" and not answer):
            return False
        if key.startswith("candidate"):
            if not _private_host(line, answer):
                return False
            if not answer and (
                index != len(lines) - 1 or not sdp.endswith(line + "\r\n")
            ):
                return False
            candidates += 1
    return not answer or candidates > 0


async def inputs(ws, s, frames):
    rate = Rate(120)
    ack_rate = Rate(240)
    probe_rate = Rate(8)
    seq = 0
    offers = 0
    while True:
        msg = await text_frame(ws, None)
        if msg.get("type") == "rtcOffer":
            offers += 1
            if offers > 4:
                raise ValueError
            if (
                s.ready.is_set()
                and frames.direct == "available"
                and not s.outbound.full()
                and _valid_signal(msg)
            ):
                frames.direct = "offered"
                s.outbound.put_nowait(msg)
            continue
        if msg.get("type") == "videoAck":
            if not s.ready.is_set() or not ack_rate.accept(1):
                raise ValueError
            frames.window.ack(msg)
            continue
        if msg.get("type") == "videoProbe":
            if not s.ready.is_set() or not probe_rate.accept(1):
                raise ValueError
            frames.probe(msg)
            continue
        if (
            not s.ready.is_set()
            or not allow_input(msg, tap_version=frames.tap_version)
            or msg["seq"] <= seq
            or not rate.accept(2 if msg.get("phase") == "tap" else 1)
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
        and set(m) - {"directVideo", "atomicTap"}
        == {"type", "width", "height", "codec", "rotation", "displayVersion"}
        and ("directVideo" not in m or m["directVideo"] == "rtc-v1")
        and ("atomicTap" not in m or m["atomicTap"] == "tap-v1")
        and m["type"] == "meta"
        and isinstance(m["codec"], str)
        and re.fullmatch("avc1[.][0-9a-fA-F]{6}", m["codec"])
        and all(type(m[k]) is int and 0 < m[k] <= 1024 for k in ("width", "height"))
        and type(m["rotation"]) is int
        and m["rotation"] in (0, 90, 180, 270)
        and type(m["displayVersion"]) is int
        and m["displayVersion"] > 0
    )


class ViewerWindow:
    """Per viewer socket, across display changes. Legacy viewers never ACK."""

    _SLOW = 0.200

    def __init__(self):
        self.sent = self.acked = self.bytes = 0
        self.peak_frames = self.peak_bytes = 0
        self.ack_ms = self.peak_ack_ms = 0
        self.slow_acks = 0
        self._limit = 3
        self._fast = self._fast_after = 0
        self.updated = asyncio.Event()
        self.flight = deque()

    def _backoff(self):
        self._limit = 1
        self._fast = 0
        self._fast_after = self.sent

    def full(self, size):
        # Even a large IDR must be able to go through on its own.
        if not self.acked or self.acked == self.sent:
            return False
        # Stop adding to a stalled socket before its delayed ACK arrives.
        if time.monotonic() - self.flight[0][2] > self._SLOW:
            self._backoff()
        return (
            self.sent - self.acked >= self._limit
            or self.bytes + size > self._limit * 8192
        )

    def sending(self, size):
        self.sent += 1
        # Keep bounded accounting even when an old client streams for hours.
        if len(self.flight) >= 128:
            self.bytes -= self.flight.popleft()[1]
        self.flight.append((self.sent, size, time.monotonic()))
        self.bytes += size
        if self.acked:
            self.peak_frames = max(self.peak_frames, self.sent - self.acked)
            self.peak_bytes = max(self.peak_bytes, self.bytes)

    def _sample(self, elapsed):
        self.ack_ms = int(elapsed * 1000)
        self.peak_ack_ms = max(self.peak_ack_ms, self.ack_ms)
        if elapsed > self._SLOW:
            self.slow_acks += 1
            self._backoff()
        elif elapsed > 0.120 or self.acked <= self._fast_after:
            self._fast = 0
        else:
            self._fast += 1
            if self._fast == 12:
                self._limit = min(self._limit + 1, 4)
                self._fast = 0

    def ack(self, msg):
        number = msg.get("count")
        if (
            set(msg) != {"type", "count"}
            or msg["type"] != "videoAck"
            or type(number) is not int
            or not self.acked < number <= self.sent
        ):
            raise ValueError
        if not self.acked:
            # A burst draining the unregulated startup is not spare capacity.
            self._fast_after = self.sent
        self.acked = number
        while self.flight and self.flight[0][0] <= number:
            index, size, sent = self.flight.popleft()
            self.bytes -= size
            if index == number:
                self._sample(time.monotonic() - sent)
        self.updated.set()


class Frames:
    def __init__(self):
        self.q = asyncio.Queue(128)
        self.size = 0
        self.config = None
        self.waiting = True
        self.drops = 0
        self.window = ViewerWindow()
        self.revision = self.queued = self.discarded = self.received = 0
        self.last_pts = self.baseline = None
        self.upload_ms = self.upload_peak_ms = 0
        self.display_version = self.confirmed = 0
        self.tap_version = None
        self.writing_config = False
        self.direct = self.answer = None

    def current(self, msg):
        # Silence alone cannot establish that the picture is up to date.
        # Include the frame already dequeued while its config is being sent.
        return (
            self.display_version == msg["displayVersion"]
            and self.window.sent == self.window.acked == msg["count"]
            and not self.waiting
            and not self.writing_config
            and not self.queued
            and self.q.empty()
            and self.last_pts is not None
            and self.upload_ms < 500
        )

    def probe(self, msg):
        fields = ("id", "count", "displayVersion")
        if set(msg) != {"type", *fields} or not all(
            type(msg[k]) is int and 0 < msg[k] < 2**53 for k in fields
        ):
            raise ValueError
        if self.current(msg):
            # Use the sole viewer writer. Recheck at send time in case video
            # resumed or rotated between the request and the response.
            self.q.put_nowait(msg | {"type": "videoCurrent"})

    def observe(self, data):
        # Relative extra time from the capture clock to gateway ingress.
        # Never compare wall clocks or log source timestamps.
        self.received += 1
        pts = int.from_bytes(data[1:9], "big")
        if pts == self.last_pts:
            return
        offset = time.monotonic() - pts / 1_000_000
        if self.last_pts is None or pts < self.last_pts:
            self.baseline = offset
        self.last_pts = pts
        self.baseline = min(self.baseline, offset)
        self.upload_ms = int((offset - self.baseline) * 1000)
        self.upload_peak_ms = max(self.upload_peak_ms, self.upload_ms)

    def log(self, trace):
        if not trace or not self.received or _log_budget.hit("flow"):
            return
        w = self.window
        _flow_logger.info(
            "device_flow attempt=%d rx=%d sent=%d acked=%d dropped=%d queued=%d "
            "inflight_peak=%d bytes_peak=%d upload_peak_ms=%d ack_ms=%d ack_peak_ms=%d "
            "slow_acks=%d confirmed=%d",
            trace.number,
            self.received,
            w.sent,
            w.acked,
            self.discarded,
            self.queued,
            w.peak_frames,
            w.peak_bytes,
            self.upload_peak_ms,
            w.ack_ms,
            w.peak_ack_ms,
            w.slow_acks,
            self.confirmed,
        )

    async def reserve(self, size):
        revision = self.revision
        w = self.window
        while w.full(size):
            # Waiting on a browser must never stall lease renewals, inputs or
            # the node reader. A fresh IDR may replace this entire queued GOP.
            w.updated.clear()
            timeout = w.flight[0][2] + 8 - time.monotonic()
            await asyncio.wait_for(w.updated.wait(), timeout)
            if self.revision != revision:
                return False
        self.queued -= 1
        return True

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
            self.last_pts = None
            return
        self.observe(data)
        if self.window.acked and self.queued and data[0] == 2:
            pending_meta = self.reset()
            if pending_meta:
                self.put(pending_meta)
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
                self.discarded += 1
                return
            self.put(self.config)
            self.waiting = False
        self.put(data)
        self.queued += 1

    def reset(self):
        self.revision += 1
        self.discarded += self.queued
        self.queued = 0
        self.window.updated.set()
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
    answers = 0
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
            if isinstance(meta, dict) and meta.get("type") == "rtcAnswer":
                answers += 1
                if answers > 4:
                    raise ValueError
                if frames.direct == "offered" and _valid_signal(meta, answer=True):
                    frames.direct = "answered"
                    # Keep the one-shot answer outside the replaceable GOP.
                    # Wake an idle writer without spending any video credit.
                    frames.answer = json.dumps(meta)
                    if frames.q.empty():
                        frames.q.put_nowait(None)
                continue
            if (
                not valid_meta(meta)
                or meta["displayVersion"] <= version
                or (version and "directVideo" in meta)
            ):
                raise ValueError
            frames.direct = "advertised" if "directVideo" in meta else None
            frames.answer = None
            version = meta["displayVersion"]
            frames.reset()
            frames.config = None
            frames.display_version = version
            # Re-negotiate on every display change, independently of video transport.
            frames.tap_version = version if "atomicTap" in meta else None
            frames.put(
                json.dumps(meta | {"flowControl": "ack-v1", "frameSync": "probe-v1"})
            )
        else:
            data = packet["bytes"]
            if not version or not rate.accept(len(data)):
                raise ValueError
            frames.push(data)


async def write_viewer(ws, frames):
    config = None
    while True:
        if frames.answer is not None:
            answer, frames.answer = frames.answer, None
            await asyncio.wait_for(ws.send_text(answer), 2)
        data = await frames.q.get()
        if data is None:
            continue
        if isinstance(data, dict):
            if frames.current(data):
                await asyncio.wait_for(ws.send_text(json.dumps(data)), 2)
                frames.confirmed += 1
            continue
        frames.size -= len(data)
        if isinstance(data, str):
            config = None
            if frames.direct == "advertised":
                frames.direct = "available"
            await asyncio.wait_for(ws.send_text(data), 2)
        elif data[0] == 1:
            config = data
        else:
            # Config travels with the key it describes, but only video frames
            # advance the cumulative ACK count.
            size = len(data) + (len(config) if config else 0)
            reserved = await frames.reserve(size)
            if reserved:
                if config:
                    frames.writing_config = True
                    await asyncio.wait_for(ws.send_bytes(config), 2)
                    frames.writing_config = False
                frames.window.sending(size)
                await asyncio.wait_for(ws.send_bytes(data), 2)
            config = None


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


def _upload_status(db, channel, s):
    # review checks the actor and live route. Also authenticate the exact
    # credential that reported the failure, not just any active one.
    node = current_agent(channel.socket, db)
    if (node.id, node.channel_id, node.epoch) != (s.agent, s.channel, s.epoch):
        return 4003
    return review(db, [s])[s.id]


async def _recover_upload(ws, s):
    # The independent control and video sockets can arrive out of order.
    # Never infer a network failure from the disconnect code or online state.
    try:
        await asyncio.wait_for(s.upload_failed.wait(), 0.3)
    except TimeoutError:
        return "node_video_disconnected"
    if time.monotonic() - s.upload_failed_at > 2:
        return "node_video_disconnected"

    hub = ws.app.state.hub
    channel = hub.nodes.get(s.agent)
    if (
        not channel
        or (channel.id, channel.epoch) != (s.channel, s.epoch)
        or s.done.is_set()
        or not s.ready.is_set()
    ):
        return "upload_recovery_denied"
    try:
        result = await asyncio.wait_for(run_db(ws, _upload_status, channel, s), 2)
    except FAILURES:
        result = 4003
    if (
        s.done.is_set()
        or hub.streams.get(s.id) is not s
        or hub.nodes.get(s.agent) is not channel
    ):
        return "upload_recovery_denied"
    if not isinstance(result, datetime):
        s.stop(result if result in (4001, 4004, 4008) else 4003)
        return "upload_recovery_denied"
    # The existing 15s reconnect gap still requires a fresh one-use ticket.
    s.stop(1001)
    return "node_upload_network"


async def relay(ws, s):
    frames = Frames()
    tasks = [
        asyncio.create_task(fn)
        for fn in (s.done.wait(), inputs(ws, s, frames), s.ready.wait())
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
        node_video = tasks[3]
        if node_video not in done:
            if (
                tasks[1] in done
                and isinstance(tasks[1].exception(), WebSocketDisconnect)
                or tasks[-1] in done
                and isinstance(tasks[-1].exception(), TimeoutError)
            ):
                s.stop(1001)
            return _relay_exit(s, tasks, done)
        # Proxies can normalize an abnormal transport close to 1000/1001.
        # Protocol errors, explicit stops and concurrent failures win.
        exc = node_video.exception()
        if (
            len(done) != 1
            or not isinstance(exc, WebSocketDisconnect)
            or exc.code not in (1000, 1001, 1005, 1006)
            or s.done.is_set()
        ):
            return _relay_exit(s, tasks, done)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        frames.log(s.trace)
    # Stop relaying input before waiting for the report and database checks.
    return await _recover_upload(ws, s)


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
