"""合同电子签接口：管理端发起/作废，公开端免登录签署（靠 token）。"""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..core.db import row
from ..core.security import audit, can_see_customer, client_ip, require
from ..services import esign, esign_ca

router = APIRouter(prefix="/api/esign", tags=["合同电子签"])
PUB = APIRouter(tags=["合同电子签·公开"])   # 路径相对 /api/esign，避免前缀叠加

ROLES = ("admin", "accountant", "sales", "implement")


class ReqIn(BaseModel):
    signer_name: str
    signer_phone: str = ""
    expires_days: int = 7


class SignIn(BaseModel):
    name: str
    phone_tail: str = ""
    agree: bool = False


class RejectIn(BaseModel):
    reason: str = ""


@router.post("/contracts/{cid}/request")
async def request_sign(cid: int, body: ReqIn, request: Request,
                       user: dict = Depends(require(*ROLES))):
    c = row("SELECT * FROM customers WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "客户不存在")
    if not can_see_customer(user, c):
        raise HTTPException(403, "无权操作该客户合同")
    try:
        r = esign.request_sign(cid, body.signer_name, body.signer_phone,
                               body.expires_days, user["id"])
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    audit(user, "发起合同电子签", "contract", cid,
          f"签署人 {body.signer_name}，{'第三方 ' + r.get('provider', '') if r.get('provider', 'none') != 'none' else '内置轻签'}"
          f"，链接 {r.get('sign_url') or r['url']}", ip=client_ip(request))
    return r


@router.get("/contracts/{cid}")
async def list_signs(cid: int, user: dict = Depends(require(*ROLES))):
    c = row("SELECT * FROM customers WHERE id=?", (cid,))
    if not c or not can_see_customer(user, c):
        raise HTTPException(403, "无权查看该客户合同")
    return {"items": esign.list_by_contract(cid)}


@router.post("/{sid}/void")
async def void_sign(sid: int, request: Request, user: dict = Depends(require(*ROLES))):
    try:
        r = esign.void(sid)
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    audit(user, "作废签署链接", "contract_signs", sid, "", ip=client_ip(request))
    return r


@router.get("/ca/status")
async def ca_status(user: dict = Depends(require("admin"))):
    ok, note = esign_ca.ready()
    c = esign_ca.config()
    return {"ready": ok, "note": note, "provider": c["esign.provider"],
            "base_url": c["esign.base_url"], "callback_url": c["esign.callback_url"],
            "secret_set": bool(c["esign.app_secret"]),
            "providers": list(esign_ca.PROVIDERS)}


@router.post("/{sid}/refresh")
async def refresh_sign(sid: int, request: Request, user: dict = Depends(require(*ROLES))):
    try:
        r = esign.refresh(sid)
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    audit(user, "拉取第三方签署状态", "contract_signs", sid, str(r), ip=client_ip(request))
    return r


@PUB.post("/callback")
async def provider_callback(request: Request):
    """第三方 CA 回调：必须验签，验不过 401，不静默吞。"""
    raw = await request.body()
    ts = request.headers.get("x-timestamp", "")
    sig = request.headers.get("x-signature", "")
    if not esign_ca.verify(raw, ts, sig):
        raise HTTPException(401, "回调签名校验失败")
    import json as _json
    try:
        data = _json.loads(raw.decode("utf-8") or "{}")
    except ValueError:
        raise HTTPException(400, "回调体不是合法 JSON")
    task_id = str(data.get("task_id") or data.get("taskId") or "")
    if not task_id:
        raise HTTPException(400, "回调缺少 task_id")
    try:
        r = esign.apply_callback(task_id, data, ip=client_ip(request))
    except LookupError as e:
        raise HTTPException(404, str(e))
    return r


@PUB.get("/public/{token}")
async def public_view(token: str):
    try:
        return esign.public_view(token)
    except LookupError as e:
        raise HTTPException(404, str(e))


@PUB.post("/public/{token}/sign")
async def public_sign(token: str, body: SignIn, request: Request):
    ua = request.headers.get("user-agent", "")
    try:
        r = esign.sign(token, body.name, body.phone_tail, body.agree,
                       ip=client_ip(request), ua=ua)
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    audit(None, "客户在线签署合同", "contract_signs", token[:8], body.name, ip=client_ip(request))
    return r


@PUB.post("/public/{token}/reject")
async def public_reject(token: str, body: RejectIn, request: Request):
    try:
        r = esign.reject(token, body.reason, ip=client_ip(request))
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    audit(None, "客户拒签合同", "contract_signs", token[:8], body.reason, ip=client_ip(request))
    return r


router.include_router(PUB)
