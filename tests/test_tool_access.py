from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from langchain.tools import tool
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, ToolMessage
from pydantic import Field

from my_ai_agent.web.app import create_app
from my_ai_agent.web.config import Settings
from my_ai_agent.web.services.tool_access import ToolAccess


ACCESS = "/api/tool-access"
PASSWORD = "fixture-tools-password"


class RecordingModel(GenericFakeChatModel):
    offered: list[set[str]] = Field(default_factory=list)
    tool_results: list[ToolMessage] = Field(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        self.offered.append({item.name for item in tools})
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if isinstance(messages[-1], ToolMessage):
            self.tool_results.append(messages[-1])
        return super()._generate(messages, stop, run_manager, **kwargs)


def call(name, **args):
    return AIMessage(content="", tool_calls=[{"name": name, "id": name, "args": args}])


def login(client, username, *, create=True):
    if create:
        client.app.state.auth.set_password(username, PASSWORD, create=True)
    response = client.post("/api/auth/login", json={"username": username, "password": PASSWORD})
    return {"X-CSRF-Token": response.json()["csrf_token"]}


def new_conversation(client, headers):
    conversation = client.post("/api/conversations", headers=headers).json()["id"]
    return f"/api/conversations/{conversation}"


def run_chat(client, headers, path, content):
    response = client.post(path + "/runs", headers=headers, json={"content": content})
    assert "event: run.completed" in response.text, response.text
    return client.get(path).json()["messages"][-1]["tool_events"]


class ToolAccessTests(unittest.TestCase):
    def test_manual_http_connection_handshakes_and_rejects_redirects(self):
        methods = []

        class MCPHandler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                methods.append((self.path, body["method"]))
                if self.path == "/redirect":
                    self.send_response(307)
                    self.send_header("Location", "/mcp")
                    self.end_headers()
                elif body["method"] == "initialize":
                    result = {
                        "protocolVersion": body["params"]["protocolVersion"], "capabilities": {},
                        "serverInfo": {"name": "HTTP Fixture", "version": "1.0"},
                    }
                    response = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(response)
                else:
                    self.send_response(202)
                    self.end_headers()

        with (
            ThreadingHTTPServer(("127.0.0.1", 0), MCPHandler) as server,
            ThreadPoolExecutor(max_workers=1) as executor,
            tempfile.TemporaryDirectory() as folder,
        ):
            executor.submit(server.serve_forever)
            root = f"http://127.0.0.1:{server.server_port}"
            try:
                settings = Settings(_env_file=None, data_dir=Path(folder), cookie_secure=False)
                with TestClient(create_app(settings)) as client:
                    headers = login(client, "owner")
                    endpoint = ACCESS + "/connections"
                    rejected = client.post(endpoint, headers=headers, json={"url": root + "/redirect"})
                    self.assertEqual(rejected.status_code, 422)
                    self.assertEqual(methods, [("/redirect", "initialize")])
                    self.assertEqual(client.get(ACCESS).json()["connections"], [])
                    connected = client.post(endpoint, headers=headers, json={"url": root + "/mcp"})
                    self.assertEqual(connected.status_code, 200, connected.text)
                    self.assertEqual(connected.json()["name"], "HTTP Fixture")
                    self.assertEqual(methods[1], ("/mcp", "initialize"))
                    self.assertEqual(client.get(ACCESS).json()["pending"], [])
            finally:
                server.shutdown()

    def test_mcp_approval_reuses_grant_and_is_account_scoped(self):
        url = "https://tools.example.test/mcp"
        server_id = ToolAccess(None, {}, None).endpoint(url).id
        model = RecordingModel(disable_streaming=True, messages=iter([
            call("mcp_connect", url=url),
            call("mcp_list", server_id=server_id, kind="tools"),
            AIMessage(content="连接已确认。"),
            call("mcp_connect", url="HTTPS://TOOLS.EXAMPLE.TEST:443/mcp"),
            AIMessage(content="复用已有授权。"),
            call("mcp_connect", url="https://tools.example.test/other"),
            AIMessage(content="连接未获批准。"),
        ]))

        async def fixture(config, cwd, method=None, **kwargs):
            return "Fixture MCP" if method is None else {"tools": [{"name": "sample"}]}

        with (
            tempfile.TemporaryDirectory() as folder,
            patch("my_ai_agent.Agents.core.LLM_init", return_value=model),
            patch("my_ai_agent.web.services.tool_access.mcp_request", side_effect=fixture) as transport,
            patch("my_ai_agent.web.services.tool_access.APPROVAL_SECONDS", 8),
        ):
            settings = Settings(_env_file=None, data_dir=Path(folder), cookie_secure=False)
            with TestClient(create_app(settings)) as client, ThreadPoolExecutor(max_workers=1) as executor:
                headers = login(client, "owner")
                path = new_conversation(client, headers)
                with client.websocket_connect("/api/events", headers={"Origin": "http://testserver"}) as ws:
                    self.assertEqual(ws.receive_json()["type"], "ready")
                    run = executor.submit(run_chat, client, headers, path, "连接 MCP 服务")
                    while ws.receive_json()["type"] != "tool_access.changed":
                        if run.done():
                            self.fail(run.result())
                    [request] = client.get(ACCESS).json()["pending"]
                    self.assertEqual(request["target"], url)
                    self.assertEqual(transport.call_count, 0)
                    approve = ACCESS + "/approvals/" + request["id"]
                    self.assertEqual(client.post(approve, json={"approve": True}).status_code, 403)
                    response = client.post(approve, headers=headers, json={"approve": True})
                    self.assertEqual(response.json()["server_id"], server_id)
                    traces = run.result(timeout=10)
                self.assertEqual([item["name"] for item in traces], ["mcp_connect", "mcp_list"])
                self.assertNotIn("mcp_list", model.offered[0])
                self.assertIn("mcp_list", model.offered[1])
                self.assertIn("sample", str(traces[1]["output"]))
                self.assertEqual(transport.call_count, 2)
                run_chat(client, headers, path, "再连接同一个 MCP")
                self.assertEqual(transport.call_count, 2)
                with client.websocket_connect("/api/events", headers={"Origin": "http://testserver"}) as ws:
                    self.assertEqual(ws.receive_json()["type"], "ready")
                    run = executor.submit(run_chat, client, headers, path, "连接另一个 MCP")
                    while ws.receive_json()["type"] != "tool_access.changed":
                        if run.done():
                            self.fail(run.result())
                    [request] = client.get(ACCESS).json()["pending"]
                    reject = ACCESS + "/approvals/" + request["id"]
                    self.assertEqual(client.post(reject, headers=headers, json={"approve": False}).status_code, 200)
                    self.assertIn("拒绝", str(run.result(timeout=10)[0]["output"]))
                self.assertEqual(transport.call_count, 2)

                other = login(client, "other")
                self.assertEqual(client.get(ACCESS).json()["connections"], [])
                self.assertEqual(client.delete(ACCESS + "/connections/" + server_id, headers=other).status_code, 404)

            with TestClient(create_app(settings)) as client:
                headers = login(client, "owner", create=False)
                [connection] = client.get(ACCESS).json()["connections"]
                self.assertEqual(connection["id"], server_id)
                self.assertEqual(client.delete(ACCESS + "/connections/" + server_id, headers=headers).status_code, 200)
                self.assertEqual(client.get(ACCESS).json()["connections"], [])
                self.assertNotIn("mcp_list", {item["name"] for item in client.get("/api/system").json()["tools"]})

    def test_lsp_is_available_with_advanced_switch_off(self):
        invocations = []

        @tool
        def lsp() -> dict:
            """Fixture language service."""
            invocations.append("lsp")
            return {"ok": True}

        model = RecordingModel(disable_streaming=True, messages=iter([
            call("lsp"), AIMessage(content="查询完成。"),
            call("workflow", steps=[{"tool": "lsp"}]), AIMessage(content="工作流查询完成。"),
            call("plugin_manager", action="list"), AIMessage(content="插件权限未开启。"),
            call("plugin_manager", action="list"), AIMessage(content="插件权限已开启。"),
            call("lsp"), AIMessage(content="查询完成。"),
        ]))
        with (
            tempfile.TemporaryDirectory() as folder,
            patch("my_ai_agent.Agents.core.LLM_init", return_value=model),
            patch("my_ai_agent.Agents.harness.lsp_tool", return_value=lsp),
        ):
            settings = Settings(_env_file=None, data_dir=Path(folder), cookie_secure=False)
            with TestClient(create_app(settings)) as client:
                headers = login(client, "developer")
                path = new_conversation(client, headers)
                self.assertFalse(client.get(ACCESS).json()["advanced_enabled"])
                self.assertEqual(run_chat(client, headers, path, "直接查询 LSP")[0]["status"], "completed")
                self.assertIn("lsp", model.offered[0])
                self.assertNotIn("plugin_manager", model.offered[0])
                self.assertEqual(run_chat(client, headers, path, "通过工作流查询")[0]["status"], "completed")
                self.assertEqual(invocations, ["lsp", "lsp"])
                self.assertEqual(run_chat(client, headers, path, "列出插件"), [])
                self.assertIn("网页设置", str(model.tool_results[-1].content))
                self.assertEqual(client.put(ACCESS + "/advanced", json={"enabled": True}).status_code, 403)
                self.assertEqual(client.put(ACCESS + "/advanced", headers=headers, json={"enabled": True}).status_code, 200)
                self.assertTrue(client.get(ACCESS).json()["advanced_enabled"])
                self.assertEqual(run_chat(client, headers, path, "开启后列出插件")[0]["status"], "completed")
                self.assertIn("plugin_manager", model.offered[-1])
                self.assertEqual(client.put(ACCESS + "/advanced", headers=headers, json={"enabled": False}).status_code, 200)
                self.assertEqual(run_chat(client, headers, path, "关闭后查询 LSP")[0]["status"], "completed")
                self.assertNotIn("plugin_manager", model.offered[-1])
                self.assertEqual(invocations, ["lsp", "lsp", "lsp"])
