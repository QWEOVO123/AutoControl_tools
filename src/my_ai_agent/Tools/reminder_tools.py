"""Dedicated Web reminder tools. Expiry delivers stored text directly to the inbox."""

from datetime import datetime
import time

from langchain.tools import ToolRuntime, tool

from ..Agents.harness_store import root_key, thread_key
from ._common import tool_errors


def due_time(run_at: str | None, delay_seconds: int | None) -> float:
    if (run_at is None) == (delay_seconds is None):
        raise ValueError("请在带时区的绝对时间与延迟秒数中选择一项。")
    now = time.time()
    if delay_seconds is not None:
        if not 1 <= delay_seconds <= 31_536_000:
            raise ValueError("延迟须为 1–31536000 秒。")
        return now + delay_seconds
    instant = datetime.fromisoformat(run_at)
    if instant.tzinfo is None or instant.timestamp() <= now:
        raise ValueError("时间须带时区且晚于当前时间。")
    return instant.timestamp()


def reminder_tools(service):
    def account(runtime):
        return root_key(thread_key(runtime)).split(":", 1)[0]

    def message_for_notification(message):
        message = message.strip()
        if not 1 <= len(message) <= 500:
            raise ValueError("提醒文案须为 1–500 字符。")
        return message

    @tool
    async def reminder_notify(message: str, runtime: ToolRuntime) -> dict:
        """立即发送网页通知。在用户说“现在提醒我”，或“弄好后提醒我”且已完成时调用。无需任何时间参数。"""
        try:
            notification = await service.notify(account(runtime), message_for_notification(message))
        except ValueError as error:
            return {"ok": False, "error": str(error)}
        return {"ok": True, **notification}

    @tool
    @tool_errors
    def reminder_create(
        message: str, runtime: ToolRuntime, delay_seconds: int | None = None, remind_at: str | None = None,
    ) -> dict:
        """按用户指定的未来时间发送网页提醒。立即提醒或本轮完成后提醒使用 reminder_notify。

        相对时间用 delay_seconds，绝对时间用带时区的 ISO 8601 remind_at。只填写一项。
        用户要求 Agent 未来实际执行操作时，使用 schedule_create。
        """
        return {"ok": True, **service.create(
            account(runtime), message_for_notification(message), due_time(remind_at, delay_seconds),
        )}

    @tool
    def reminder_list(runtime: ToolRuntime) -> dict:
        """列出当前用户尚未触发的网页提醒。"""
        return {"ok": True, "reminders": service.pending(account(runtime))}

    @tool
    def reminder_cancel(reminder_id: str, runtime: ToolRuntime) -> dict:
        """按 ID 取消当前用户尚未触发的网页提醒。"""
        if not service.cancel(account(runtime), reminder_id):
            return {"ok": False, "error": "该提醒不存在或已触发。"}
        return {"ok": True}

    return [reminder_notify, reminder_create, reminder_list, reminder_cancel]
