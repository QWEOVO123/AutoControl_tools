"""Compose auxiliary tooling and manage its per-host resources."""

from pathlib import Path

from langchain.agents.middleware import AgentMiddleware
from langchain.tools import ToolRuntime, tool
from sqlalchemy import select

from ..Tools.browser_tools import BrowserSessions, browser_tools
from ..Tools.delegation import Delegation, delegation_tools
from ..Tools.integration_tools import lsp_tool, mcp_tools, plugin_tools
from ..Tools.jobs import JOBS
from ..Tools.local_harness import LOCAL_HARNESS_TOOLS
from ..Tools.planning_tools import Questions, planning_tools
from ..Tools.session_tools import session_tools
from ..Tools.terminal_tools import Terminals, terminal_tools
from ..Tools.workflow_tools import workflow_tools
from ..Tools.workspace import WORKSPACE
from ..Tools.workspace_tools import Downloads, workspace_tools
from ..web.models import HarnessRecord
from .harness_store import HarnessStore, thread_key


class ToolWorkspace(AgentMiddleware):
    def __init__(self, store):
        self.store = store

    def _cwd(self, request):
        current = self.store.read(thread_key(request.runtime), "worktree")
        return Path(current["path"]) if current else WORKSPACE.get()

    def wrap_tool_call(self, request, handler):
        token = WORKSPACE.set(self._cwd(request))
        try:
            return handler(request)
        finally:
            WORKSPACE.reset(token)

    async def awrap_tool_call(self, request, handler):
        token = WORKSPACE.set(self._cwd(request))
        try:
            return await handler(request)
        finally:
            WORKSPACE.reset(token)


class Harness:
    def __init__(self, database, settings, archive, *, web=False, dispatch=None, model_catalog=None):
        self.settings = settings
        self.archive = archive
        self.model_catalog = model_catalog
        self.store = HarnessStore(database, web=web)
        self.middleware = ToolWorkspace(self.store)
        self.questions = Questions(web=web)
        self.downloads = Downloads(self.store, settings.data_dir)
        self.terminals = Terminals()
        self.browser = BrowserSessions(channel=settings.browser_channel, allow_local=settings.browser_allow_local)
        self.delegation = Delegation(self._child)
        self.base_tools = []
        self.tools = [
            *LOCAL_HARNESS_TOOLS,
            *planning_tools(self.store, self.questions, enable_schedule=web),
            *workspace_tools(self.store, self.downloads),
            *session_tools(self.store, archive, dispatch),
            *delegation_tools(self.delegation),
            *terminal_tools(self.terminals),
            *browser_tools(self.browser),
            *mcp_tools(settings.mcp_servers),
            lsp_tool(settings.lsp_servers),
            *plugin_tools(self.store, settings.plugin_modules, settings.plugin_catalogs),
            *workflow_tools(lambda: [*self.base_tools, *self.tools]),
            self.inspect_tool(),
        ]

    def _child(self, effort):
        from .core import init_agent
        return init_agent(
            probe=False, reasoning_effort=effort, archive=self.archive, harness=self,
            context_token_budget=self.settings.context_token_budget, context_keep_tokens=self.settings.context_keep_tokens,
            model_catalog=self.model_catalog, delegated=True,
        )

    def inspect_tool(self):
        @tool
        def cordis_inspect(runtime: ToolRuntime, tool_name: str | None = None) -> dict:
            """只读检查本项目实际注册的工具及其面向模型的参数。"""
            items = [*self.base_tools, *self.tools]
            if tool_name is None:
                return {"ok": True, "tools": [item.name for item in items]}
            for item in items:
                if item.name == tool_name:
                    return {"ok": True, "name": item.name, "description": item.description, "schema": item.tool_call_schema.model_json_schema()}
            return {"ok": False, "error": "找不到工具。"}
        return cordis_inspect

    def schedules(self):
        # Each user may have multiple sessions, so scan across scoped rows in the scheduler only.
        import json
        with self.store.database.session() as db:
            items = db.scalars(select(HarnessRecord).where(HarnessRecord.kind == "schedule"))
            return [(row.thread_id, json.loads(row.data)) for row in items]

    def close(self, owner=None):
        self.delegation.stop(owner)
        if owner is not None:
            self.questions.cancel(owner)
        self.terminals.close(owner, include_owned=True)
        self.browser.close(owner)
        if owner is None:
            JOBS.close()
