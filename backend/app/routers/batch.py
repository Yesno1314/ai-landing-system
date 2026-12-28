"""批量作业中心接口（V1.7 / M11-04）。"""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..core.db import rows
from ..core.security import audit, client_ip, require
from ..services import batch as bt

router = APIRouter(prefix="/api/batch", tags=["批量作业"])

ROLES = ("admin", "accountant", "implement")


class RunIn(BaseModel):
    action: str
    period: str
    customer_ids: list[int] = []
    scope: str = "全部"          # 全部 / 服务中
    force: bool = False


@router.get("/actions")
async def actions(user: dict = Depends(require(*ROLES))):
    return {"actions": list(bt.ACTIONS),
            "note": "对账单/凭证按所选月份单月生成；月报同理。逐户返回成功/跳过/失败。"}


@router.post("/run")
async def run(body: RunIn, request: Request, user: dict = Depends(require(*ROLES))):
    if user["role"] == "accountant" and body.customer_ids:
        mine = {x["id"] for x in rows(
            "SELECT id FROM customers WHERE accountant_id=? OR sales_id=?", (user["id"], user["id"]))}
        bad = [c for c in body.customer_ids if c not in mine]
        if bad:
            raise HTTPException(403, f"无权操作客户 {bad}")
    if user["role"] == "accountant" and not body.customer_ids:
        body.customer_ids = [x["id"] for x in rows(
            "SELECT id FROM customers WHERE accountant_id=? OR sales_id=?", (user["id"], user["id"]))]
    try:
        r = bt.run(body.action, body.period, body.customer_ids or None, body.scope,
                   body.force, user["id"])
    except ValueError as e:
        raise HTTPException(400, str(e))
    audit(user, "批量作业", "batch", 0, r["summary"], ip=client_ip(request))
    return r


@router.get("/logs")
async def logs(action: str = "", limit: int = 100, user: dict = Depends(require(*ROLES))):
    sql = ("SELECT b.*,c.name customer_name,u.name user_name FROM batch_logs b "
           "LEFT JOIN customers c ON c.id=b.customer_id LEFT JOIN users u ON u.id=b.user_id "
           "WHERE 1=1")
    args: list = []
    if action:
        sql += " AND b.action=?"
        args.append(action)
    return {"items": rows(sql + " ORDER BY b.id DESC LIMIT ?", args + [limit])}
