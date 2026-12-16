"""CLI entry point for the tts-erp MCP server.

Default transport is stdio. The optional streamable HTTP transport requires
TTS_ERP_MCP_TOKEN for every request and can bind any interface for external
access behind HTTPS (or directly when the operator accepts that risk).
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence

from tts_erp_v2.mcp_server.client import ErpClient, ErpConfigError
from tts_erp_v2.mcp_server.server import create_http_app, create_server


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


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        client = ErpClient.from_env(os.environ)
    except ErpConfigError as exc:
        print(f"tts-erp-mcp: {exc}", file=sys.stderr)
        return 2

    server = create_server(client)
    if args.transport == "stdio":
        server.run(transport="stdio")
        return 0

    token = os.environ.get("TTS_ERP_MCP_TOKEN", "").strip()
    if not token:
        print(
            "tts-erp-mcp: streamable-http 模式必须设置 TTS_ERP_MCP_TOKEN",
            file=sys.stderr,
        )
        return 2

    import uvicorn

    app = create_http_app(server, token=token, host=args.host)
    print(
        f"tts-erp-mcp: streamable-http listening on {args.host}:{args.port}/mcp "
        "(Bearer token required)",
        file=sys.stderr,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
