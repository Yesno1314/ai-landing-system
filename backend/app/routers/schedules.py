"""定时批量作业接口（V1.8 / M12-04）。"""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..core.security import audit, client_ip, require
from ..services import scheduler as sc

router = APIRouter(prefix="/api/schedules", tags=["定时作业"])

ROLES = ("admin", "implement")


class SchIn(BaseModel):
    name: str
    action: str
    period_mode: str = "上月"
    period: str = ""
    scope: str = "全部"
    force: bool = False
    run_day: int = 1
    enabled: bool = True


class PatchIn(BaseModel):
    name: str | None = None
    action: str | None = None
    period_mode: str | None = None
    period: str | None = None
    scope: str | None = None
    force: bool | None = None
    run_day: int | None = None
    enabled: bool | None = None


@router.get("")
async def list_all(user: dict = Depends(require(*ROLES))):
    return {"items": sc.list_schedules()}


@router.post("")
async def create(body: SchIn, request: Request, user: dict = Depends(require(*ROLES))):
    try:
        sid = sc.create(body.model_dump())
    except ValueError as e:
        raise HTTPException(400, str(e))
    audit(user, "新增定时作业", "schedules", sid, body.name, ip=client_ip(request))
    return {"id": sid}


@router.patch("/{sid}")
async def patch(sid: int, body: PatchIn, request: Request, user: dict = Depends(require(*ROLES))):
    try:
        r = sc.update(sid, {k: v for k, v in body.model_dump().items() if v is not None})
    except (ValueError, LookupError) as e:
        raise HTTPException(400, str(e))
    audit(user, "修改定时作业", "schedules", sid, "", ip=client_ip(request))
    return r


@router.post("/{sid}/run-now")
async def run_now(sid: int, request: Request, user: dict = Depends(require(*ROLES))):
    from ..core.db import row
    s = row("SELECT * FROM schedules WHERE id=?", (sid,))
    if not s:
        raise HTTPException(404, "规则不存在")
    period = sc.period_of(s)
    if not period:
        raise HTTPException(400, "规则没有可用期间")
    if not sc.claim(s["id"], period, tag="manual"):
        raise HTTPException(409, "这条规则正在被另一个请求执行，请稍后再试")
    try:
        r = sc.run_one(s, user["id"], manual=True)
    except ValueError as e:
        sc.release(s["id"], period, tag="manual")
        raise HTTPException(400, str(e))
    finally:
        sc.release(s["id"], period, tag="manual")   # 人工执行不占名额，只在执行期间互斥
    audit(user, "手动执行定时作业", "schedules", sid, r["detail"], ip=client_ip(request))
    return r


@router.get("/claims")
async def list_claims(sid: int = 0, user: dict = Depends(require(*ROLES))):
    """执行权占位记录：排查「为什么没跑」时看这里。"""
    return {"items": sc.claims(sid)}


@router.post("/tick")
async def tick(request: Request, user: dict = Depends(require(*ROLES))):
    r = sc.tick(user["id"])
    audit(user, "手动触发调度", "schedules", 0, r["summary"], ip=client_ip(request))
    return r


@router.delete("/{sid}")
async def remove(sid: int, request: Request, user: dict = Depends(require(*ROLES))):
    sc.delete(sid)
    audit(user, "删除定时作业", "schedules", sid, "", ip=client_ip(request))
    return {"ok": True}
