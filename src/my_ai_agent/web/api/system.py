import os
import platform
from pathlib import Path

from fastapi import APIRouter, Depends, Request

from ...Agents.context_archive import context_tools
from ...Tools import TOOLS
from ..dependencies import authenticated

router = APIRouter(tags=["system"])


@router.get("/health")
def health():
    return {"status": "ok"}


@router.get("/system")
def system(request: Request, context=Depends(authenticated)):
    runtime = request.app.state.runtime
    tools = [*TOOLS, *context_tools(runtime.archive)]
    tools.extend(runtime.harness.available_tools(context.user_id, runtime.harness.tools))
    return {
        "platform": f"{platform.system()} {platform.release()}",
        "python": platform.python_version(), "workspace": str(Path.cwd()),
        "model": os.getenv("DEEPSEEK_MODEL", "deepseek-flash"),
        "model_configured": bool(os.getenv("DEEPSEEK_API_KEY")),
        "transport": "HTTP / SSE / WebSocket", "elevation_enabled": request.app.state.elevation is not None,
        "tools": [{"name": item.name, "description": item.description.splitlines()[0]} for item in tools],
    }
