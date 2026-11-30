"""Authenticated controls for MCP approvals and advanced tools."""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, StrictBool

from ..dependencies import authenticated, authorized_write


router = APIRouter(prefix="/tool-access", tags=["tool-access"])


class ConnectInput(BaseModel):
    url: str | None = Field(default=None, max_length=2048)
    configured_server: str | None = Field(default=None, max_length=120)


class ApprovalInput(BaseModel):
    approve: StrictBool


class AdvancedInput(BaseModel):
    enabled: StrictBool


def connection_response(result):
    if not result["ok"]:
        raise HTTPException(422, result["error"])
    return result


@router.get("")
async def snapshot(request: Request, context=Depends(authenticated)):
    settings = request.app.state.tool_access.snapshot(context.user_id)
    elevation = request.app.state.elevation
    return {**settings, "elevation_requests": elevation.requests(context.user_id) if elevation else []}


@router.post("/connections")
async def connect(payload: ConnectInput, request: Request, context=Depends(authorized_write)):
    access = request.app.state.tool_access
    try:
        endpoint = access.endpoint(payload.url, payload.configured_server)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return connection_response(await access.connect(context.user_id, endpoint))


@router.delete("/connections/{server_id}")
async def disconnect(server_id: str, request: Request, context=Depends(authorized_write)):
    if not request.app.state.tool_access.disconnect(context.user_id, server_id):
        raise HTTPException(404, "没有找到该 MCP 连接。")
    return {"ok": True}


@router.post("/approvals/{request_id}")
async def decide(request_id: str, payload: ApprovalInput, request: Request, context=Depends(authorized_write)):
    result = await request.app.state.tool_access.decide(context.user_id, request_id, payload.approve)
    if result is None:
        raise HTTPException(404, "该连接申请已处理或已过期。")
    return connection_response(result)


@router.put("/advanced")
async def advanced(payload: AdvancedInput, request: Request, context=Depends(authorized_write)):
    request.app.state.tool_access.set_advanced(context.user_id, payload.enabled)
    return {"ok": True}
