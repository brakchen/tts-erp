"""Shared MCP tool registration for stdio and Streamable HTTP."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from tts_erp_v2.mcp_server.client import ErpReader
from tts_erp_v2.mcp_server.tools import build_tools

INSTRUCTIONS = (
    "tts-erp 只读数据助手。需要理解系统口径或表结构时先调用 get_llm_context；"
    "查询通常先用 list_shops 解析内部 shop_pk。金额为后端返回的字符串，"
    "不要在本地重算财务公式。当前服务只暴露只读查询工具。"
)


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
