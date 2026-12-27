"""Run the stdio adapter or serve just the ERP application's MCP route."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager

from tts_erp_v2.mcp_server.client import ErpClient, ErpConfigError
from tts_erp_v2.mcp_server.server import create_server


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="tts-erp-mcp",
        description="tts-erp MCP server (read-only v2 API tools)",
    )
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http"),
        default=os.environ.get("TTS_ERP_MCP_TRANSPORT", "stdio"),
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9879)
    return parser.parse_args(argv)


async def _stdio(client: ErpClient) -> None:
    try:
        await create_server(client).run_stdio_async()
    finally:
        await client.aclose()


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if args.transport == "streamable-http":
        import uvicorn
        from starlette.applications import Starlette
        from starlette.routing import Route

        from tts_erp_v2.app import app

        @asynccontextmanager
        async def lifespan(_: Starlette) -> AsyncIterator[None]:
            async with app.router.lifespan_context(app):
                yield

        # Compatibility listener: never publish the other ERP routes on this port.
        listener = Starlette(
            routes=[Route("/mcp", app)],
            lifespan=lifespan,
        )
        uvicorn.run(listener, host=args.host, port=args.port, log_level="warning")
        return 0

    try:
        client = ErpClient.from_env(os.environ)
    except ErpConfigError as exc:
        print(f"tts-erp-mcp: {exc}", file=sys.stderr)
        return 2

    asyncio.run(_stdio(client))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
