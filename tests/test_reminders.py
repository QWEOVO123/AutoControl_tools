import asyncio
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, AIMessageChunk
from starlette.websockets import WebSocketDisconnect

from my_ai_agent.web.app import create_app
from my_ai_agent.web.config import Settings


ORIGIN = {"Origin": "http://testserver"}
PASSWORD = "test-password-for-reminders"


def login(client, username):
    client.app.state.auth.set_password(username, PASSWORD, create=True)
    response = client.post("/api/auth/login", json={"username": username, "password": PASSWORD})
    return response.json()["id"], {"X-CSRF-Token": response.json()["csrf_token"]}


class ReminderModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


class ReminderTests(unittest.TestCase):
    def test_completion_can_notify_now_and_keep_tool_steps_out_of_the_final_answer(self):
        model = ReminderModel(disable_streaming=True, messages=iter([
            AIMessage(content="开始核对。", tool_calls=[{
                "name": "multiply", "id": "verify", "args": {"a": 6, "b": 7},
            }]),
            AIMessage(content="已经核对。", tool_calls=[{
                "name": "reminder_notify", "id": "notify", "args": {"message": "任务做完啦！"},
            }]),
            AIMessage(content="已完成并发出提醒。"),
        ]))
        with tempfile.TemporaryDirectory() as folder, patch("my_ai_agent.Agents.core.LLM_init", return_value=model):
            settings = Settings(_env_file=None, data_dir=Path(folder), cookie_secure=False)
            with TestClient(create_app(settings)) as client:
                user_id, headers = login(client, "tester")
                conversation = client.post("/api/conversations", headers=headers).json()["id"]
                path = f"/api/conversations/{conversation}"
                with client.websocket_connect("/api/events", headers=ORIGIN) as socket:
                    self.assertEqual(socket.receive_json()["type"], "ready")
                    response = client.post(path + "/runs", headers=headers, json={"content": "弄好后提醒我"})
                    self.assertIn("event: run.completed", response.text)
                    notifications = []
                    phases = []
                    for _ in range(20):
                        event = socket.receive_json()
                        if event["type"] == "notification.created":
                            notifications.append(event["notification"])
                        if event["type"] == "conversation.event":
                            if event["event"]["type"] == "message.step":
                                phases.append(event["event"]["text"])
                            if event["event"]["type"] == "run.completed":
                                break
                self.assertEqual(phases, ["开始核对。", "已经核对。"])
                self.assertEqual(len(notifications), 1)
                self.assertEqual(notifications[0]["message"], "任务做完啦！")
                self.assertEqual(notifications[0]["due_at"], notifications[0]["notified_at"])
                self.assertEqual(client.app.state.reminders.pending(user_id), [])
                reply = client.get(path).json()["messages"][-1]
                self.assertEqual(reply["content"], "已完成并发出提醒。")
                self.assertEqual(reply["progress"], phases)
                self.assertEqual([tool["name"] for tool in reply["tool_events"]], ["multiply", "reminder_notify"])

    def test_reminder_delivers_only_as_notification_and_clears_across_connections(self):
        model = ReminderModel(disable_streaming=True, messages=iter([
            AIMessage(content="", tool_calls=[{
                "name": "reminder_create", "id": "takeaway", "args": {"message": "该去取外卖啦！", "delay_seconds": 1},
            }]),
            AIMessage(content="提醒已创建。"),
        ]))
        with tempfile.TemporaryDirectory() as folder, patch("my_ai_agent.Agents.core.LLM_init", return_value=model):
            settings = Settings(_env_file=None, data_dir=Path(folder), cookie_secure=False)
            with TestClient(create_app(settings)) as client:
                user_id, headers = login(client, "tester")
                conversation = client.post("/api/conversations", headers=headers).json()["id"]
                path = f"/api/conversations/{conversation}"
                with client.websocket_connect("/api/events", headers=ORIGIN) as first:
                    with client.websocket_connect("/api/events", headers=ORIGIN) as second:
                        self.assertEqual(first.receive_json()["type"], "ready")
                        self.assertEqual(second.receive_json()["type"], "ready")
                        response = client.post(path + "/runs", headers=headers, json={"content": "稍后提醒我取外卖"})
                        self.assertIn("reminder_create", response.text)
                        self.assertIn("event: run.completed", response.text)

                        def wait_for_reminder(ws):
                            while True:
                                event = ws.receive_json()
                                if event["type"] == "notification.created":
                                    return event["notification"]

                        notification = wait_for_reminder(first)
                        self.assertEqual(wait_for_reminder(second), notification)
                        self.assertEqual(notification["message"], "该去取外卖啦！")
                        rows = client.get(path).json()["messages"]
                        self.assertEqual([row["content"] for row in rows], ["稍后提醒我取外卖", "提醒已创建。"])
                        self.assertFalse(client.app.state.reminders.claim_due(time.time() + 60))
                        path_notifications = "/api/notifications"
                        self.assertEqual(client.get(path_notifications).json(), [notification])
                        self.assertEqual(client.post(path_notifications + "/read", headers=headers).status_code, 200)
                        self.assertTrue(client.get(path_notifications).json()[0]["read"])
                        self.assertEqual(client.delete(path_notifications + "/" + notification["id"]).status_code, 403)
                        self.assertEqual(client.delete(path_notifications + "/" + notification["id"], headers=headers).status_code, 200)
                        self.assertEqual(second.receive_json()["action"], "read")
                        self.assertEqual(second.receive_json()["action"], "clear")
                self.assertEqual(client.get("/api/notifications").json(), [])
                self.assertEqual(client.app.state.reminders.pending(user_id), [])
            with TestClient(create_app(settings)) as client:
                client.post("/api/auth/login", json={"username": "tester", "password": PASSWORD})
                self.assertEqual(client.get("/api/notifications").json(), [])

    def test_socket_requires_session_and_trusted_origin(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = Settings(_env_file=None, data_dir=Path(folder), cookie_secure=False)
            with TestClient(create_app(settings)) as client:
                with self.assertRaises(WebSocketDisconnect):
                    with client.websocket_connect("/api/events", headers=ORIGIN):
                        pass
                user_id, headers = login(client, "tester")
                with self.assertRaises(WebSocketDisconnect):
                    with client.websocket_connect("/api/events", headers={"Origin": "https://other.example"}):
                        pass
                reminder = client.app.state.reminders.create(user_id, "个人提醒", time.time() - 1)
                client.app.state.reminders.claim_due(time.time())
                with client.websocket_connect("/api/events", headers=ORIGIN) as socket:
                    self.assertEqual(socket.receive_json()["type"], "ready")
                    client.post("/api/auth/logout", headers=headers)
                    with self.assertRaises(WebSocketDisconnect):
                        socket.receive_json()
                login(client, "another")
                self.assertEqual(client.get("/api/notifications").json(), [])
                self.assertEqual(client.app.state.reminders.notifications(user_id)[0]["id"], reminder["id"])
            with TestClient(create_app(settings)) as client:
                client.post("/api/auth/login", json={"username": "tester", "password": PASSWORD})
                self.assertEqual(client.get("/api/notifications").json()[0]["message"], "个人提醒")

    def test_scheduled_execution_streams_and_can_be_recovered_while_running(self):
        class ScheduledAgent:
            def __init__(self):
                self.release = asyncio.Event()

            async def astream_events(self, inputs, **kwargs):
                for text in ("第一段", "第二段"):
                    yield {"event": "on_chat_model_stream", "run_id": "model", "data": {"chunk": AIMessageChunk(content=text)}}
                    if text == "第一段":
                        await self.release.wait()

        agent = ScheduledAgent()
        with tempfile.TemporaryDirectory() as folder:
            settings = Settings(_env_file=None, data_dir=Path(folder), cookie_secure=False)
            with TestClient(create_app(settings, agent_factory=lambda _: agent)) as client:
                owner, headers = login(client, "tester")
                conversation = client.post("/api/conversations", headers=headers).json()["id"]
                key = f"{owner}:{conversation}"
                with client.websocket_connect("/api/events", headers=ORIGIN) as socket:
                    self.assertEqual(socket.receive_json()["type"], "ready")
                    client.app.state.runtime.harness.store.add(key, "schedule", {
                        "prompt": "实际执行检查", "next_at": time.time() - 1, "interval_seconds": None,
                        "enabled": True, "last_status": None,
                    })
                    try:
                        started = socket.receive_json()
                        self.assertEqual(started["type"], "conversation.started")
                        self.assertEqual(started["input"]["role"], "scheduled")
                        first = socket.receive_json()
                        self.assertEqual(first["event"]["text"], "第一段")
                        detail = client.get(f"/api/conversations/{conversation}").json()
                        self.assertTrue(detail["running"])
                        self.assertEqual(detail["messages"][-1]["content"], "第一段")
                        self.assertEqual(detail["live_run"], {"id": started["run_id"], "sequence": first["sequence"]})
                    finally:
                        client.portal.call(agent.release.set)
                    self.assertEqual(socket.receive_json()["event"]["text"], "第二段")
                    self.assertEqual(socket.receive_json()["event"]["type"], "run.completed")
                    detail = client.get(f"/api/conversations/{conversation}").json()
                    self.assertFalse(detail["running"])
                    self.assertEqual(detail["messages"][-1]["content"], "第一段第二段")
                    self.assertEqual(client.get("/api/notifications").json(), [])
