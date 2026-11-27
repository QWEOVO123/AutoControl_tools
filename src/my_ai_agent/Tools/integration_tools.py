"""Configured MCP and LSP clients, plus the local plugin registry."""

import asyncio
import importlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from typing import Literal

import httpx
from langchain.tools import ToolRuntime, tool

from ..Agents.harness_store import thread_key
from ._common import read_document, resolve_path, tool_errors
from .shell_tools import _process_options
from .workspace import workspace_path


def bounded_json(value, limit=16000):
    text = json.dumps(value, ensure_ascii=False, default=str)
    return value if len(text) <= limit else {"preview": text[:limit], "truncated": True}


async def mcp_request(servers, server, method, **kwargs):
    config = servers.get(server)
    if config is None:
        raise ValueError("未配置此 MCP 服务。")
    try:
        from mcp import ClientSession, StdioServerParameters
        from mcp.types import PaginatedRequestParams
        from mcp.client.stdio import stdio_client
        from mcp.client.streamable_http import streamable_http_client
    except ImportError as error:
        raise ValueError("MCP 工具需要安装 mcp 可选依赖。") from error
    async with asyncio.timeout(20):
        if isinstance(config, str):
            transport = streamable_http_client(config)
        else:
            if not config:
                raise ValueError("MCP 命令不能为空。")
            transport = stdio_client(StdioServerParameters(command=config[0], args=config[1:], cwd=str(workspace_path("."))))
        async with transport as streams:
            async with ClientSession(streams[0], streams[1]) as client:
                await client.initialize()
                if cursor := kwargs.pop("cursor", None):
                    kwargs["params"] = PaginatedRequestParams(cursor=cursor)
                value = await getattr(client, method)(**kwargs)
                return bounded_json(value.model_dump(mode="json", by_alias=True))


def mcp_tools(servers):
    def dispatch(server, method, **kwargs):
        try:
            return {"ok": True, "result": asyncio.run(mcp_request(servers, server, method, **kwargs))}
        except Exception as error:
            return {"ok": False, "error": f"MCP 请求失败：{str(error)[:1500]}"}

    @tool
    def list_mcp_resources(server: str, cursor: str | None = None) -> dict:
        """列出已配置 MCP 服务的资源。"""
        return dispatch(server, "list_resources", **({"cursor": cursor} if cursor else {}))

    @tool
    def list_mcp_resource_templates(server: str, cursor: str | None = None) -> dict:
        """列出已配置 MCP 服务支持的资源 URI 模板。"""
        return dispatch(server, "list_resource_templates", **({"cursor": cursor} if cursor else {}))

    @tool
    def read_mcp_resource(server: str, uri: str) -> dict:
        """读取已配置 MCP 服务发布的资源 URI。"""
        return dispatch(server, "read_resource", uri=uri)

    @tool
    def mcp_tools_list(server: str) -> dict:
        """列出已配置 MCP 服务的扩展工具及其参数。"""
        return dispatch(server, "list_tools")

    @tool
    def mcp_tool_call(server: str, name: str, arguments: dict | None = None) -> dict:
        """调用已配置 MCP 服务发布的扩展工具。"""
        return dispatch(server, "call_tool", name=name, arguments=arguments or {})

    return [list_mcp_resources, list_mcp_resource_templates, read_mcp_resource, mcp_tools_list, mcp_tool_call]


async def run_lsp(args, root, target, source, method, parameters):
    options = _process_options(root)
    options.update(stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    process = await asyncio.create_subprocess_exec(*args, **options)

    async def write(message):
        data = json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False).encode("utf-8")
        process.stdin.write(f"Content-Length: {len(data)}\r\n\r\n".encode() + data)
        await process.stdin.drain()

    async def request(identifier, method, params):
        await write({"id": identifier, "method": method, "params": params})
        while True:
            headers = await process.stdout.readuntil(b"\r\n\r\n")
            sizes = [line[15:].strip() for line in headers.splitlines() if line.lower().startswith(b"content-length:")]
            if len(sizes) != 1 or not 1 <= int(sizes[0]) <= 4_000_000:
                raise ValueError("语言服务返回了无效的消息长度。")
            message = json.loads(await process.stdout.readexactly(int(sizes[0])))
            if "method" in message and "id" in message:
                if message["method"] == "workspace/configuration":
                    await write({"id": message["id"], "result": [None] * len(message.get("params", {}).get("items", []))})
                else:
                    await write({"id": message["id"], "error": {"code": -32601, "message": "Unsupported client method"}})
                continue
            if message.get("id") == identifier:
                if "error" in message:
                    raise ValueError(f"语言服务：{message['error'].get('message', '')}")
                return message.get("result")

    try:
        async with asyncio.timeout(15):
            await request(1, "initialize", {
                "processId": os.getpid(), "rootUri": root.as_uri(), "capabilities": {},
                "workspaceFolders": [{"uri": root.as_uri(), "name": root.name}],
            })
            await write({"method": "initialized", "params": {}})
            await write({"method": "textDocument/didOpen", "params": {"textDocument": {
                "uri": target.as_uri(), "languageId": language_id(target), "version": 1, "text": source,
            }}})
            return await request(2, method, parameters)
    except (TimeoutError, asyncio.IncompleteReadError) as error:
        raise ValueError("语言服务没有在限定时间内返回结果。") from error
    finally:
        if process.returncode is None:
            if os.name == "nt":
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            else:
                import signal
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            await process.wait()


def language_id(target):
    return {
        ".py": "python", ".js": "javascript", ".ts": "typescript", ".tsx": "typescriptreact", ".go": "go",
        ".rs": "rust", ".c": "c", ".cpp": "cpp", ".java": "java", ".vue": "vue",
    }.get(target.suffix.lower(), target.suffix.lstrip("."))


def lsp_tool(servers):
    @tool
    @tool_errors
    def lsp(
        operation: Literal["goToDefinition", "findReferences", "goToImplementation", "hover"],
        file_path: str, line: int, character: int,
    ) -> dict:
        """用工作区配置的语言服务查询定义、引用、实现或悬停信息。行号与 UTF-16 列号从 1 开始。"""
        if min(line, character) < 1:
            raise ValueError("行号和列号从 1 开始。")
        target = resolve_path(file_path)
        root = workspace_path(".")
        if not target.is_relative_to(root):
            raise ValueError("文件必须在当前工作区内。")
        args = servers.get(target.suffix.lower()) or servers.get(language_id(target))
        if not args or not (Path(args[0]).is_file() or shutil.which(args[0])):
            raise ValueError("此语言未配置可执行的 LSP 服务。")
        source, _ = read_document(target)
        methods = {"goToDefinition": "definition", "findReferences": "references", "goToImplementation": "implementation", "hover": "hover"}
        params = {"textDocument": {"uri": target.as_uri()}, "position": {"line": line - 1, "character": character - 1}}
        if operation == "findReferences":
            params["context"] = {"includeDeclaration": True}
        result = asyncio.run(run_lsp(args, root, target, source, "textDocument/" + methods[operation], params))
        return {"ok": True, "result": bounded_json(result)}

    return lsp


def plugin_tools(store, modules, catalogs):
    @tool
    @tool_errors
    def plugin_manager(action: Literal["list", "enable", "disable", "inspect"], runtime: ToolRuntime, name: str = "") -> dict:
        """管理服务端预装并加入允许列表的 Python 插件。启用状态按会话保存。"""
        key = thread_key(runtime)
        if action == "list":
            enabled = {item["name"] for item in store.list(key, "plugin")}
            return {"ok": True, "plugins": [{"name": module, "enabled": module in enabled} for module in sorted(modules)]}
        if name not in modules:
            raise ValueError("插件需要由操作者预装并配置。")
        if action == "disable":
            store.put(key, "plugin", None, name)
            return {"ok": True, "enabled": False}
        module = importlib.import_module(modules[name])
        extensions = getattr(module, "AGENT_TOOLS", {})
        if not isinstance(extensions, dict) or not all(callable(value) for value in extensions.values()):
            raise ValueError("插件没有有效的 AGENT_TOOLS 映射。")
        if action == "enable":
            store.put(key, "plugin", {"name": name}, name)
        return {"ok": True, "tools": sorted(extensions)}

    @tool
    @tool_errors
    def plugin_market(query: str = "", limit: int = 20) -> dict:
        """按名称查询操作者配置的只读插件目录。"""
        if not 1 <= limit <= 50 or len(query) > 160:
            raise ValueError("插件检索参数超过限制。")
        matches, errors = [], []
        for url in catalogs[:5]:
            try:
                with httpx.stream("GET", url, timeout=5, follow_redirects=False) as response:
                    response.raise_for_status()
                    data = bytearray()
                    for block in response.iter_bytes():
                        data.extend(block)
                        if len(data) > 500000:
                            raise ValueError("插件目录过大。")
                records = json.loads(data)
                if not isinstance(records, list):
                    raise ValueError("插件目录应为 JSON 数组。")
                for record in records:
                    if isinstance(record, dict) and query.casefold() in str(record.get("name", "")).casefold():
                        matches.append({key: str(record.get(key, ""))[:400] for key in ("name", "version", "description", "url")})
                    if len(matches) >= limit:
                        break
            except (ValueError, httpx.HTTPError):
                errors.append(url)
            if len(matches) >= limit:
                break
        return {"ok": True, "plugins": matches, "unavailable_catalogs": errors}

    @tool
    @tool_errors
    def plugin_call(plugin: str, name: str, arguments: dict, runtime: ToolRuntime) -> dict:
        """调用本会话已启用的可信 Python 插件工具。"""
        if plugin not in modules or store.read(thread_key(runtime), "plugin", plugin) is None:
            raise ValueError("插件尚未启用。")
        function = getattr(importlib.import_module(modules[plugin]), "AGENT_TOOLS", {}).get(name)
        if not callable(function):
            raise ValueError("插件未发布此工具。")
        result = function(**arguments)
        if asyncio.iscoroutine(result):
            result = asyncio.run(result)
        return {"ok": True, "result": bounded_json(result)}

    return [plugin_manager, plugin_market, plugin_call]
