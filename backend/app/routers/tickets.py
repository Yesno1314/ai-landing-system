"""客户服务工单接口（V1.7 / M11-01）。"""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..core.db import row
from ..core.security import audit, client_ip, current_user, require
from ..services import ticket as tk

router = APIRouter(prefix="/api/tickets", tags=["服务工单"])

ALL_ROLES = ("admin", "accountant", "sales", "implement", "media")
MANAGE = ("admin", "implement")


class NewIn(BaseModel):
    customer_id: int
    title: str
    detail: str = ""
    category: str = "其他"
    priority: str = "普通"
    source: str = "内部"
    contact: str = ""
    assignee_id: int | None = None


class NoteIn(BaseModel):
    content: str = ""
    visible: bool = True


class DoneIn(BaseModel):
    note: str = ""
    need_confirm: bool = True


class ConfirmIn(BaseModel):
    score: int | None = None
    note: str = ""


def _scope(cid: int, user: dict) -> None:
    from ..core.security import can_see_customer
    c = row("SELECT * FROM customers WHERE id=?", (cid,))
    if not c:
        if user["role"] in ("admin", "implement"):
            raise HTTPException(400, "客户不存在")
        raise HTTPException(403, "无权访问该客户")
    if not can_see_customer(user, c):
        raise HTTPException(403, "无权访问该客户")


def _ticket(tid: int, user: dict) -> dict:
    try:
        t = tk.get(tid)
    except LookupError as e:
        raise HTTPException(404, str(e))
    _scope(t["customer_id"], user)
    return t


@router.get("")
async def list_tickets(customer_id: int = 0, status: str = "", mine: bool = False,
                       keyword: str = "", user: dict = Depends(current_user)):
    if customer_id:
        _scope(customer_id, user)
    assignee = user["id"] if mine else 0
    if user["role"] in MANAGE or customer_id:
        d = tk.list_tickets(customer_id, status, assignee, False, keyword)
    else:
        d = tk.list_tickets(customer_id, status, assignee, False, keyword)
        keep = []
        for t in d["items"]:
            c = row("SELECT accountant_id,sales_id FROM customers WHERE id=?",
                    (t["customer_id"],)) or {}
            if user["id"] in (c.get("accountant_id"), c.get("sales_id")):
                keep.append(t)
        d["items"] = keep
        d["overdue"] = len([x for x in keep if x["sla_state"] == "breach"])
    d["summary"] = tk.stats(customer_id)
    return d


@router.post("")
async def create(body: NewIn, request: Request, user: dict = Depends(current_user)):
    _scope(body.customer_id, user)
    try:
        r = tk.create(body.customer_id, body.title, body.detail, body.category, body.priority,
                      body.source, body.contact, user["id"], body.assignee_id)
    except (ValueError, LookupError) as e:
        raise HTTPException(400, str(e))
    audit(user, "新建服务工单", "ticket", r["id"], f"{r['no']} {body.title}",
          ip=client_ip(request))
    from ..services import outbound
    outbound.emit("ticket.created", {"id": r["id"], "no": r.get("no"), "customer_id": body.customer_id,
                                     "title": body.title, "priority": body.priority,
                                     "category": body.category, "source": body.source})
    return r


@router.get("/stats/summary")
async def summary(customer_id: int = 0, user: dict = Depends(current_user)):
    if customer_id:
        _scope(customer_id, user)
    return tk.stats(customer_id)


@router.get("/{tid}")
async def detail(tid: int, user: dict = Depends(current_user)):
    t = _ticket(tid, user)
    if user["role"] not in MANAGE:
        t["logs"] = [x for x in t["logs"] if x["visible_to_customer"] or
                     x["operator_id"] == user["id"] or x["action"] != "内部备注"]
    return t


@router.post("/{tid}/accept")
async def accept(tid: int, request: Request, user: dict = Depends(current_user)):
    _ticket(tid, user)
    try:
        r = tk.accept(tid, user["id"], user["name"])
    except ValueError as e:
        raise HTTPException(400, str(e))
    audit(user, "受理工单", "ticket", tid, "", ip=client_ip(request))
    return r


@router.post("/{tid}/done")
async def done(tid: int, body: DoneIn, request: Request, user: dict = Depends(current_user)):
    _ticket(tid, user)
    try:
        r = tk.done(tid, user["id"], user["name"], body.note, body.need_confirm)
    except ValueError as e:
        raise HTTPException(400, str(e))
    audit(user, "工单处理完成", "ticket", tid, body.note, ip=client_ip(request))
    return r


@router.post("/{tid}/confirm")
async def confirm(tid: int, body: ConfirmIn, request: Request,
                  user: dict = Depends(current_user)):
    _ticket(tid, user)
    try:
        r = tk.confirm(tid, body.score, body.note, user["name"])
    except ValueError as e:
        raise HTTPException(400, str(e))
    audit(user, "确认工单完成", "ticket", tid, f"满意度 {body.score}", ip=client_ip(request))
    return r


@router.post("/{tid}/close")
async def close(tid: int, body: NoteIn, request: Request, user: dict = Depends(current_user)):
    _ticket(tid, user)
    try:
        r = tk.close(tid, user["id"], user["name"], body.content)
    except ValueError as e:
        raise HTTPException(400, str(e))
    audit(user, "关闭工单", "ticket", tid, body.content, ip=client_ip(request))
    return r


@router.post("/{tid}/reopen")
async def reopen(tid: int, body: NoteIn, request: Request, user: dict = Depends(current_user)):
    _ticket(tid, user)
    try:
        r = tk.reopen(tid, user["id"], user["name"], body.content)
    except ValueError as e:
        raise HTTPException(400, str(e))
    audit(user, "重开工单", "ticket", tid, body.content, ip=client_ip(request))
    return r


@router.post("/{tid}/comment")
async def comment(tid: int, body: NoteIn, request: Request,
                  user: dict = Depends(current_user)):
    _ticket(tid, user)
    try:
        r = tk.comment(tid, body.content, user["id"], user["name"], body.visible)
    except ValueError as e:
        raise HTTPException(400, str(e))
    audit(user, "工单沟通", "ticket", tid, body.content[:40], ip=client_ip(request))
    return r
