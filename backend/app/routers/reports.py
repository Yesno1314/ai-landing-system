import json

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ..core.db import execute, row, rows
from ..core.security import audit, current_user
from ..services import export as exporter
from ..services.report import build_report, save_report

router = APIRouter(prefix="/api/reports", tags=["经营分析"])


class ReportIn(BaseModel):
    customer_id: int
    kind: str = "月度"
    period: str
    with_ai: bool = True


def _check(cid: int, user: dict):
    c = row("SELECT * FROM customers WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "客户不存在")
    if user["role"] not in ("admin", "implement") and user["id"] not in (c["accountant_id"], c["sales_id"]):
        raise HTTPException(403, "无权查看该客户分析")
    return c


@router.post("/preview")
async def preview(body: ReportIn, user: dict = Depends(current_user)):
    _check(body.customer_id, user)
    if body.kind not in ("月度", "季度", "年度"):
        raise HTTPException(400, "报表类型只支持 月度/季度/年度")
    try:
        return build_report(body.customer_id, body.kind, body.period,
                            with_ai=body.with_ai, user_id=user["id"])
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("")
async def create(body: ReportIn, user: dict = Depends(current_user)):
    _check(body.customer_id, user)
    try:
        payload = build_report(body.customer_id, body.kind, body.period,
                              with_ai=body.with_ai, user_id=user["id"])
    except ValueError as e:
        raise HTTPException(400, str(e))
    rid = save_report(body.customer_id, body.kind, body.period, payload, user["id"])
    audit(user, "生成经营分析", "report", rid, f"{body.kind} {body.period}")
    return {"id": rid, "payload": payload}


@router.get("")
async def list_reports(customer_id: int = 0, user: dict = Depends(current_user)):
    sql = "SELECT r.id,r.customer_id,r.kind,r.period,r.created_at,c.name customer_name " \
          "FROM reports r LEFT JOIN customers c ON c.id=r.customer_id WHERE 1=1"
    args = []
    if customer_id:
        _check(customer_id, user)
        sql += " AND r.customer_id=?"
        args.append(customer_id)
    elif user["role"] not in ("admin", "implement"):
        sql += " AND (c.accountant_id=? OR c.sales_id=?)"
        args += [user["id"], user["id"]]
    return rows(sql + " ORDER BY r.id DESC LIMIT 200", args)


@router.get("/{rid}")
async def get_report(rid: int, user: dict = Depends(current_user)):
    r = row("SELECT * FROM reports WHERE id=?", (rid,))
    if not r:
        raise HTTPException(404, "报告不存在")
    _check(r["customer_id"], user)
    return {"id": r["id"], "kind": r["kind"], "period": r["period"],
            "created_at": r["created_at"], "payload": json.loads(r["payload"])}


@router.post("/{rid}/recalc")
async def recalc(rid: int, user: dict = Depends(current_user)):
    r = row("SELECT * FROM reports WHERE id=?", (rid,))
    if not r:
        raise HTTPException(404, "报告不存在")
    _check(r["customer_id"], user)
    payload = build_report(r["customer_id"], r["kind"], r["period"], with_ai=True, user_id=user["id"])
    execute("UPDATE reports SET payload=?, created_at=datetime('now','localtime') WHERE id=?",
            (json.dumps(payload, ensure_ascii=False), rid))
    audit(user, "重新计算报告", "report", rid, "")
    return {"ok": True, "payload": payload}


@router.get("/{rid}/export")
async def export(rid: int, fmt: str = "xlsx", user: dict = Depends(current_user)):
    r = row("SELECT * FROM reports WHERE id=?", (rid,))
    if not r:
        raise HTTPException(404, "报告不存在")
    _check(r["customer_id"], user)
    payload = json.loads(r["payload"])
    p = exporter.export_xlsx(payload) if fmt == "xlsx" else exporter.export_pdf(payload)
    audit(user, "导出报告", "report", rid, f"{fmt}")
    return FileResponse(str(p), filename=p.name)


@router.delete("/{rid}")
async def delete(rid: int, user: dict = Depends(current_user)):
    r = row("SELECT * FROM reports WHERE id=?", (rid,))
    if not r:
        raise HTTPException(404, "报告不存在")
    _check(r["customer_id"], user)
    execute("DELETE FROM reports WHERE id=?", (rid,))
    audit(user, "删除报告", "report", rid, "")
    return {"ok": True}
