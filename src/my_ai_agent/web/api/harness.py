"""Authenticated communication between the user and model-facing tools."""

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from typing import Literal

from ...Tools.terminal_tools import human_terminal_owner
from ..dependencies import authenticated, authorized_write

router = APIRouter(prefix="/conversations", tags=["harness"])


class Answer(BaseModel):
    answer: str = Field(min_length=1, max_length=8000)


class OpenTerminal(BaseModel):
    shell: Literal["bash", "pwsh"]
    workdir: str = Field(default=".", max_length=1024)


class TerminalInput(BaseModel):
    text: str = Field(min_length=1, max_length=16000)


def harness_for(request, context, conversation_id):
    state = request.app.state
    with state.database.session() as session:
        state.conversations.owned(session, context.user_id, conversation_id)
    if state.runtime.harness is None:
        raise HTTPException(404, "工具扩展未启用。")
    return state.runtime.harness, f"{context.user_id}:{conversation_id}"


@router.get("/{conversation_id}/questions")
def questions(conversation_id: str, request: Request, context=Depends(authenticated)):
    harness, key = harness_for(request, context, conversation_id)
    return harness.questions.list(key)


@router.post("/{conversation_id}/questions/{question_id}")
def answer(conversation_id: str, question_id: str, payload: Answer, request: Request, context=Depends(authorized_write)):
    harness, key = harness_for(request, context, conversation_id)
    try:
        saved = harness.questions.answer(key, question_id, payload.answer)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    if not saved:
        raise HTTPException(404, "问题已回答或超时。")
    return {"ok": True}


@router.get("/{conversation_id}/deliverables/{item_id}")
def deliverable(conversation_id: str, item_id: str, request: Request, context=Depends(authenticated)):
    harness, key = harness_for(request, context, conversation_id)
    item = harness.downloads.get(key, item_id)
    if item is None or not item[0].is_file():
        raise HTTPException(404, "交付文件不存在。")
    return FileResponse(item[0], filename=item[1], media_type="application/octet-stream")


@router.get("/{conversation_id}/terminals")
def terminal_list(conversation_id: str, request: Request, context=Depends(authenticated)):
    harness, key = harness_for(request, context, conversation_id)
    return harness.terminals.list(human_terminal_owner(key))


@router.post("/{conversation_id}/terminals", status_code=201)
def terminal_open(conversation_id: str, payload: OpenTerminal, request: Request, context=Depends(authorized_write)):
    harness, key = harness_for(request, context, conversation_id)
    try:
        return harness.terminals.open(human_terminal_owner(key), payload.shell, payload.workdir).snapshot()
    except (ValueError, OSError) as error:
        raise HTTPException(422, str(error)) from error


def owned_terminal(harness, key, terminal_id):
    try:
        return harness.terminals.get(human_terminal_owner(key), terminal_id)
    except ValueError as error:
        raise HTTPException(404, str(error)) from error


@router.get("/{conversation_id}/terminals/{terminal_id}")
def terminal_read(
    conversation_id: str, terminal_id: str, request: Request, offset: int = 0, context=Depends(authenticated),
):
    harness, key = harness_for(request, context, conversation_id)
    try:
        return owned_terminal(harness, key, terminal_id).read(offset, 8000)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.post("/{conversation_id}/terminals/{terminal_id}")
def terminal_send(
    conversation_id: str, terminal_id: str, payload: TerminalInput, request: Request, context=Depends(authorized_write),
):
    harness, key = harness_for(request, context, conversation_id)
    try:
        owned_terminal(harness, key, terminal_id).send(payload.text)
    except (ValueError, OSError) as error:
        raise HTTPException(422, str(error)) from error
    return {"ok": True}


@router.delete("/{conversation_id}/terminals/{terminal_id}")
def terminal_close(conversation_id: str, terminal_id: str, request: Request, context=Depends(authorized_write)):
    harness, key = harness_for(request, context, conversation_id)
    owned_terminal(harness, key, terminal_id)
    harness.terminals.close(human_terminal_owner(key), terminal_id)
    return {"ok": True}
