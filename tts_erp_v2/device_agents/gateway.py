"""Single-process control channel. No request-scoped connection survives an await."""

from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from dataclasses import dataclass, field
from uuid import UUID, uuid4

import anyio
from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from sqlalchemy import update
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from tts_erp_v2.db.base import get_session_factory
from tts_erp_v2.db.models.device_agents import DeviceAgent
from tts_erp_v2.device_agents.auth import Budget, current_agent
from tts_erp_v2.device_agents.policy import materialize
from tts_erp_v2.publishing.daily.repository import database_now

router = APIRouter()


@dataclass
class Channel:
    socket: WebSocket
    epoch: int
    id: UUID = field(default_factory=uuid4)
    server_time: str | None = None
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def send(self, body):
        async with self.send_lock:
            await asyncio.wait_for(self.socket.send_json(body), 5)


class Hub:
    def __init__(self):
        self.attach_lock = asyncio.Lock()
        self.timers = set()
        self.gaps = {}
        self.streams = {}
        self.watcher = None
        self.nodes: dict[UUID, Channel] = {}
        self.handshakes = Budget(120)
        self.lock = asyncio.Lock()


def transaction(ws, fn, *args):
    factory = getattr(ws.app.state, "gateway_db", None) or get_session_factory()
    with factory() as db:
        result = fn(db, *args)
        db.commit()
        return result


async def run_db(ws, fn, *args):
    return await run_in_threadpool(transaction, ws, fn, *args)


async def text_frame(ws, seconds):
    msg = await asyncio.wait_for(ws.receive(), seconds)
    if msg["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(msg["code"])
    text = msg.get("text")
    if not text or len(text.encode()) > 8192:
        raise ValueError
    value = json.loads(text)
    if not isinstance(value, dict) or not value:
        raise ValueError
    return value


def node_headers(ws):
    if (
        ws.scope["query_string"]
        or any(h in ws.headers for h in ("cookie", "origin", "x-api-key"))
        or len(ws.headers.getlist("authorization")) != 1
    ):
        raise ValueError
    ws.app.state.hub.handshakes.check(ws.client.host if ws.client else "unknown")


def touch(db, channel, initial):
    node = current_agent(channel.socket, db)
    if node.epoch != channel.epoch or (not initial and node.channel_id != channel.id):
        raise ValueError
    node.channel_id = channel.id
    node.channel_epoch = channel.epoch
    node.channel_seen_at = database_now(db)
    channel.server_time = node.channel_seen_at.isoformat()
    policy = materialize(db, node)
    return node.id, (policy.target_version, policy.is_available) if policy else (
        0,
        False,
    )


def clear(db, node_id, channel_id):
    db.execute(
        update(DeviceAgent)
        .where(DeviceAgent.id == node_id, DeviceAgent.channel_id == channel_id)
        .values(channel_id=None, channel_epoch=None, channel_seen_at=None)
    )


def _close_stream(hub, node_id, current, message):
    stream_id = message.get("streamId")
    stream = hub.streams.get(stream_id) if isinstance(stream_id, str) else None
    if (
        not stream
        or hub.nodes.get(node_id) is not current
        or stream.agent != node_id
        or stream.channel != current.id
        or stream.epoch != current.epoch
        or str(stream.sid) != message.get("sid")
        or stream.done.is_set()
    ):
        return
    if stream.ready.is_set() and message == {
        "type": "close",
        "streamId": stream.id,
        "sid": str(stream.sid),
        "reason": "network",
    }:
        # A report alone is not permission to retain a lease. The relay
        # must observe the data socket disconnect and recheck authorization.
        stream.report_upload_failure()
    else:
        stream.stop(4004)


@router.websocket("/me/channel")
async def signal(ws: WebSocket):
    hub = ws.app.state.hub
    node_id = None
    try:
        node_headers(ws)
        await ws.accept()
        hello = await text_frame(ws, 5)
        epoch = hello.get("epoch")
        if (
            type(epoch) is not int
            or epoch < 1
            or type(hello.get("protocol")) is not int
            or hello != {"type": "hello", "protocol": 1, "epoch": epoch}
        ):
            raise ValueError
        current = Channel(ws, epoch)
        async with hub.lock:
            node_id, version = await run_db(ws, touch, current, True)
            old = hub.nodes.get(node_id)
            hub.nodes[node_id] = current
        if old:
            with suppress(RuntimeError, WebSocketDisconnect, OSError):
                await old.socket.close(4001)
        await current.send(
            {
                "type": "ready",
                "channelId": str(current.id),
                "epoch": epoch,
                "serverTime": current.server_time,
                "directVideo": "rtc-v1",
                "atomicTap": "tap-v1",
            }
        )
        while True:
            message = await text_frame(ws, 30)
            if message.get("type") == "close":
                _close_stream(hub, node_id, current, message)
                continue
            if message != {"type": "ping"}:
                raise ValueError
            _, new = await run_db(ws, touch, current, False)
            if hub.nodes.get(node_id) is not current:
                break
            await current.send({"type": "pong"})
            if new != version:
                await current.send({"type": "configChanged"})
                version = new
    except (ValueError, HTTPException, TimeoutError, RecursionError, SQLAlchemyError):
        with suppress(RuntimeError, WebSocketDisconnect, OSError):
            await ws.close(4003)
    except (RuntimeError, WebSocketDisconnect, OSError):
        pass
    finally:
        if node_id is not None:
            if hub.nodes.get(node_id) is current:
                del hub.nodes[node_id]
            with anyio.CancelScope(shield=True), suppress(SQLAlchemyError):
                await run_db(ws, clear, node_id, current.id)
