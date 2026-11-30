"""Submit a tool invocation to the approval process and wait for its result."""

import asyncio
from contextlib import suppress

import httpx
from langchain.tools import ToolRuntime, tool

from ...Agents.harness_store import thread_key
from ...elevation.operations import APPROVABLE_TOOLS


class ElevationClient:
    def __init__(self, settings, realtime):
        transport = httpx.AsyncHTTPTransport(uds=settings.elevation_socket) if settings.elevation_socket else None
        self.client = httpx.AsyncClient(
            base_url=settings.elevation_broker or "http://localhost",
            headers={"Authorization": "Bearer " + settings.elevation_worker_key.get_secret_value()},
            timeout=5, trust_env=False, transport=transport,
        )
        self.origin = settings.elevation_origin.rstrip("/")
        self.realtime = realtime
        self.pending = {}
        self.jobs = {}

    def requests(self, owner):
        return [item for user, item in self.pending.values() if user == owner]

    def changed(self, owner):
        self.realtime.publish(owner, {"type": "tool_access.changed"})

    async def run(self, owner, tool_name, arguments, reason, *, background_scope=None):
        if background_scope is not None and len(self.jobs) >= 64:
            finished = next((key for key, (_, job) in self.jobs.items() if job.done()), None)
            if finished is None:
                return {"ok": False, "error": "提权后台任务已达到上限。"}
            del self.jobs[finished]
        try:
            response = await self.client.post("/internal/requests", json={
                "tool": tool_name, "arguments": arguments, "reason": reason, "requester": owner,
            })
            response.raise_for_status()
            request_id = response.json()["id"]
            self.pending[request_id] = owner, {
                "id": request_id, "tool": tool_name, "reason": reason,
                "approval_url": f"{self.origin}/approve/{request_id}",
            }
            self.changed(owner)
        except httpx.HTTPStatusError as error:
            if error.response.status_code == 422:
                return {"ok": False, "error": str(error.response.json().get("detail", "提权参数校验失败。"))[:500]}
            return {"ok": False, "error": "提权助手拒绝了请求。"}
        except httpx.HTTPError:
            return {"ok": False, "error": "提权助手暂不可用。"}
        if background_scope is not None:
            self.jobs[request_id] = background_scope, asyncio.create_task(self.wait(owner, request_id))
            return {"ok": True, "job_id": request_id, "status": "pending"}
        return await self.wait(owner, request_id)

    async def wait(self, owner, request_id):
        try:
            async with asyncio.timeout(280):
                while True:
                    status = await self.client.get("/internal/requests/" + request_id)
                    status.raise_for_status()
                    record = status.json()
                    if record["status"] != "pending" and self.pending.pop(request_id, None):
                        self.changed(owner)
                    if record["status"] not in {"pending", "running"}:
                        return record["result"] or {
                            "ok": False, "error": "提权申请已拒绝、取消或过期。", "status": record["status"],
                        }
                    await asyncio.sleep(0.4)
        except (httpx.HTTPError, TimeoutError):
            return {"ok": False, "error": "提权助手暂不可用或等待超时。"}
        finally:
            if self.pending.pop(request_id, None):
                self.changed(owner)
                with suppress(httpx.HTTPError):
                    await self.client.delete("/internal/requests/" + request_id)

    async def close(self):
        tasks = [job for _, job in self.jobs.values()]
        for job in tasks:
            job.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.client.aclose()

    def tools(self):
        @tool
        async def elevated_tool_request(
            tool_name: str, arguments: dict, reason: str, runtime: ToolRuntime, background: bool = False,
        ) -> dict:
            """申请单次提权。使用原工具参数及绝对路径。后台请求返回 job_id，通过 elevated_job_output 查询。"""
            scope = thread_key(runtime)
            owner, _, conversation = scope.partition(":")
            if not conversation or ":agent-" in conversation:
                return {"ok": False, "error": "请由网页主会话发起提权申请。"}
            if tool_name not in APPROVABLE_TOOLS:
                return {"ok": False, "error": "此工具未开放提权。", "tools": sorted(APPROVABLE_TOOLS)}
            return await self.run(owner, tool_name, arguments, reason, background_scope=scope if background else None)

        @tool
        async def elevated_job_output(job_id: str, runtime: ToolRuntime, wait_seconds: float = 0) -> dict:
            """获取当前会话中提权后台任务的审批状态或执行结果，最多等待 30 秒。"""
            entry = self.jobs.get(job_id)
            if entry is None or entry[0] != thread_key(runtime):
                return {"ok": False, "error": "当前会话找不到该提权后台任务。"}
            if not 0 <= wait_seconds <= 30:
                return {"ok": False, "error": "单次等待须为 0–30 秒。"}
            job = entry[1]
            if job.done():
                return job.result()
            try:
                return await asyncio.wait_for(asyncio.shield(job), wait_seconds)
            except TimeoutError:
                return {"ok": True, "status": "pending" if job_id in self.pending else "running"}

        return [elevated_tool_request, elevated_job_output]
