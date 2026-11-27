"""Bounded local child agents and optional CLI-backed delegation."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
import re
import shutil
from threading import Condition, Event
import time
from typing import Literal
from uuid import uuid4

from langchain.tools import ToolRuntime, tool
from langchain_core.messages import AIMessage, HumanMessage

from ..Agents.harness_store import root_key, thread_key
from ..redaction import redact_secrets
from ._common import tool_errors
from .jobs import JOBS, validate_seconds
from .planning_tools import text_input
from .workspace import WORKSPACE, workspace_path


@dataclass
class Child:
    id: str
    owner: str
    name: str
    cwd: Path
    effort: str
    status: str = "running"
    result: str = ""
    agent: object | None = None
    cancel: Event = field(default_factory=Event)

    @property
    def thread(self):
        return f"{self.owner}:agent-{self.id}"

    def summary(self):
        return {"id": self.id, "name": self.name, "status": self.status, "result": self.result}


class Delegation:
    def __init__(self, factory):
        self.factory = factory
        self.executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="agent-child")
        self.condition = Condition()
        self.children = {}
        self.closed = False

    def start(self, owner, prompt, name, effort, seed=()):
        if owner != root_key(owner):
            raise ValueError("子智能体的委派深度上限为一层。")
        message = HumanMessage(content=text_input(prompt))
        with self.condition:
            if self.closed or sum(child.status == "running" for child in self.children.values()) >= 8:
                raise ValueError("子智能体忙，请等待已有任务。")
            if len(self.children) >= 128:
                stale = next((key for key, item in self.children.items() if item.status != "running"), None)
                if stale is not None:
                    del self.children[stale]
            child_id = uuid4().hex
            name = name or f"agent-{child_id[:8]}"
            if not re.fullmatch(r"[a-z][a-z0-9-]{0,39}", name):
                raise ValueError("子智能体名称需以小写字母开头，只能使用小写英文字母、数字和连字符。")
            if any(item.owner == owner and item.name == name for item in self.children.values()):
                raise ValueError("该会话已有同名子智能体。")
            child = Child(child_id, owner, name, workspace_path("."), effort)
            self.children[child.id] = child
            self.executor.submit(self._run, child, [*seed, message])
            return child.summary()

    def _run(self, child, messages):
        workspace = WORKSPACE.set(child.cwd)
        result = ""
        status = "completed"
        try:
            if not child.cancel.is_set():
                if child.agent is None:
                    child.agent = self.factory(child.effort)
                chunks = child.agent.stream(
                    {"messages": messages}, {"configurable": {"thread_id": child.thread}, "recursion_limit": 50},
                    stream_mode="values",
                )
                with_chunks = iter(chunks)
                try:
                    for state in with_chunks:
                        if child.cancel.is_set():
                            break
                        last = state["messages"][-1]
                        if isinstance(last, AIMessage) and not last.tool_calls:
                            result = last.text
                finally:
                    chunks.close()
        except Exception as error:
            status, result = "failed", redact_secrets(str(error))
        finally:
            WORKSPACE.reset(workspace)
            with self.condition:
                child.status = "cancelled" if child.cancel.is_set() else status
                child.result = redact_secrets(result)[:12000]
                self.condition.notify_all()

    def _get(self, owner, child_id):
        child = next((item for item in self.children.values() if item.owner == owner and child_id in (item.id, item.name)), None)
        if child is None or owner != root_key(owner):
            raise ValueError("当前主会话找不到该子智能体。")
        return child

    def send(self, owner, child_id, message):
        prompt = HumanMessage(content=text_input(message))
        with self.condition:
            child = self._get(owner, child_id)
            if child.status == "running":
                raise ValueError("子智能体当前仍在执行。请通过 wait_agent 等待完成后发送后续任务。")
            if self.closed or sum(item.status == "running" for item in self.children.values()) >= 8:
                raise ValueError("子智能体忙，请稍后发送。")
            child.status, child.result = "running", ""
            child.cancel.clear()
            self.executor.submit(self._run, child, [prompt])
            return child.summary()

    def list(self, owner):
        with self.condition:
            return [child.summary() for child in self.children.values() if child.owner == owner]

    def wait(self, owner, child_id, timeout_seconds):
        validate_seconds(timeout_seconds)
        if timeout_seconds > 300:
            raise ValueError("单次等待最多 300 秒。")
        with self.condition:
            child = self._get(owner, child_id)
            self.condition.wait_for(lambda: child.status != "running", timeout=timeout_seconds)
            return child.summary()

    def interrupt(self, owner, child_id):
        with self.condition:
            child = self._get(owner, child_id)
            child.cancel.set()
            JOBS.request_cancel(child.thread)
            return child.summary()

    def stop(self, owner=None):
        with self.condition:
            if owner is None:
                self.closed = True
            for child in self.children.values():
                if owner is None or child.owner == owner:
                    child.cancel.set()
                    JOBS.request_cancel(child.thread)
        if owner is None:
            self.executor.shutdown(wait=False, cancel_futures=True)


def seed_messages(messages):
    budget = 12000
    seed = []
    for message in reversed(messages):
        if not isinstance(message, (HumanMessage, AIMessage)) or getattr(message, "tool_calls", None):
            continue
        content = message.text[-budget:]
        if content:
            seed.append(type(message)(content=content))
            budget -= len(content)
        if budget <= 0:
            break
    return list(reversed(seed))


def delegation_tools(pool):
    @tool
    @tool_errors
    def subagent(prompt: str, runtime: ToolRuntime, name: str = "", reasoning_effort: Literal["none", "low", "high", "max"] = "none") -> dict:
        """启动独立子智能体处理子任务，立即返回 ID。并行任务应负责不同文件或不同 worktree。"""
        return {"ok": True, **pool.start(thread_key(runtime), prompt, name, reasoning_effort)}

    @tool
    @tool_errors
    def subagent_fork(prompt: str, runtime: ToolRuntime, name: str = "", reasoning_effort: Literal["none", "low", "high", "max"] = "none") -> dict:
        """带着当前会话最近的文字上下文启动子智能体。"""
        return {"ok": True, **pool.start(
            thread_key(runtime), prompt, name, reasoning_effort, seed_messages(runtime.state.get("messages", [])),
        )}

    @tool
    def list_subagent_models() -> dict:
        """列出子智能体使用的当前配置模型和可选思考档位。"""
        import os
        return {"ok": True, "models": [os.getenv("DEEPSEEK_MODEL", "deepseek-flash")], "reasoning_efforts": ["none", "low", "high", "max"]}

    @tool
    def list_agents(runtime: ToolRuntime) -> dict:
        """列出由当前会话创建的子智能体和状态。"""
        return {"ok": True, "agents": pool.list(thread_key(runtime))}

    @tool
    @tool_errors
    def send_message(agent_id: str, message: str, runtime: ToolRuntime) -> dict:
        """给已完成的子智能体发送后续任务，沿用其当前会话。"""
        return {"ok": True, **pool.send(thread_key(runtime), agent_id, message)}

    @tool
    @tool_errors
    def wait_agent(agent_id: str, runtime: ToolRuntime, timeout_seconds: float = 20) -> dict:
        """等待子智能体完成或查询其状态与结果。"""
        return {"ok": True, **pool.wait(thread_key(runtime), agent_id, timeout_seconds)}

    @tool
    @tool_errors
    def interrupt_agent(agent_id: str, runtime: ToolRuntime) -> dict:
        """请求终止当前会话的子智能体，已完成的文件修改仍然保留。"""
        return {"ok": True, **pool.interrupt(thread_key(runtime), agent_id)}

    @tool
    @tool_errors
    def subagent_oar(prompt: str, backend: Literal["codex", "claude"], runtime: ToolRuntime) -> dict:
        """调用已安装并登录的本机 Codex 或 Claude CLI，将任务作为只读调查交给它。"""
        path = shutil.which(backend)
        if path is None:
            raise ValueError(f"未找到 {backend} CLI。")
        task = text_input(prompt)
        if backend == "codex":
            args = [path, "exec", "--sandbox", "read-only", "--", task]
        else:
            args = [path, "-p", "--tools", "Read,Glob,Grep", "--", task]
        job = JOBS.start(thread_key(runtime), args, workspace_path("."), 300)
        return {"ok": True, "job_id": job.id, "backend": backend}

    @tool
    @tool_errors
    def ralph(objective: str, runtime: ToolRuntime, max_rounds: int = 3) -> dict:
        """用户明确要求 Ralph 时，逐轮以新子智能体处理固定目标，最多五轮。"""
        if not 1 <= max_rounds <= 5:
            raise ValueError("轮数须为 1–5。")
        owner = thread_key(runtime)
        report = ""
        started = time.monotonic()
        for number in range(1, max_rounds + 1):
            child = pool.start(owner, f"目标：{text_input(objective, 5000)}\n上轮摘要：{report[-2000:]}\n最后一行标为 COMPLETED、BLOCKED 或 CONTINUE。", "", "none")
            result = pool.wait(owner, child["id"], max(0, 240 - (time.monotonic() - started)))
            report = result["result"]
            if result["status"] == "running":
                pool.interrupt(owner, child["id"])
                return {"ok": False, "status": "timed_out", "rounds": number, "report": report}
            marker = report.rstrip().splitlines()[-1].strip() if report.strip() else ""
            if marker in {"COMPLETED", "BLOCKED"} or result["status"] != "completed":
                return {"ok": marker == "COMPLETED", "status": marker.lower() or result["status"], "rounds": number, "report": report}
        return {"ok": False, "status": "round_limit", "rounds": max_rounds, "report": report}

    return [subagent, subagent_fork, list_subagent_models, list_agents, send_message, wait_agent, interrupt_agent, subagent_oar, ralph]
