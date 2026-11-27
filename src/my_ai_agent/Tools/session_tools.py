"""Model access to authorized sessions, event history, and checkpoint relationships."""

import asyncio
from typing import Literal

from langchain.tools import ToolRuntime, tool
from langchain_core.tools import StructuredTool
from sqlalchemy import func, select

from ..Agents.harness_store import root_key, thread_key
from ..web.models import ContextLink, ContextRecord, Conversation
from ._common import check_limit, tool_errors
from .planning_tools import text_input
from .workspace import workspace_path


def session_tools(store, archive, dispatch=None):
    database = store.database

    def authorized(key, conversation_id):
        if not conversation_id:
            return key
        if not store.web:
            if conversation_id == key:
                return key
            raise ValueError("CLI 仅能访问自身会话。")
        account = root_key(key).split(":", 1)[0]
        with database.session() as db:
            session = db.get(Conversation, conversation_id)
            if session is None or session.user_id != account:
                raise ValueError("找不到该账户下的会话。")
        return f"{account}:{conversation_id}"

    def sessions(key, query, limit):
        check_limit(limit, "limit", 50)
        if not store.web:
            return [{"id": key, "title": "CLI"}] if not query or "cli" in query.lower() else []
        account = root_key(key).split(":", 1)[0]
        statement = select(Conversation).where(Conversation.user_id == account)
        if query:
            title_match = func.instr(func.lower(Conversation.title), func.lower(query)) > 0
            content_match = select(ContextRecord.id).where(
                ContextRecord.conversation_id == Conversation.id,
                func.instr(func.lower(ContextRecord.content), func.lower(query)) > 0,
            ).exists()
            statement = statement.where(title_match | content_match)
        with database.session() as db:
            rows = db.scalars(statement.order_by(Conversation.updated_at.desc()).limit(limit))
            return [{"id": row.id, "title": row.title, "updated_at": row.updated_at} for row in rows]

    @tool
    @tool_errors
    def list_session(runtime: ToolRuntime, limit: int = 20) -> dict:
        """列出当前账户或 CLI 可访问的会话。"""
        return {"ok": True, "sessions": sessions(thread_key(runtime), "", limit)}

    @tool
    def list_workspace(runtime: ToolRuntime) -> dict:
        """查看当前工具的工作区与启动工作区。"""
        from pathlib import Path
        return {"ok": True, "workspace": str(workspace_path(".")), "project": str(Path.cwd())}

    @tool
    @tool_errors
    def session_search(query: str, runtime: ToolRuntime, limit: int = 10) -> dict:
        """按字面关键词搜索当前账户会话的标题与已归档内容。"""
        return {"ok": True, "sessions": sessions(thread_key(runtime), text_input(query, 160), limit)}

    @tool
    @tool_errors
    def session_event_search(
        query: str, runtime: ToolRuntime, session_id: str | None = None,
        scope: Literal["all", "checkpoints", "messages", "tools"] = "all", limit: int = 5,
    ) -> dict:
        """按关键词搜索授权会话中的消息、工具结果或摘要检查点。"""
        return archive.search(authorized(thread_key(runtime), session_id), query, scope, limit)

    @tool
    @tool_errors
    def session_event_read(
        record_id: str, runtime: ToolRuntime, session_id: str | None = None, offset: int = 0, max_chars: int = 4000,
    ) -> dict:
        """按 ID 分页读取授权会话的一条原始归档记录。"""
        return archive.read(authorized(thread_key(runtime), session_id), record_id, offset, max_chars)

    @tool
    @tool_errors
    def session_event_trace(record_id: str, runtime: ToolRuntime, session_id: str | None = None, offset: int = 0) -> dict:
        """查看事件关联的检查点，或分页查看构成检查点的原始记录 ID。"""
        key = authorized(thread_key(runtime), session_id)
        if offset < 0:
            raise ValueError("offset 不能为负。")
        with database.session() as db:
            event = db.get(ContextRecord, (key, record_id))
            if event is None:
                raise ValueError("找不到事件。")
            parents = db.scalars(select(ContextLink.checkpoint_id).where(
                ContextLink.thread_id == key, ContextLink.source_id == record_id,
            ).order_by(ContextLink.checkpoint_id).limit(50)).all()
            source_rows = db.scalars(select(ContextLink.source_id).where(
                ContextLink.thread_id == key, ContextLink.checkpoint_id == record_id,
            ).order_by(ContextLink.source_id).offset(offset).limit(51)).all()
        return {
            "ok": True, "record_id": record_id, "checkpoint_ids": parents, "source_ids": source_rows[:50],
            "next_offset": offset + 50 if len(source_rows) > 50 else None,
        }

    @tool
    @tool_errors
    def session_trace(runtime: ToolRuntime, session_id: str | None = None, offset: int = 0, limit: int = 20) -> dict:
        """按时间分页查看授权会话的消息、工具和检查点事件。"""
        key = authorized(thread_key(runtime), session_id)
        check_limit(limit, "limit", 50)
        if offset < 0:
            raise ValueError("offset 不能为负。")
        with database.session() as db:
            rows = db.execute(select(
                ContextRecord.id, ContextRecord.kind, ContextRecord.name, ContextRecord.created_at,
                func.substr(ContextRecord.content, 1, 300).label("preview"),
            ).where(ContextRecord.thread_id == key).order_by(
                ContextRecord.created_at, ContextRecord.id,
            ).offset(offset).limit(limit + 1)).mappings().all()
        return {"ok": True, "events": [dict(row) for row in rows[:limit]], "next_offset": offset + limit if len(rows) > limit else None}

    async def send(session_id: str, message: str, runtime: ToolRuntime) -> dict:
        """在用户明确要求时，为同一账户的另一个会话排队一条消息。"""
        try:
            caller = thread_key(runtime)
            target = authorized(caller, session_id)
            if target == root_key(caller):
                raise ValueError("目标必须为当前会话以外的会话。")
            return await dispatch(target, text_input(message))
        except ValueError as error:
            return {"ok": False, "error": str(error)}

    tools = [list_session, list_workspace, session_search, session_event_search, session_event_read, session_event_trace, session_trace]
    if dispatch is not None:
        tools.append(StructuredTool.from_function(coroutine=send, name="session_send_message"))
    return tools
