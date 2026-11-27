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


@router.get("/system", dependencies=[Depends(authenticated)])
def system(request: Request):
    runtime = request.app.state.runtime
    tools = [*TOOLS, *context_tools(runtime.archive)]
    if runtime.harness:
        tools.extend(runtime.harness.tools)
    return {
        "platform": f"{platform.system()} {platform.release()}",
        "python": platform.python_version(), "workspace": str(Path.cwd()),
        "model": os.getenv("DEEPSEEK_MODEL", "deepseek-flash"),
        "model_configured": bool(os.getenv("DEEPSEEK_API_KEY")),
        "transport": "HTTP / SSE", "elevation_enabled": False,
        "tools": [{"name": item.name, "description": item.description.splitlines()[0]} for item in tools],
    }
