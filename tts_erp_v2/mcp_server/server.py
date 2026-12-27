"""Shared MCP tool registration for stdio and Streamable HTTP."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from tts_erp_v2.mcp_server.client import ErpReader
from tts_erp_v2.mcp_server.tools import build_tools

INSTRUCTIONS = "财务指标以 ERP 返回值为准，保留原始金额精度。"


def create_server(client: ErpReader, *, name: str = "tts-erp") -> MCPServer:
    """Create the MCP server with all read-only ERP tools registered."""
    server = MCPServer(
        name=name, instructions=INSTRUCTIONS, log_level="WARNING", subscriptions=False
    )
    for tool in build_tools(client):
        server.add_tool(
            tool,
            annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
        )
    return server
