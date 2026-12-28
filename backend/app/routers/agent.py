"""数字员工会话接口（V1.5 / M9-03）。"""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..core.db import execute
from ..core.security import audit, client_ip, current_user
from ..services import agent_chat

router = APIRouter(prefix="/api/agent", tags=["数字员工"])


class AskIn(BaseModel):
    question: str
    session_id: int | None = None


class RenameIn(BaseModel):
    title: str


def _admin(u: dict) -> bool:
    return u.get("role") == "admin"


@router.get("/sessions")
async def sessions(user: dict = Depends(current_user)):
    return {"items": agent_chat.list_sessions(user["id"])}


@router.post("/sessions")
async def create_session(user: dict = Depends(current_user)):
    sid = agent_chat._new_session(user["id"], "新会话")
    return {"id": sid}


@router.get("/sessions/{sid}")
async def session_detail(sid: int, user: dict = Depends(current_user)):
    try:
        s = agent_chat._own(sid, user["id"], _admin(user))
        return {"session": s, "messages": agent_chat.list_messages(sid, user["id"], _admin(user))}
    except PermissionError as e:
        raise HTTPException(403, str(e))


@router.patch("/sessions/{sid}")
async def session_rename(sid: int, body: RenameIn, user: dict = Depends(current_user)):
    try:
        agent_chat.rename(sid, body.title, user["id"], _admin(user))
        return {"ok": True}
    except (PermissionError, ValueError) as e:
        raise HTTPException(403 if isinstance(e, PermissionError) else 400, str(e))


@router.delete("/sessions/{sid}")
async def session_delete(sid: int, request: Request, user: dict = Depends(current_user)):
    try:
        agent_chat.remove(sid, user["id"], _admin(user))
    except PermissionError as e:
        raise HTTPException(403, str(e))
    audit(user, "删除会话", "agent_session", sid, ip=client_ip(request))
    return {"ok": True}


@router.post("/ask")
async def ask(body: AskIn, request: Request, user: dict = Depends(current_user)):
    try:
        r = agent_chat.ask(body.session_id, body.question, user["id"], user["role"], _admin(user))
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not body.session_id:                      # 新会话首问才记审计，避免每句都刷
        audit(user, "发起数字员工会话", "agent_session", r["session_id"], ip=client_ip(request))
    return r
