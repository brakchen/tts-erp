"""Local HTTPS same-origin host for real device-agent E2E probes.

Routes the device-agent gateway subpaths to the dedicated gateway ASGI app and
everything else to the ERP ASGI app, mirroring the production reverse-proxy
split without a proxy in front of the browser. Test-only control endpoints
under /__e2e__ are served by this harness only.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import uvicorn

PREFIX = "/v2/device-agents"


def _gateway_path(path: str) -> bool:
    return (
        path in {PREFIX + "/enroll", PREFIX + "/viewer", PREFIX + "/health"}
        or path.startswith(PREFIX + "/me/")
    )


def create_combined_app():
    from tts_erp_v2.app import build_app
    from tts_erp_v2.device_agents.app import create_app

    erp = build_app()
    gateway = create_app(enabled=True)

    async def lifespan(scope, receive, send):
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return

    async def app(scope, receive, send):
        if scope["type"] == "lifespan":
            await lifespan(scope, receive, send)
            return
        path = scope.get("path", "")
        if scope["type"] == "http" and path == "/__e2e__/viewers/drop":
            hub = gateway.state.hub
            streams = list(hub.streams.values())
            for stream in streams:
                stream.stop(1001)
            body = b'{"dropped":%d}' % len(streams)
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        if scope["type"] == "http" and path == "/__e2e__/health":
            hub = gateway.state.hub
            body = (
                f'{{"streams":{len(hub.streams)},"gaps":{len(hub.gaps)},'
                f'"channels":{len(hub.nodes)}}}'
            ).encode()
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        target = gateway if _gateway_path(path) else erp
        await target(scope, receive, send)

    app.erp = erp  # type: ignore[attr-defined]
    app.gateway = gateway  # type: ignore[attr-defined]
    return app


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--cert", required=True)
    parser.add_argument("--key", required=True)
    args = parser.parse_args()
    os.environ.setdefault("TTS_ERP_DEVICE_AGENTS_ENABLED", "1")
    uvicorn.run(
        create_combined_app(),
        host=args.host,
        port=args.port,
        ssl_certfile=args.cert,
        ssl_keyfile=args.key,
        workers=1,
        log_level="info",
        access_log=False,
        ws_max_size=16 * 1024 * 1024,
    )


if __name__ == "__main__":
    main()
