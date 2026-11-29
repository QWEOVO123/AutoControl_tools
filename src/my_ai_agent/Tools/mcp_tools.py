"""Agent entry points for Web-approved MCP connections."""

from langchain.tools import ToolRuntime, tool

from ..Agents.harness_store import thread_key


MCP_OPERATIONS = {
    "tools": "list_tools",
    "resources": "list_resources",
    "resource_templates": "list_resource_templates",
}


def mcp_tools(access):
    @tool
    async def mcp_connect(
        runtime: ToolRuntime, url: str | None = None, configured_server: str | None = None,
    ) -> dict:
        """用户明确要求连接 MCP 时使用。提供 HTTP(S) 端点或预配置服务名称之一。

        新端点等待网页确认，已授权端点直接返回 server_id。不要提供凭据或启动命令。
        """
        owner, _, conversation = thread_key(runtime).partition(":")
        if not conversation or ":agent-" in conversation:
            return {"ok": False, "error": "请在网页主会话中申请 MCP 连接。"}
        try:
            endpoint = access.endpoint(url, configured_server)
        except ValueError as error:
            return {"ok": False, "error": str(error)}
        return await access.request(owner, conversation, endpoint)

    @tool
    async def mcp_connections(runtime: ToolRuntime) -> dict:
        """列出当前账户可用的已授权 MCP 服务与 server_id。"""
        owner = thread_key(runtime).split(":", 1)[0]
        return {"ok": True, "connections": [row for row in access.connections(owner) if row["available"]]}

    @tool
    async def mcp_list(
        server_id: str, kind: str, runtime: ToolRuntime, cursor: str | None = None,
    ) -> dict:
        """列出已授权 MCP 服务的工具及参数、资源或资源模板。kind 为 tools、resources 或 resource_templates。"""
        method = MCP_OPERATIONS.get(kind)
        if method is None:
            return {"ok": False, "error": "无效的 MCP 列表类型。"}
        owner = thread_key(runtime).split(":", 1)[0]
        return await access.call(owner, server_id, method, cursor=cursor)

    @tool
    async def mcp_read_resource(server_id: str, uri: str, runtime: ToolRuntime) -> dict:
        """按 URI 读取已授权 MCP 服务发布的资源。"""
        owner = thread_key(runtime).split(":", 1)[0]
        return await access.call(owner, server_id, "read_resource", uri=uri)

    @tool
    async def mcp_call(server_id: str, name: str, runtime: ToolRuntime, arguments: dict | None = None) -> dict:
        """调用已授权 MCP 服务的扩展工具。先用 mcp_list 获取工具参数。"""
        owner = thread_key(runtime).split(":", 1)[0]
        return await access.call(owner, server_id, "call_tool", name=name, arguments=arguments or {})

    return [mcp_connect, mcp_connections, mcp_list, mcp_read_resource, mcp_call]
