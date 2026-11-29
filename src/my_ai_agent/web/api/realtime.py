"""Authenticated notifications API and a read-only WebSocket for live updates."""

import asyncio
from contextlib import suppress

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect

from ..dependencies import authenticated, authorized_write
from ..security import COOKIE_NAME

router = APIRouter(tags=["realtime"])


@router.websocket("/events")
async def events(socket: WebSocket):
    origin = socket.headers.get("origin", "").rstrip("/")
    scheme = "https" if socket.url.scheme == "wss" else "http"
    allowed = {f"{scheme}://{socket.url.netloc}"}
    settings = socket.app.state.settings
    if settings.public_origin:
        allowed.add(settings.public_origin.rstrip("/"))
    if origin not in allowed:
        await socket.close(4403)
        return
    auth = socket.app.state.auth
    token = socket.cookies.get(COOKIE_NAME)
    try:
        context = await asyncio.to_thread(auth.authenticate, token)
    except HTTPException:
        await socket.close(4401)
        return

    hub = socket.app.state.realtime
    subscriber = hub.connect(context.user_id, context.session_hash)
    receiver = None
    pending = None
    loop = asyncio.get_running_loop()
    heartbeat = loop.time() + 20
    try:
        await socket.accept()
        await socket.send_json({"type": "ready"})
        receiver = asyncio.create_task(socket.receive())
        pending = asyncio.create_task(subscriber.queue.get())
        while True:
            done, _ = await asyncio.wait(
                (receiver, pending), timeout=max(0, heartbeat - loop.time()), return_when=asyncio.FIRST_COMPLETED,
            )
            if receiver in done:
                if receiver.result()["type"] != "websocket.disconnect":
                    await socket.close(4400)
                break
            if loop.time() >= heartbeat:
                try:
                    await asyncio.to_thread(auth.authenticate, token)
                except HTTPException:
                    await socket.close(4401)
                    break
                await socket.send_json({"type": "ping"})
                heartbeat = loop.time() + 20
            if pending in done:
                event = pending.result()
                if event is None:
                    await socket.close(subscriber.close_code)
                    break
                await socket.send_json(event)
                pending = asyncio.create_task(subscriber.queue.get())
    except (WebSocketDisconnect, OSError, asyncio.CancelledError):
        pass
    finally:
        hub.disconnect(context.user_id, subscriber)
        tasks = [task for task in (receiver, pending) if task]
        for task in tasks:
            task.cancel()
        with suppress(asyncio.CancelledError):
            await asyncio.gather(*tasks, return_exceptions=True)


@router.get("/notifications")
def notifications(request: Request, context=Depends(authenticated)):
    return request.app.state.reminders.notifications(context.user_id)


async def change_notifications(request, user_id, *, clear, item_id=None):
    service = request.app.state.reminders
    async with service.delivery_lock:
        changed = await asyncio.to_thread(service.update_notifications, user_id, clear=clear, item_id=item_id)
        if changed:
            request.app.state.realtime.publish(user_id, {
                "type": "notifications.changed", "action": "clear" if clear else "read", "notification_id": item_id,
            })
    return {"ok": True}


@router.post("/notifications/read")
async def read_notifications(request: Request, context=Depends(authorized_write)):
    return await change_notifications(request, context.user_id, clear=False)


@router.delete("/notifications")
async def clear_notifications(request: Request, context=Depends(authorized_write)):
    return await change_notifications(request, context.user_id, clear=True)


@router.delete("/notifications/{item_id}")
async def clear_notification(item_id: str, request: Request, context=Depends(authorized_write)):
    return await change_notifications(request, context.user_id, clear=True, item_id=item_id)
