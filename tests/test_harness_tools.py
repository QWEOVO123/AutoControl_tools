import asyncio
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from langchain.tools import ToolRuntime
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from my_ai_agent.Agents.context_archive import ContextArchive
from my_ai_agent.Agents.core import init_agent
from my_ai_agent.Agents.harness import Harness
from my_ai_agent.Tools.file_tools import edit_file, read_file
from my_ai_agent.Tools.browser_tools import BrowserSessions, browser_tools
from my_ai_agent.Tools.integration_tools import lsp_tool
from my_ai_agent.Tools.local_harness import apply_patch, git as run_git
from my_ai_agent.Tools.mcp_client import mcp_request
from my_ai_agent.Tools.workspace import WORKSPACE
from my_ai_agent.web.app import create_app
from my_ai_agent.web.config import Settings
from my_ai_agent.web.database import Database


def runtime(key="cli"):
    return ToolRuntime(
        state={}, context=None, config={"configurable": {"thread_id": key}},
        stream_writer=lambda value: None, tool_call_id="tool-test", store=None,
    )


class FakeModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


class HarnessToolsTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name)
        self.settings = Settings(_env_file=None, data_dir=self.path / ".agent-data")
        self.settings.data_dir.mkdir()
        self.database = Database(self.settings.database_url)
        self.addCleanup(self.database.engine.dispose)
        self.database.initialize()
        self.harness = Harness(self.database, self.settings, ContextArchive(self.database))
        self.addCleanup(self.harness.close)
        token = WORKSPACE.set(self.path)
        self.addCleanup(WORKSPACE.reset, token)
        self.extensions = {item.name: item for item in self.harness.tools}

    def test_concurrent_versioned_edit_and_patch(self):
        target = self.path / "sample.txt"
        target.write_bytes(b"initial\n")
        version = read_file.func(str(target))["version"]
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(
                lambda value: edit_file.func(str(target), "initial", value, expected_version=version),
                ["parent", "child"],
            ))
        self.assertEqual(sum(result["ok"] for result in results), 1)
        self.assertEqual(next(item["code"] for item in results if not item["ok"]), "FS_STALE_VERSION")
        winner = target.read_text().strip()
        result = apply_patch.func(f"diff --git a/sample.txt b/sample.txt\n--- a/sample.txt\n+++ b/sample.txt\n@@ -1 +1 @@\n-{winner}\n+patched\n")
        self.assertTrue(result["ok"], result)
        self.assertEqual(target.read_text(), "patched\n")
        self.assertFalse(apply_patch.func(
            "diff --git a/.env b/.env\nnew file mode 100644\n--- /dev/null\n+++ b/.env\n@@ -0,0 +1 @@\n+protected\n"
        )["ok"])

    def test_programmatic_calls_and_team_scope(self):
        from my_ai_agent.Tools import TOOLS
        self.harness.base_tools = TOOLS
        create = self.extensions["team_task_create"].func
        item = create("编写测试", runtime())
        self.assertTrue(item["ok"], item)
        update = self.extensions["team_task_update"].func
        self.assertTrue(update(item["id"], "completed", runtime("cli:agent-example"))["ok"])
        self.assertFalse(update(item["id"], "blocked", runtime("different"))["ok"])
        program = self.extensions["run_code"].func(
            'result = {"product": call("multiply", a=6, b=7), "board": call("team_task_list")}', runtime(), 10,
        )
        self.assertTrue(program["ok"], program)
        self.assertEqual(program["result"]["product"], 42)
        self.assertEqual(program["result"]["board"]["tasks"][0]["status"], "completed")

    def test_toolchain_registration_is_reused_by_workspace_probe(self):
        registry = self.path / "toolchains.sqlite3"
        with patch("my_ai_agent.Tools.toolchains.registry_path", return_value=registry):
            register = self.extensions["register_toolchain"].func
            result = register("python", "fixture", sys.executable)
            self.assertTrue(result["ok"])
            self.assertEqual(register("python", "fixture", sys.executable), result)
            records = self.extensions["load_workspace_dependencies"].func(str(self.path))["registered_toolchains"]
        self.assertEqual(records, [{"name": "python", "version": "fixture",
                                    "executable": str(Path(sys.executable).resolve()), "available": True}])

    @unittest.skipUnless(shutil.which("git"), "Git required")
    def test_worktree_separates_project_files(self):
        def git(*args):
            return run_git(args, cwd=self.path)
        git("init")
        (self.path / "base.txt").write_text("original")
        git("add", "base.txt")
        git("-c", "user.name=Fixture", "-c", "user.email=test@example.test", "-c", "commit.gpgsign=false", "commit", "-m", "fixture")
        result = self.extensions["enter_worktree"].func(runtime(), "temporary-task")
        self.assertTrue(result["ok"], result)
        (Path(result["path"]) / "base.txt").write_text("updated")
        self.assertEqual((self.path / "base.txt").read_text(), "original")
        self.assertTrue(self.extensions["exit_worktree"].func(runtime())["ok"])
        self.assertEqual((Path(result["path"]) / "base.txt").read_text(), "updated")

    def test_delegation_follows_parent_effort_and_keeps_child_history(self):
        child_inputs = []

        class ChildModel(FakeModel):
            def _generate(self, messages, stop=None, run_manager=None, **kwargs):
                child_inputs.append([message.text for message in messages])
                return super()._generate(messages, stop, run_manager, **kwargs)

        def parent_model(tool_name, arguments):
            return FakeModel(disable_streaming=True, messages=iter([
                AIMessage(content="", tool_calls=[{"id": tool_name, "name": tool_name, "args": arguments}]),
                AIMessage(content="delegated"),
            ]))

        models = [
            parent_model("subagent", {"prompt": "summarize", "name": "helper"}),
            ChildModel(disable_streaming=True, messages=iter([AIMessage(content="child complete")])),
            parent_model("send_message", {"agent_id": "helper", "message": "continue"}),
            ChildModel(disable_streaming=True, messages=iter([AIMessage(content="child continued")])),
        ]
        with patch("my_ai_agent.Agents.core.LLM_init", side_effect=models) as model_factory:
            config = {"configurable": {"thread_id": "cli"}}
            parent = init_agent(probe=False, harness=self.harness, reasoning_effort="max")
            parent.invoke({"messages": [{"role": "user", "content": "delegate"}]}, config)
            wait = self.extensions["wait_agent"].func
            first = wait("helper", runtime(), 10)
            self.assertEqual((first["result"], first["reasoning_effort"]), ("child complete", "max"))
            self.assertFalse(wait("helper", runtime("other"), 0)["ok"])

            parent = init_agent(probe=False, harness=self.harness)
            parent.invoke({"messages": [{"role": "user", "content": "follow up"}]}, config)
            second = wait("helper", runtime(), 10)
            self.assertEqual((second["result"], second["reasoning_effort"]), ("child continued", "high"))
            self.assertEqual(second["id"], first["id"])
            self.assertEqual(child_inputs[-1][-3:], ["summarize", "child complete", "continue"])
            self.assertEqual(
                [call.kwargs["reasoning_effort"] for call in model_factory.call_args_list],
                ["max", "max", "high", "high"],
            )

    def test_terminal_keeps_shell_state(self):
        if os.name == "nt":
            try:
                import winpty
            except ImportError:
                self.skipTest("optional Windows PTY is not installed")
        shell = "pwsh" if os.name == "nt" else "bash"
        assignment = "$value = 'alive-value'" if os.name == "nt" else "value=alive-value"
        reading = "Write-Output $value" if os.name == "nt" else "printf '%s\\n' \"$value\""
        item = self.extensions["terminal_open"].func(runtime(), shell)
        self.assertTrue(item["ok"], item)
        terminal = item["id"]
        self.assertTrue(self.extensions["terminal_send"].func(terminal, assignment, runtime())["ok"])
        self.assertTrue(self.extensions["terminal_send"].func(terminal, reading, runtime())["ok"])
        deadline = time.monotonic() + 8
        text = ""
        while time.monotonic() < deadline:
            result = self.extensions["terminal_read"].func(terminal, runtime())
            text = result["text"]
            if text.count("alive-value") >= 2 or "alive-value\r\n" in text or "alive-value\n" in text:
                break
            time.sleep(0.15)
        self.assertIn("alive-value", text)
        self.assertFalse(self.extensions["terminal_read"].func(terminal, runtime("other"))["ok"])
        self.assertTrue(self.extensions["terminal_close"].func(terminal, runtime())["ok"])

    def test_lsp_uses_stdio_protocol(self):
        source = self.path / "fixture.py"
        source.write_text("sample = 42\n")
        server = self.path / "language_server.py"
        server.write_text("""
import json, sys
while True:
    header = sys.stdin.buffer.readline()
    if not header:
        break
    size = int(header.split(b':')[1])
    sys.stdin.buffer.readline()
    request = json.loads(sys.stdin.buffer.read(size))
    if 'id' not in request:
        continue
    result = {'capabilities': {}} if request['method'] == 'initialize' else {'contents': str(request['params']['position'])}
    data = json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'result': result}).encode()
    sys.stdout.buffer.write(f'Content-Length: {len(data)}\\r\\n\\r\\n'.encode() + data)
    sys.stdout.buffer.flush()
""", encoding="utf-8")
        tool = lsp_tool({".py": [sys.executable, "-u", str(server)]})
        result = tool.invoke({"operation": "hover", "file_path": "fixture.py", "line": 1, "character": 1})
        self.assertTrue(result.get("ok"), result)
        self.assertIn("'character': 0", result["result"]["contents"])

    def test_mcp_resources_over_stdio(self):
        server = self.path / "mcp_server.py"
        server.write_text("""
from mcp.server.mcpserver import MCPServer
server = MCPServer("fixture")
@server.resource("fixture://example")
def example() -> str:
    return "resource content"
server.run(transport="stdio")
""", encoding="utf-8")
        config = (sys.executable, "-u", str(server))
        listed = asyncio.run(mcp_request(config, self.path, "list_resources"))
        self.assertEqual(listed["resources"][0]["uri"], "fixture://example")
        found = asyncio.run(mcp_request(config, self.path, "read_resource", uri="fixture://example"))
        self.assertEqual(found["contents"][0]["text"], "resource content")

    @unittest.skipUnless(os.getenv("AGENT_TEST_BROWSER_CHANNEL"), "requires an installed browser channel")
    def test_browser_tools_use_a_local_fixture(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from threading import Thread

        class Fixture(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(b'<title>Fixture</title><label>Value<input id="val"></label><p>Read me</p>')

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            browser = BrowserSessions(channel=os.getenv("AGENT_TEST_BROWSER_CHANNEL"), allow_local=True)
            tools = {item.name: item.func for item in browser_tools(browser)}
            try:
                page = tools["stagehand_navigate"](f"http://127.0.0.1:{server.server_port}", runtime())
                self.assertTrue(page["ok"], page)
                self.assertIn("Value", tools["stagehand_observe"](runtime())["snapshot"])
                self.assertEqual(tools["stagehand_extract"]("p", runtime())["values"], ["Read me"])
                self.assertTrue(tools["stagehand_act"]("#val", "fill", runtime(), "example")["ok"])
                self.assertTrue(tools["stagehand_screenshot"]("screenshot.png", runtime())["ok"])
                self.assertTrue((self.path / "screenshot.png").is_file())
                self.assertEqual(len(tools["stagehand_tabs"](runtime())["tabs"]), 1)
                self.assertFalse(tools["stagehand_observe"](runtime("other"), page["tab_id"])["ok"])
            finally:
                browser.close()
                server.shutdown()
                thread.join(4)


class HarnessWebTests(unittest.TestCase):
    def test_agent_questions_resume_authenticated_stream(self):
        from threading import Thread
        with tempfile.TemporaryDirectory() as directory:
            settings = Settings(_env_file=None, data_dir=Path(directory), cookie_secure=False)
            model = FakeModel(disable_streaming=True, messages=iter([
                AIMessage(content="", tool_calls=[{
                    "name": "ask_user_question", "id": "question", "args": {"question": "选择路线", "options": ["A", "B"]},
                }]),
                AIMessage(content="已继续"),
            ]))
            with patch("my_ai_agent.Agents.core.LLM_init", return_value=model), TestClient(create_app(settings)) as client:
                client.app.state.auth.set_password("tester", "temporary-testing-password", create=True)
                session = client.post("/api/auth/login", json={"username": "tester", "password": "temporary-testing-password"})
                headers = {"X-CSRF-Token": session.json()["csrf_token"]}
                identifier = client.post("/api/conversations", headers=headers).json()["id"]
                path = f"/api/conversations/{identifier}"
                response = []
                sender = Thread(target=lambda: response.append(client.post(path + "/runs", headers=headers, json={"content": "提问"})))
                sender.start()
                try:
                    limit = time.monotonic() + 8
                    items = []
                    while time.monotonic() < limit:
                        items = client.get(path + "/questions").json()
                        if items:
                            break
                        time.sleep(0.10)
                    self.assertTrue(items, response[0].text if response else "question timed out")
                    self.assertEqual(items[0]["options"], ["A", "B"])
                    self.assertEqual(client.post(f"{path}/questions/{items[0]['id']}", headers=headers, json={"answer": "B"}).status_code, 200)
                finally:
                    if sender.is_alive():
                        sender.join(5)
                    if sender.is_alive():
                        client.post(path + "/stop", headers=headers)
                        sender.join(5)
                self.assertIn("event: run.completed", response[0].text)

    def test_deliverable_and_due_schedule(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = Settings(_env_file=None, data_dir=Path(directory), cookie_secure=False)
            model = FakeModel(disable_streaming=True, messages=iter([AIMessage(content="定时任务已执行")]))
            with patch("my_ai_agent.Agents.core.LLM_init", return_value=model), TestClient(create_app(settings)) as client:
                app = client.app.state
                app.auth.set_password("tester", "temporary-testing-password", create=True)
                session = client.post("/api/auth/login", json={"username": "tester", "password": "temporary-testing-password"})
                headers = {"X-CSRF-Token": session.json()["csrf_token"]}
                identifier = client.post("/api/conversations", headers=headers).json()["id"]
                path = f"/api/conversations/{identifier}"
                with app.database.session() as db:
                    from my_ai_agent.web.models import Conversation
                    key = f"{db.get(Conversation, identifier).user_id}:{identifier}"
                harness = app.runtime.harness
                item = harness.downloads.save(key, b"contents", "report.txt")
                self.assertEqual(client.get(item["download_url"]).content, b"contents")
                schedule = harness.store.add(key, "schedule", {
                    "prompt": "运行定时任务", "next_at": time.time() - 1, "interval_seconds": None,
                    "enabled": True, "last_status": None,
                })
                limit = time.monotonic() + 8
                while harness.store.read(key, "schedule", schedule["id"])["last_status"] != "completed":
                    self.assertLess(time.monotonic(), limit, "schedule did not complete")
                    time.sleep(0.1)
                self.assertEqual(client.get(path).json()["messages"][-1]["content"], "定时任务已执行")
                self.assertEqual(client.delete(path, headers=headers).status_code, 200)
                self.assertFalse((harness.downloads.root / item["id"]).exists())
