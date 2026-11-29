"""Account-scoped MCP grants and advanced tool permissions."""

import asyncio
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import time
from uuid import uuid4

import httpx
from sqlalchemy import select

from ...Tools.mcp_client import mcp_request
from ...redaction import redact_secrets
from ..models import MCPConnection, ToolPreferences


APPROVAL_SECONDS = 120


@dataclass(frozen=True)
class Endpoint:
    id: str
    transport: str
    target: str
    config: str | tuple[str, ...]


@dataclass
class Approval:
    owner: str
    endpoint: Endpoint
    conversation_id: str
    decision: asyncio.Event
    future: asyncio.Future
    id: str
    expires_at: float
    waiters: int = 0
    deciding: bool = False

    def output(self):
        return {
            "id": self.id, "transport": self.endpoint.transport, "target": self.endpoint.target,
            "expires_at": self.expires_at, "conversation_id": self.conversation_id,
        }


class ToolAccess:
    def __init__(self, database, configured_servers, realtime):
        self.database = database
        self.configured = configured_servers
        self.realtime = realtime
        self.cwd = Path.cwd().resolve()
        self.pending: dict[str, Approval] = {}
        self.connecting: dict[tuple[str, str], asyncio.Task] = {}

    def changed(self, owner):
        self.realtime.publish(owner, {"type": "tool_access.changed"})

    def advanced(self, owner):
        with self.database.session() as db:
            row = db.get(ToolPreferences, owner)
            return bool(row and row.advanced_enabled)

    def set_advanced(self, owner, enabled):
        with self.database.session() as db:
            row = db.get(ToolPreferences, owner)
            if row is None:
                db.add(ToolPreferences(user_id=owner, advanced_enabled=enabled))
            else:
                row.advanced_enabled = enabled
        self.changed(owner)

    def endpoint(self, url=None, configured_server=None):
        if (url is None) == (configured_server is None):
            raise ValueError("请提供一个 HTTP(S) 端点或一个预配置服务名称。")
        if configured_server is not None:
            config = self.configured.get(configured_server)
            if not config:
                raise ValueError("未找到此预配置 MCP 服务。")
            if isinstance(config, list):
                if not config[0].strip():
                    raise ValueError("预配置 MCP 服务的启动命令为空。")
                identity = sha256(json.dumps(["stdio", config]).encode()).hexdigest()
                return Endpoint(identity, "stdio", configured_server, tuple(config))
            url = config
        try:
            url = url.strip()
            parsed = httpx.URL(url)
        except (httpx.InvalidURL, ValueError) as error:
            raise ValueError("MCP 端点格式无效。") from error
        if not (len(url) <= 2048 and parsed.host and parsed.scheme in {"http", "https"}):
            raise ValueError("MCP 端点须为有效的 HTTP(S) URL。")
        if parsed.userinfo or "@" in url.split("/", 3)[2] or "?" in url or "#" in url:
            raise ValueError("MCP 端点不能包含登录凭据、查询参数或片段。")
        if parsed.port == {"http": 80, "https": 443}[parsed.scheme]:
            parsed = parsed.copy_with(port=None)
        canonical = str(parsed.copy_with(raw_path=parsed.raw_path))
        identity = sha256(json.dumps(["http", canonical]).encode()).hexdigest()
        return Endpoint(identity, "http", canonical, canonical)

    def _resolve(self, row):
        try:
            endpoint = self.endpoint(
                url=row.target if row.transport == "http" else None,
                configured_server=row.target if row.transport == "stdio" else None,
            )
        except ValueError:
            return None
        return endpoint if endpoint.id == row.id else None

    def _rows(self, owner):
        with self.database.session() as db:
            return list(db.scalars(select(MCPConnection).where(
                MCPConnection.user_id == owner,
            ).order_by(MCPConnection.name, MCPConnection.id)))

    def _row(self, owner, identity):
        with self.database.session() as db:
            return db.get(MCPConnection, (owner, identity))

    def connections(self, owner):
        return [{
            "id": row.id, "name": row.name, "transport": row.transport, "target": row.target,
            "available": self._resolve(row) is not None,
        } for row in self._rows(owner)]

    def snapshot(self, owner):
        return {
            "advanced_enabled": self.advanced(owner),
            "connections": self.connections(owner),
            "configured_servers": sorted(self.configured),
            "pending": [item.output() for item in self.pending.values() if
                        item.owner == owner and not item.deciding and item.expires_at > time.time()],
        }

    async def _connect(self, owner, endpoint):
        key = owner, endpoint.id
        try:
            try:
                name = await mcp_request(endpoint.config, self.cwd)
            except Exception:
                return {"ok": False, "error": "MCP 握手失败，请核对服务地址、传输方式和运行状态。"}
            with self.database.session() as db:
                row = db.get(MCPConnection, key)
                if row is None:
                    row = MCPConnection(user_id=owner, id=endpoint.id)
                    db.add(row)
                row.name = redact_secrets(name).strip()[:80] or "MCP"
                row.transport, row.target = endpoint.transport, endpoint.target
            self.changed(owner)
            return {"ok": True, "server_id": endpoint.id, "name": row.name}
        finally:
            self.connecting.pop(key, None)

    async def connect(self, owner, endpoint):
        key = owner, endpoint.id
        row = self._row(*key)
        if row is not None and self._resolve(row):
            return {"ok": True, "server_id": row.id, "name": row.name}
        if key not in self.connecting:
            if len(self.connections(owner)) >= 40 and row is None:
                return {"ok": False, "error": "已达到 MCP 连接上限，请先移除不再使用的服务。"}
            self.connecting[key] = asyncio.create_task(self._connect(owner, endpoint))
        return await asyncio.shield(self.connecting[key])

    async def request(self, owner, conversation_id, endpoint):
        row = self._row(owner, endpoint.id)
        if row is not None and self._resolve(row):
            return {"ok": True, "server_id": row.id, "name": row.name}
        item = next((item for item in self.pending.values() if
                     item.owner == owner and item.endpoint.id == endpoint.id and
                     (item.deciding or item.expires_at > time.time())), None)
        if item is None:
            if sum(item.owner == owner for item in self.pending.values()) >= 8:
                return {"ok": False, "error": "待审批请求过多，请先在网页处理已有请求。"}
            item = Approval(owner, endpoint, conversation_id, asyncio.Event(), asyncio.get_running_loop().create_future(),
                            uuid4().hex, time.time() + APPROVAL_SECONDS)
            self.pending[item.id] = item
            self.changed(owner)
        item.waiters += 1
        try:
            if not item.decision.is_set():
                await asyncio.wait_for(item.decision.wait(), max(0, item.expires_at - time.time()))
            return await asyncio.shield(item.future)
        except TimeoutError:
            return {"ok": False, "error": "等待网页 MCP 连接确认超时。"}
        finally:
            item.waiters -= 1
            if not item.waiters and self.pending.pop(item.id, None):
                self.changed(owner)

    async def decide(self, owner, request_id, approve):
        item = self.pending.get(request_id)
        if item is None or item.owner != owner or item.deciding or item.expires_at <= time.time():
            return None
        item.deciding = True
        item.decision.set()
        self.changed(owner)
        result = {"ok": False, "error": "用户已拒绝 MCP 连接。"}
        try:
            if approve:
                result = await self.connect(owner, item.endpoint)
            return result if approve else {"ok": True}
        finally:
            item.future.set_result(result)
            self.pending.pop(item.id, None)

    def disconnect(self, owner, server_id):
        with self.database.session() as db:
            row = db.get(MCPConnection, (owner, server_id))
            if row is None:
                return False
            db.delete(row)
        self.changed(owner)
        return True

    async def call(self, owner, server_id, method, **kwargs):
        row = self._row(owner, server_id)
        endpoint = self._resolve(row) if row is not None else None
        if endpoint is None:
            return {"ok": False, "error": "此 MCP 服务尚未连接，或预配置内容已变更。"}
        try:
            return {"ok": True, "result": await mcp_request(endpoint.config, self.cwd, method, **kwargs)}
        except Exception:
            return {"ok": False, "error": "MCP 请求失败，请检查服务状态及工具参数。"}

    async def close(self):
        active = tuple(self.connecting.values())
        for task in active:
            task.cancel()
        await asyncio.gather(*active, return_exceptions=True)
