"""The approval channel and privileged executor live outside the Agent process."""

import asyncio
from dataclasses import dataclass
from hashlib import sha256
from html import escape
import hmac
import json
import time
from typing import Annotated
from uuid import uuid4
from urllib.parse import urlsplit

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .operations import prepare


class Proposal(BaseModel):
    tool: str = Field(max_length=64)
    arguments: dict
    reason: str = Field(min_length=1, max_length=500)
    requester: str = Field(max_length=80)


@dataclass
class Approval:
    proposal: Proposal
    expires: float
    status: str = "pending"
    result: dict | None = None


def create_broker(worker_key, approval_key_hash, origin, executor):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list({"localhost", "127.0.0.1", urlsplit(origin).hostname}))
    requests: dict[str, Approval] = {}

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, error):
        return JSONResponse({"detail": "请求格式无效。"}, status_code=422)

    def staff_only(request):
        if not hmac.compare_digest(request.headers.get("Authorization", ""), "Bearer " + worker_key):
            raise HTTPException(403, "未授权的执行进程。")

    def lookup(request_id):
        item = requests.get(request_id)
        if item is None:
            raise HTTPException(404, "申请不存在。")
        if item.status == "pending" and item.expires <= time.monotonic():
            item.status = "expired"
        return item

    @app.middleware("http")
    async def protect(request, call_next):
        response = await call_next(request)
        response.headers.update({
            "Cache-Control": "no-store", "X-Frame-Options": "DENY",
            "Referrer-Policy": "same-origin", "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
        })
        return response

    @app.post("/internal/requests", status_code=201)
    async def submit(payload: Proposal, request: Request):
        staff_only(request)
        if len(json.dumps(payload.arguments, ensure_ascii=False)) > 48000:
            raise HTTPException(422, "提权参数超过长度限制。")
        try:
            arguments = prepare(payload.tool, payload.arguments)
        except ValueError:
            raise HTTPException(422, "提权参数无效。请检查工具、绝对路径和版本或超时参数。") from None
        for key in list(requests):
            item = requests[key]
            if item.status != "running" and item.expires + 300 < time.monotonic():
                del requests[key]
        if len(requests) >= 64:
            raise HTTPException(429, "提权申请过多。")
        request_id = uuid4().hex
        requests[request_id] = Approval(payload.model_copy(update={"arguments": arguments}), time.monotonic() + 120)
        return {"id": request_id, "arguments": arguments}

    @app.get("/internal/requests/{request_id}")
    async def status(request_id: str, request: Request):
        staff_only(request)
        item = lookup(request_id)
        return {"status": item.status, "result": item.result}

    @app.delete("/internal/requests/{request_id}")
    async def cancel(request_id: str, request: Request):
        staff_only(request)
        item = lookup(request_id)
        if item.status == "pending":
            item.status = "cancelled"
        return {"status": item.status}

    def page(title, content):
        return HTMLResponse(f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
<style>body{{font:16px system-ui;margin:3rem auto;padding:0 1rem;max-width:52rem;color:#17222a}}
pre{{background:#eef1f3;padding:1rem;white-space:pre-wrap;overflow-wrap:anywhere}}
button,input{{font:inherit;padding:.45rem .7rem;margin:.4rem}}</style>
<h1>{title}</h1>{content}</html>""")

    @app.get("/approve/{request_id}", response_class=HTMLResponse)
    async def review(request_id: str):
        item = lookup(request_id)
        if item.status != "pending":
            return page("申请已处理", "<p>请回到工作台查看进度。</p>")
        details = escape(json.dumps(item.proposal.model_dump(), ensure_ascii=False, indent=2))
        return page("批准一次提权操作", f"""
<pre>{details}</pre>
<form method="post">
<label>提权审批密钥<input name="key" type="password" autocomplete="off" required></label>
<button name="decision" value="deny">拒绝</button>
<button name="decision" value="approve">批准并执行</button>
</form>""")

    @app.post("/approve/{request_id}", response_class=HTMLResponse)
    async def decide(
        request_id: str, request: Request, key: Annotated[str, Form(max_length=256)],
        decision: Annotated[str, Form(max_length=8)],
    ):
        if request.headers.get("Origin") != origin or not hmac.compare_digest(
            sha256(key.encode()).hexdigest(), approval_key_hash,
        ):
            return HTMLResponse("审批来源或密钥无效。", status_code=403)
        item = lookup(request_id)
        if item.status != "pending":
            return HTMLResponse("申请已处理或过期。", status_code=409)
        if decision == "deny":
            item.status = "denied"
            return page("已拒绝申请", "<p>可以关闭此页。</p>")
        if decision != "approve":
            raise HTTPException(422, "无效的审批决定。")
        item.status = "running"
        try:
            item.result = await asyncio.to_thread(
                executor, item.proposal.tool, item.proposal.arguments, request_id,
            )
            item.status = "completed"
        except Exception:
            item.status = "failed"
            item.result = {"ok": False, "error": "提权助手执行失败。"}
        return page("申请执行完毕", "<p>请回到工作台查看结果。</p>")

    return app
