from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..core.db import execute, get_db, row
from ..core.security import (audit, check_owner, client_ip, current_user, hash_password,
                             make_token, require, verify_password)

router = APIRouter(prefix="/api/auth", tags=["认证"])


class LoginIn(BaseModel):
    username: str
    password: str


class PwdIn(BaseModel):
    old_password: str
    new_password: str


@router.post("/login")
async def login(body: LoginIn, request: Request):
    with get_db() as db:
        r = db.execute("SELECT * FROM users WHERE username=?", (body.username.strip(),)).fetchone()
    if not r or not verify_password(body.password, r["password_hash"]):
        audit(None, "登录失败", "user", body.username, "用户名或密码错误", client_ip(request))
        raise HTTPException(401, "用户名或密码错误")
    if r["status"] != "在职":
        raise HTTPException(403, "账号已停用，请联系管理员")
    user = {"id": r["id"], "name": r["name"], "role": r["role"], "username": r["username"]}
    audit(user, "登录", "user", r["id"], "登录成功", client_ip(request))
    return {"token": make_token(dict(r)),
            "user": {"id": r["id"], "username": r["username"], "name": r["name"],
                     "role": r["role"], "phone": r["phone"], "email": r["email"]}}


@router.get("/me")
async def me(user: dict = Depends(current_user)):
    return user


@router.post("/logout")
async def logout(request: Request, user: dict = Depends(current_user)):
    audit(user, "登出", "user", user["id"], "", client_ip(request))
    return {"ok": True}


@router.post("/password")
async def change_password(body: PwdIn, request: Request, user: dict = Depends(current_user)):
    u = row("SELECT * FROM users WHERE id=?", (user["id"],))
    if not verify_password(body.old_password, u["password_hash"]):
        raise HTTPException(400, "原密码不正确")
    if len(body.new_password) < 6:
        raise HTTPException(400, "新密码至少 6 位")
    execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(body.new_password), user["id"]))
    audit(user, "修改密码", "user", user["id"], "", client_ip(request))
    return {"ok": True}
