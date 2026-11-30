import asyncio
from contextlib import asynccontextmanager
import os
import sys

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.exceptions import RequestValidationError
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .api import attachments, auth, conversations, harness, media, realtime, runs, system, tool_access
from .config import Settings
from .database import Database
from .security import AuthService
from .services.attachments import AttachmentService
from .services.conversations import ConversationService
from .services.elevation import ElevationClient
from .services.realtime import RealtimeHub
from .services.reminders import ReminderService
from .services.runtime import AgentRuntime
from .services.tool_access import ToolAccess


def create_app(settings: Settings | None = None, *, agent_factory=None):
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app):
        load_dotenv()
        settings.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        database = Database(settings.database_url)
        database.initialize()
        app.state.database = database
        app.state.settings = settings
        app.state.auth = AuthService(database, settings)
        app.state.conversations = ConversationService(database)
        app.state.attachments = AttachmentService(database, settings.data_dir)
        app.state.realtime = RealtimeHub()
        app.state.elevation = None
        if settings.elevation_socket or settings.elevation_broker:
            if not settings.elevation_origin or not settings.elevation_worker_key:
                raise RuntimeError("提权客户端配置不完整。")
            if sys.platform == "win32":
                from ..elevation.windows import is_admin
                privileged = is_admin()
            else:
                privileged = os.geteuid() == 0
            if privileged:
                raise RuntimeError("Agent 工作进程必须使用普通权限。")
            app.state.elevation = ElevationClient(settings, app.state.realtime)
        app.state.reminders = ReminderService(database, app.state.realtime)
        app.state.tool_access = ToolAccess(database, settings.mcp_servers, app.state.realtime)
        async with AsyncSqliteSaver.from_conn_string(str(settings.data_dir.resolve() / "checkpoints.sqlite3")) as saver:
            await saver.setup()
            runtime = AgentRuntime(
                database, saver, settings, agent_factory, attachments=app.state.attachments,
                realtime=app.state.realtime, reminders=app.state.reminders,
                tool_access=app.state.tool_access, elevation=app.state.elevation,
            )
            runtime.recover()
            app.state.runtime = runtime
            reminder_worker = asyncio.create_task(app.state.reminders.run())
            try:
                yield
            finally:
                reminder_worker.cancel()
                await asyncio.gather(reminder_worker, return_exceptions=True)
                await runtime.shutdown()
                await app.state.tool_access.close()
                if app.state.elevation:
                    await app.state.elevation.close()
        database.engine.dispose()

    app = FastAPI(title="Agent Studio API", version="1.0.0", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # Validation responses must not echo password or message input values.
        return JSONResponse({"detail": [{"loc": item["loc"], "msg": item["msg"], "type": item["type"]} for item in exc.errors()]}, status_code=422)

    @app.middleware("http")
    async def request_guards(request: Request, call_next):
        origin = request.headers.get("origin")
        if request.method in {"POST", "PUT", "PATCH", "DELETE"} and origin:
            expected = str(request.base_url).rstrip("/")
            allowed = {expected}
            if settings.public_origin:
                allowed.add(settings.public_origin.rstrip("/"))
            if origin.rstrip("/") not in allowed:
                return JSONResponse({"detail": "请求来源不受信任。"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        else:
            socket_scheme = "wss" if request.url.scheme == "https" else "ws"
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; media-src 'self' blob:; "
                f"connect-src 'self' {socket_scheme}://{request.url.netloc}; frame-ancestors 'none'; "
                "object-src 'none'; base-uri 'self'"
            )
        return response

    for router in (auth.router, conversations.router, runs.router, system.router, attachments.router, media.router, harness.router, realtime.router, tool_access.router):
        app.include_router(router, prefix="/api")

    @app.get("/{path:path}", include_in_schema=False)
    def frontend(path: str):
        root = settings.frontend_dist.resolve()
        target = (root / path).resolve()
        if path == "api" or path.startswith("api/") or not target.is_relative_to(root):
            raise HTTPException(404)
        if target.is_file():
            return FileResponse(target)
        if "." in target.name or not (root / "index.html").is_file():
            raise HTTPException(404, "前端尚未构建，请运行 npm run build。")
        return FileResponse(root / "index.html")

    return app
