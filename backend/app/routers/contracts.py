"""客户合同与续费台账接口（V1.7 / M11-03）。"""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..core.db import row
from ..core.security import audit, client_ip, current_user, require
from ..services import contract as ct

router = APIRouter(prefix="/api/contracts", tags=["合同续费"])

ROLES = ("admin", "accountant", "sales", "implement")


def _scope(cid: int, user: dict) -> None:
    from ..core.security import can_see_customer
    c = row("SELECT * FROM customers WHERE id=?", (cid,))
    if not c:
        # 管理层才能确认「确实不存在」；其他角色一律按无权处理，避免猜测客户 ID
        if user["role"] in ("admin", "implement"):
            raise HTTPException(400, "客户不存在")
        raise HTTPException(403, "无权访问该客户")
    if not can_see_customer(user, c):
        raise HTTPException(403, "无权访问该客户")


class ContractIn(BaseModel):
    customer_id: int
    ledger_id: int = 0          # 0 = 客户整体；>0 = 挂到该客户的某个账套
    start_date: str = ""
    end_date: str
    amount: float = 0
    service_scope: str = ""
    signed_at: str = ""
    remark: str = ""


class RenewIn(BaseModel):
    ledger_id: int = -1         # -1 = 继承上一版账套
    start_date: str = ""
    end_date: str
    amount: float = 0
    service_scope: str = ""
    signed_at: str = ""
    remark: str = ""


class TerminateIn(BaseModel):
    content: str = ""


@router.get("")
async def list_contracts(customer_id: int = 0, status: str = "", days: int = 0,
                         ledger_id: int = -1, user: dict = Depends(require(*ROLES))):
    if customer_id:
        _scope(customer_id, user)
    elif user["role"] not in ("admin", "implement"):
        raise HTTPException(400, "请指定客户")
    if ledger_id > 0:
        led = row("SELECT customer_id FROM ledgers WHERE id=?", (ledger_id,))
        if not led:
            raise HTTPException(400, "账套不存在")
        _scope(led["customer_id"], user)
    r = ct.list_contracts(customer_id, status, days, ledger_id)
    from ..core.security import mask_item
    r["items"] = [mask_item(user, x, amounts=("amount",)) for x in r["items"]]
    r["masked"] = any(x.get("masked_fields") for x in r["items"])
    return r


@router.get("/summary")
async def summary(ledger_id: int = -1, user: dict = Depends(require(*ROLES))):
    if ledger_id > 0:
        led = row("SELECT customer_id FROM ledgers WHERE id=?", (ledger_id,))
        if not led:
            raise HTTPException(400, "账套不存在")
        _scope(led["customer_id"], user)
    return ct.summary(ledger_id)


@router.get("/expiring")
async def expiring(days: int = 60, user: dict = Depends(require(*ROLES))):
    items = ct.expiring(days)
    return {"items": items, "count": len(items), "days": days}


@router.get("/{cid}")
async def detail(cid: int, user: dict = Depends(require(*ROLES))):
    try:
        c = ct.get(cid)
    except LookupError as e:
        raise HTTPException(404, str(e))
    _scope(c["customer_id"], user)
    return c


@router.post("")
async def create(body: ContractIn, request: Request, user: dict = Depends(require(*ROLES))):
    _scope(body.customer_id, user)
    try:
        r = ct.create(body.customer_id, body.model_dump())
    except (ValueError, LookupError) as e:
        raise HTTPException(400, str(e))
    audit(user, "新建合同", "contract", r["id"], f"客户 {body.customer_id} v{r['version']}",
          ip=client_ip(request))
    return r


@router.post("/{cid}/renew")
async def renew(cid: int, body: RenewIn, request: Request, user: dict = Depends(require(*ROLES))):
    try:
        c = ct.get(cid)
    except LookupError as e:
        raise HTTPException(404, str(e))
    _scope(c["customer_id"], user)
    if c["status"] == "已续签":
        raise HTTPException(400, "该合同已续签过，请对最新一版操作")
    try:
        r = ct.renew(cid, body.model_dump(), user["id"])
    except (ValueError, LookupError) as e:
        raise HTTPException(400, str(e))
    audit(user, "合同续签", "contract", cid,
          f"v{r['from_version']} → v{r['version']} 至 {r['end_date']}", ip=client_ip(request))
    return r


@router.post("/{cid}/terminate")
async def terminate(cid: int, body: TerminateIn, request: Request,
                    user: dict = Depends(require(*ROLES))):
    try:
        c = ct.get(cid)
    except LookupError as e:
        raise HTTPException(404, str(e))
    _scope(c["customer_id"], user)
    r = ct.terminate(cid, body.content, user["id"])
    audit(user, "合同终止", "contract", cid, body.content, ip=client_ip(request))
    return r


@router.get("/remind/logs")
async def remind_logs(limit: int = 50, user: dict = Depends(require(*ROLES))):
    from ..services.contract import remind_logs as _logs
    return {"items": _logs(limit)}


@router.post("/remind")
async def remind(days: int = 30, prefer: str = "", force: bool = False,
                 request: Request = None, user: dict = Depends(require(*ROLES))):
    r = ct.remind(days, prefer, force)
    audit(user, "推送合同续费提醒", "contract", 0, f"{days} 天 {r.get('status')}",
          ip=client_ip(request) if request else "")
    return r
