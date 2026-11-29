"""Task boards, goals, timed prompts, and user interactions."""

import asyncio
from datetime import datetime
from threading import Event, Lock
import time
from typing import Literal
from uuid import uuid4

from langchain.tools import ToolRuntime, tool
from langchain_core.tools import StructuredTool

from ..Agents.harness_store import root_key, thread_key
from ..redaction import redact_secrets
from ._common import tool_errors
from .reminder_tools import due_time

TaskStatus = Literal["pending", "in_progress", "completed", "blocked"]
GoalStatus = Literal["active", "paused", "completed", "blocked"]


def text_input(value, limit=8000):
    value = value.strip()
    if not 1 <= len(value) <= limit:
        raise ValueError(f"内容长度须为 1–{limit} 字符。")
    return value


def required_record(value):
    if value is None:
        raise ValueError("当前会话中没有此记录。")
    return value


class Questions:
    def __init__(self, *, web):
        self.web = web
        self.lock = Lock()
        self.pending = {}

    def open(self, key, question, options):
        question, options = text_input(question), [text_input(option, 200) for option in options]
        if len(options) > 8:
            raise ValueError("最多提供八个选项。")
        item = {
            "id": uuid4().hex, "question": redact_secrets(question), "options": [redact_secrets(option) for option in options],
            "event": Event(), "answer": None,
        }
        with self.lock:
            self.pending.setdefault(key, {})[item["id"]] = item
        return item

    def list(self, key):
        with self.lock:
            return [
                {field: item[field] for field in ("id", "question", "options")}
                for item in self.pending.get(key, {}).values() if item["answer"] is None
            ]

    def answer(self, key, item_id, answer):
        answer = text_input(answer)
        with self.lock:
            item = self.pending.get(key, {}).get(item_id)
            if item is None or item["answer"] is not None:
                return False
            item["answer"] = answer
            item["event"].set()
            return True

    def close(self, key, item):
        with self.lock:
            if group := self.pending.get(key):
                group.pop(item["id"], None)
                if not group:
                    self.pending.pop(key, None)

    def cancel(self, key):
        with self.lock:
            for item in self.pending.pop(key, {}).values():
                item["event"].set()

    def wait_sync(self, question, runtime, options=None, timeout_seconds=120):
        if not self.web:
            if thread_key(runtime) != root_key(thread_key(runtime)):
                return {"ok": False, "error": "请让 CLI 主智能体向用户提问。"}
            for index, choice in enumerate(options or (), 1):
                print(f"{index}. {choice}")
            answer = input(f"\n{question}\n用户: ").strip()
            if answer.isdecimal() and options and 1 <= int(answer) <= len(options):
                answer = options[int(answer) - 1]
            return {"ok": True, "answer": text_input(answer)}
        key = root_key(thread_key(runtime))
        item = self.open(key, question, options or ())
        try:
            item["event"].wait(timeout_seconds)
            return question_result(item)
        finally:
            self.close(key, item)

    async def wait(self, question, runtime, options=None, timeout_seconds=120):
        if not self.web:
            return await asyncio.to_thread(self.wait_sync, question, runtime, options, timeout_seconds)
        key = root_key(thread_key(runtime))
        item = self.open(key, question, options or ())
        deadline = time.monotonic() + timeout_seconds
        try:
            while not item["event"].is_set() and time.monotonic() < deadline:
                await asyncio.sleep(0.15)
            return question_result(item)
        finally:
            self.close(key, item)


def question_result(item):
    return {"ok": True, "answer": item["answer"]} if item["answer"] is not None else {
        "ok": False, "error": "等待用户回答超时。", "status": "timed_out",
    }


def planning_tools(store, questions, *, enable_schedule):
    @tool
    @tool_errors
    def todo_write(items: list[dict], runtime: ToolRuntime) -> dict:
        """保存当前会话的待办列表，每项包含 content 与 status。"""
        if len(items) > 50:
            raise ValueError("最多保存 50 个待办。")
        todos = []
        for item in items:
            status = item.get("status", "pending")
            if not isinstance(item.get("content"), str) or status not in {"pending", "in_progress", "completed", "blocked"}:
                raise ValueError("待办需要有效的 content 和 status。")
            todos.append({"content": text_input(item["content"], 500), "status": status})
        return {"ok": True, **store.put(thread_key(runtime), "todo", {"items": todos})}

    @tool
    @tool_errors
    def create_goal(objective: str, runtime: ToolRuntime) -> dict:
        """用户明确要求持续目标时，在当前主会话创建持久目标。"""
        key = thread_key(runtime)
        if key != root_key(key):
            raise ValueError("持久目标由主智能体管理。")
        def create(previous):
            if previous and previous["status"] in {"active", "paused"}:
                raise ValueError("该会话已有一个未结束的目标。")
            return {"objective": text_input(objective), "status": "active", "updated_at": time.time()}
        return {"ok": True, **store.update(key, "goal", "current", create)}

    @tool
    def get_goal(runtime: ToolRuntime) -> dict:
        """读取当前会话的持久目标和状态。"""
        return {"ok": True, "goal": store.read(root_key(thread_key(runtime)), "goal")}

    @tool
    @tool_errors
    def update_goal(status: GoalStatus, runtime: ToolRuntime, note: str = "") -> dict:
        """更新当前持久目标的状态；遵循用户关于暂停及恢复的指示。"""
        key = thread_key(runtime)
        if key != root_key(key):
            raise ValueError("持久目标由主智能体管理。")
        def update(previous):
            return {**required_record(previous), "status": status, "note": note[:2000], "updated_at": time.time()}
        return {"ok": True, **store.update(key, "goal", "current", update)}

    @tool
    @tool_errors
    def team_task_create(title: str, runtime: ToolRuntime, description: str = "", assignee: str = "") -> dict:
        """在主智能体和子智能体共用的任务板创建一项任务。"""
        return {"ok": True, **store.add(root_key(thread_key(runtime)), "task", {
            "title": text_input(title, 200), "description": description[:4000], "assignee": assignee[:80],
            "status": "pending",
        })}

    @tool
    @tool_errors
    def team_task_get(task_id: str, runtime: ToolRuntime) -> dict:
        """按 ID 查看团队任务。"""
        return {"ok": True, **required_record(store.read(root_key(thread_key(runtime)), "task", task_id))}

    @tool
    def team_task_list(runtime: ToolRuntime) -> dict:
        """列出该会话的团队任务。"""
        return {"ok": True, "tasks": store.list(root_key(thread_key(runtime)), "task")}

    @tool
    @tool_errors
    def team_task_update(
        task_id: str, status: TaskStatus, runtime: ToolRuntime, note: str = "", assignee: str | None = None,
    ) -> dict:
        """更新团队任务状态、进展备注或负责人。"""
        def update(previous):
            row = {**required_record(previous), "status": status, "note": note[:4000]}
            if assignee is not None:
                row["assignee"] = assignee[:80]
            return row
        return {"ok": True, **store.update(root_key(thread_key(runtime)), "task", task_id, update)}

    def ask(question: str, runtime: ToolRuntime, options: list[str] | None = None, timeout_seconds: int = 120) -> dict:
        """向用户显示一个需要回复的问题，可附选项。Web 等待时间为 5–600 秒。"""
        if not 5 <= timeout_seconds <= 600:
            return {"ok": False, "error": "超时必须在 5–600 秒之间。"}
        return questions.wait_sync(question, runtime, options, timeout_seconds)

    async def aask(question: str, runtime: ToolRuntime, options: list[str] | None = None, timeout_seconds: int = 120) -> dict:
        if not 5 <= timeout_seconds <= 600:
            return {"ok": False, "error": "超时必须在 5–600 秒之间。"}
        try:
            return await questions.wait(question, runtime, options, timeout_seconds)
        except ValueError as error:
            return {"ok": False, "error": str(error)}

    def exit_plan(plan: str, runtime: ToolRuntime) -> dict:
        """提交计划请用户确认。只在用户批准后继续编辑或执行计划。"""
        return plan_result(ask(plan, runtime, ["批准", "继续规划"], 300))

    async def aexit_plan(plan: str, runtime: ToolRuntime) -> dict:
        return plan_result(await aask(plan, runtime, ["批准", "继续规划"], 300))

    def plan_result(result):
        return {**result, "approved": result.get("answer") == "批准"}

    tools = [
        todo_write, create_goal, get_goal, update_goal, team_task_create, team_task_get, team_task_list, team_task_update,
        StructuredTool.from_function(tool_errors(ask), coroutine=aask, name="ask_user_question"),
        StructuredTool.from_function(tool_errors(exit_plan), coroutine=aexit_plan, name="exit_plan_mode"),
    ]
    if enable_schedule:
        tools.extend(schedule_tools(store))
    return tools


def schedule_tools(store):
    @tool
    @tool_errors
    def schedule_create(
        prompt: str, runtime: ToolRuntime, run_at: str | None = None, interval_seconds: int | None = None,
        delay_seconds: int | None = None,
    ) -> dict:
        """到点让 Agent 在当前会话实际执行任务。单纯提醒用户时用 reminder_create。

        在带时区的 ISO 8601 run_at 与 delay_seconds 中选一个。重复间隔至少 60 秒。
        """
        scheduled_at = due_time(run_at, delay_seconds)
        if interval_seconds is not None and not 60 <= interval_seconds <= 31_536_000:
            raise ValueError("重复间隔须为 60–31536000 秒。")
        return {"ok": True, **store.add(root_key(thread_key(runtime)), "schedule", {
            "prompt": text_input(prompt), "next_at": scheduled_at, "interval_seconds": interval_seconds,
            "enabled": True, "last_status": None,
        })}

    @tool
    def schedule_list(runtime: ToolRuntime) -> dict:
        """列出当前会话的定时任务。"""
        return {"ok": True, "tasks": store.list(root_key(thread_key(runtime)), "schedule")}

    @tool
    @tool_errors
    def schedule_view(schedule_id: str, runtime: ToolRuntime) -> dict:
        """读取当前会话的定时任务。"""
        return {"ok": True, **required_record(store.read(root_key(thread_key(runtime)), "schedule", schedule_id))}

    @tool
    @tool_errors
    def schedule_edit(
        schedule_id: str, runtime: ToolRuntime, enabled: bool = True, run_at: str | None = None,
        prompt: str | None = None, delete: bool = False,
    ) -> dict:
        """改写、暂停、恢复或删除当前会话中的定时任务。"""
        def update(previous):
            row = {**required_record(previous), "enabled": enabled}
            if delete:
                return None
            if run_at is not None:
                instant = datetime.fromisoformat(run_at)
                if instant.tzinfo is None or instant.timestamp() <= time.time():
                    raise ValueError("run_at 须带时区且是未来时间。")
                row["next_at"] = instant.timestamp()
            if enabled and row["next_at"] <= time.time():
                raise ValueError("恢复时需要提供未来的 run_at。")
            if prompt is not None:
                row["prompt"] = text_input(prompt)
            return row
        row = store.update(root_key(thread_key(runtime)), "schedule", schedule_id, update)
        return {"ok": True, "task": row, "deleted": delete}

    return [schedule_create, schedule_list, schedule_view, schedule_edit]
