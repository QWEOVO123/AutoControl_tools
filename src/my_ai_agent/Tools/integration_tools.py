"""Configured language services and the local plugin registry."""

import asyncio
import importlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from typing import Literal

from langchain.tools import ToolRuntime, tool

from ..Agents.harness_store import thread_key
from ._common import read_document, resolve_path, tool_errors
from .shell_tools import _process_options
from .workspace import workspace_path


def bounded_json(value, limit=16000):
    text = json.dumps(value, ensure_ascii=False, default=str)
    return value if len(text) <= limit else {"preview": text[:limit], "truncated": True}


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


def plugin_tools(store, modules):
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

    return [plugin_manager, plugin_call]
