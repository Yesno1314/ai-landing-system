from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..core.db import execute, now, row, rows
from ..core.security import ROLE_NAMES, audit, client_ip, current_user, hash_password, require

router = APIRouter(prefix="/api/users", tags=["用户与权限"])


class UserIn(BaseModel):
    username: str
    password: str
    name: str
    role: str
    phone: str = ""
    email: str = ""


class UserPatch(BaseModel):
    name: str | None = None
    role: str | None = None
    phone: str | None = None
    email: str | None = None
    status: str | None = None
    password: str | None = None


@router.get("")
async def list_users(user: dict = Depends(current_user)):
    if user["role"] not in ("admin", "implement"):
        return [{"id": user["id"], "name": user["name"], "role": user["role"],
                 "role_name": user["role_name"]}]
    data = rows("SELECT u.id,u.username,u.name,u.role,u.phone,u.email,u.status,u.created_at,"
                "u.department_id,COALESCE(u.scope,'self') scope,d.name department_name,"
                "COALESCE(u.max_amount,0) max_amount,COALESCE(u.hidden_fields,'') hidden_fields "
                "FROM users u LEFT JOIN departments d ON d.id=u.department_id ORDER BY u.id")
    for d in data:
        d["role_name"] = ROLE_NAMES.get(d["role"], d["role"])
        d["scope_name"] = {"self": "仅本人负责", "dept": "本部门共享", "tree": "本部门及下级",
                           "all": "全部客户"}.get(d["scope"], d["scope"])
        d["customer_count"] = row("SELECT COUNT(*) c FROM customers WHERE accountant_id=?",
                                  (d["id"],))["c"]
        d["lead_count"] = row("SELECT COUNT(*) c FROM leads WHERE owner_id=?", (d["id"],))["c"]
    return data


@router.get("/options")
async def user_options(user: dict = Depends(current_user)):
    """交接、指派用的在职人员简表（只暴露 id/姓名/角色，避免越权泄露联系方式）。"""
    data = rows("SELECT id,name,role FROM users WHERE status='在职' ORDER BY role,id")
    return [{"id": d["id"], "name": d["name"], "role": d["role"],
             "role_name": ROLE_NAMES.get(d["role"], d["role"])} for d in data]


@router.get("/roles")
async def roles(user: dict = Depends(current_user)):
    return [{"value": k, "label": v} for k, v in ROLE_NAMES.items()]


@router.post("")
async def create_user(body: UserIn, request: Request, user: dict = Depends(require("admin"))):
    if row("SELECT id FROM users WHERE username=?", (body.username,)):
        raise HTTPException(400, "用户名已存在")
    if body.role not in ROLE_NAMES:
        raise HTTPException(400, "角色不合法")
    if len(body.password) < 6:
        raise HTTPException(400, "密码至少 6 位")
    uid = execute("INSERT INTO users(username,password_hash,name,role,phone,email,created_at) "
                  "VALUES(?,?,?,?,?,?,?)",
                  (body.username, hash_password(body.password), body.name, body.role,
                   body.phone, body.email, now()))
    audit(user, "新增用户", "user", uid, f"{body.name}/{body.role}", client_ip(request))
    return {"id": uid}


@router.patch("/{uid}")
async def patch_user(uid: int, body: UserPatch, request: Request,
                     user: dict = Depends(require("admin"))):
    target = row("SELECT * FROM users WHERE id=?", (uid,))
    if not target:
        raise HTTPException(404, "用户不存在")
    if uid == user["id"] and body.status and body.status != "在职":
        raise HTTPException(400, "不能停用自己的账号")
    sets, args, changes = [], [], []
    for f in ("name", "role", "phone", "email", "status"):
        v = getattr(body, f)
        if v is not None:
            if f == "role" and v not in ROLE_NAMES:
                raise HTTPException(400, "角色不合法")
            sets.append(f"{f}=?")
            args.append(v)
            changes.append(f"{f}={v}")
    if body.password:
        if len(body.password) < 6:
            raise HTTPException(400, "密码至少 6 位")
        sets.append("password_hash=?")
        args.append(hash_password(body.password))
        changes.append("password=***")
    if not sets:
        raise HTTPException(400, "没有需要修改的字段")
    args.append(uid)
    execute(f"UPDATE users SET {','.join(sets)} WHERE id=?", args)
    audit(user, "修改用户", "user", uid, "；".join(changes), client_ip(request))
    return {"ok": True}
