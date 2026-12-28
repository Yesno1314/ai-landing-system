"""客户往来对账单接口（V1.6 / M10-03）。"""
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ..core.db import row
from ..core.security import audit, client_ip, current_user, require
from ..services import statement as st

router = APIRouter(prefix="/api/statements", tags=["往来对账单"])

FIN_ROLES = ("admin", "accountant", "implement")


class BuildIn(BaseModel):
    customer_id: int
    period_from: str
    period_to: str
    ledger_id: int = 0          # 0 = 全部账套汇总；>0 = 指定账套单独出对账单


def _check_customer(cid: int, user: dict) -> None:
    """统一走 can_see_customer：管理层/实施直通，会计/销售含部门共享范围。"""
    from ..core.security import can_see_customer
    c = row("SELECT * FROM customers WHERE id=?", (cid,))
    if not c:
        if user["role"] in ("admin", "implement"):
            raise HTTPException(400, "客户不存在")
        raise HTTPException(403, "无权访问该客户")
    if not can_see_customer(user, c):
        raise HTTPException(403, "无权访问该客户")


def _period(s: str) -> bool:
    return bool(s) and len(s) == 7 and s[4] == "-" and s[:4].isdigit() and s[5:].isdigit()


@router.get("")
async def list_statements(customer_id: int = 0, status: str = "",
                          user: dict = Depends(require(*FIN_ROLES))):
    if customer_id:
        _check_customer(customer_id, user)
    if user["role"] == "accountant" and not customer_id:
        from ..core.db import rows as _rows
        ids = [x["id"] for x in _rows("SELECT id FROM customers WHERE accountant_id=? OR sales_id=?",
                                      (user["id"], user["id"]))]
        items = [x for x in st.list_statements(0, status) if x["customer_id"] in ids]
        return {"items": items}
    return {"items": st.list_statements(customer_id, status)}


@router.post("/build")
async def build(body: BuildIn, request: Request,
                user: dict = Depends(require(*FIN_ROLES))):
    if not _period(body.period_from) or not _period(body.period_to):
        raise HTTPException(400, "期间格式应为 YYYY-MM")
    _check_customer(body.customer_id, user)
    try:
        payload = st.build(body.customer_id, body.period_from, body.period_to, body.ledger_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except LookupError as e:
        raise HTTPException(404, str(e))
    sid = st.save(body.customer_id, body.period_from, body.period_to, payload, user["id"],
                  body.ledger_id)
    audit(user, "生成往来对账单", "statement", sid,
          f"客户 {body.customer_id} {body.period_from}~{body.period_to}"
          f"（{payload.get('ledger', {}).get('name', '全部账套')}）期末应收 {payload['closing']}",
          client_ip(request))
    return {"id": sid, "payload": payload}


@router.get("/{sid}")
async def detail(sid: int, user: dict = Depends(require(*FIN_ROLES))):
    try:
        s = st.detail(sid)
    except LookupError as e:
        raise HTTPException(404, str(e))
    _check_customer(s["customer_id"], user)
    return s


@router.post("/{sid}/publish")
async def publish(sid: int, request: Request,
                  user: dict = Depends(require(*FIN_ROLES))):
    try:
        s = st.detail(sid)
        _check_customer(s["customer_id"], user)
        r = st.publish(sid)
    except LookupError as e:
        raise HTTPException(404, str(e))
    audit(user, "发布对账单到门户", "statement", sid, s["customer_name"], client_ip(request))
    from ..services import outbound
    outbound.emit("statement.published", {"id": sid, "customer_id": s["customer_id"],
                                          "customer_name": s["customer_name"],
                                          "period_from": s["period_from"], "period_to": s["period_to"]})
    return r


@router.post("/{sid}/unpublish")
async def unpublish(sid: int, request: Request,
                    user: dict = Depends(require(*FIN_ROLES))):
    try:
        s = st.detail(sid)
        _check_customer(s["customer_id"], user)
        r = st.unpublish(sid)
    except LookupError as e:
        raise HTTPException(404, str(e))
    audit(user, "撤回对账单", "statement", sid, s["customer_name"], client_ip(request))
    return r


@router.post("/{sid}/delete")
async def delete(sid: int, request: Request, user: dict = Depends(require(*FIN_ROLES))):
    try:
        s = st.detail(sid)
        _check_customer(s["customer_id"], user)
        st.remove(sid)
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    audit(user, "删除对账单", "statement", sid, "", client_ip(request))
    return {"ok": True}


@router.get("/{sid}/export")
async def export(sid: int, fmt: str = "xlsx", user: dict = Depends(require(*FIN_ROLES))):
    try:
        s = st.detail(sid)
    except LookupError as e:
        raise HTTPException(404, str(e))
    _check_customer(s["customer_id"], user)
    name = f"{s['customer_name']}-{s['period_from']}至{s['period_to']}-往来对账单"
    p = st.export_pdf(sid) if fmt == "pdf" else st.export_xlsx(sid)
    audit(user, "导出对账单", "statement", sid, fmt)
    return FileResponse(str(p), filename=f"{name}.{fmt}")
