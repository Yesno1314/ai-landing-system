from fastapi import APIRouter, Depends

from ..core.db import rows
from ..core.security import require

router = APIRouter(prefix="/api/audit", tags=["审计日志"])


@router.get("")
async def list_logs(action: str = "", entity: str = "", user_id: int = 0,
                    start: str = "", end: str = "", limit: int = 200,
                    user: dict = Depends(require("admin"))):
    sql = "SELECT * FROM audit_logs WHERE 1=1"
    args = []
    if action:
        sql += " AND action LIKE ?"
        args.append(f"%{action}%")
    if entity:
        sql += " AND entity=?"
        args.append(entity)
    if user_id:
        sql += " AND user_id=?"
        args.append(user_id)
    if start:
        sql += " AND created_at >= ?"
        args.append(start)
    if end:
        sql += " AND created_at <= ?"
        args.append(end + " 23:59:59")
    return rows(sql + " ORDER BY id DESC LIMIT ?", args + [min(limit, 1000)])


@router.get("/summary")
async def summary(user: dict = Depends(require("admin"))):
    return {
        "total": rows("SELECT COUNT(*) c FROM audit_logs")[0]["c"],
        "today": rows("SELECT COUNT(*) c FROM audit_logs WHERE date(created_at)=date('now','localtime')")[0]["c"],
        "by_action": rows("SELECT action, COUNT(*) c FROM audit_logs GROUP BY action "
                          "ORDER BY c DESC LIMIT 12"),
        "by_user": rows("SELECT user_name, COUNT(*) c FROM audit_logs GROUP BY user_name "
                        "ORDER BY c DESC LIMIT 8"),
    }
