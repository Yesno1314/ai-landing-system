"""认证、RBAC、审计留痕。"""
import base64
import hashlib
import hmac
import json
import secrets
import time
from fastapi import Depends, HTTPException, Request

from .config import SECRET, TOKEN_TTL_HOURS
from .db import get_db, now

ROLE_NAMES = {
    "admin": "管理层",
    "accountant": "会计",
    "sales": "销售",
    "media": "新媒体",
    "implement": "实施",
}


def hash_password(pw: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(8)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return f"{salt}${dk.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        salt, _ = stored.split("$", 1)
    except ValueError:
        return False
    return hmac.compare_digest(hash_password(pw, salt), stored)


def make_token(user: dict) -> str:
    payload = {"uid": user["id"], "role": user["role"],
               "exp": int(time.time()) + TOKEN_TTL_HOURS * 3600}
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    sig = hmac.new(SECRET.encode(), body.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{body}.{sig}"


def parse_token(token: str) -> dict:
    try:
        body, sig = token.rsplit(".", 1)
    except ValueError:
        raise HTTPException(401, "无效的登录凭证")
    expect = hmac.new(SECRET.encode(), body.encode(), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(sig, expect):
        raise HTTPException(401, "登录凭证校验失败")
    pad = "=" * (-len(body) % 4)
    data = json.loads(base64.urlsafe_b64decode(body + pad))
    if data.get("exp", 0) < time.time():
        raise HTTPException(401, "登录已过期，请重新登录")
    return data


async def current_user(request: Request) -> dict:
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        raise HTTPException(401, "未登录")
    data = parse_token(auth[7:].strip())
    with get_db() as db:
        r = db.execute("SELECT id,username,name,role,phone,email,status,department_id,"
                       "COALESCE(scope,'self') scope,COALESCE(max_amount,0) max_amount,"
                       "COALESCE(hidden_fields,'') hidden_fields FROM users WHERE id=?",
                       (data["uid"],)).fetchone()
    if not r:
        raise HTTPException(401, "用户不存在")
    user = dict(r)
    if user["status"] != "在职":
        raise HTTPException(403, "账号已停用，请联系管理员")
    user["role_name"] = ROLE_NAMES.get(user["role"], user["role"])
    if user.get("department_id"):
        d = db_exec_dept(user["department_id"])
        user["department_name"] = d
    return user


def require(*roles):
    """路由级角色校验依赖。"""
    async def _dep(user: dict = Depends(current_user)) -> dict:
        if roles and user["role"] not in roles:
            raise HTTPException(403, "当前角色无权执行该操作")
        return user
    return _dep


def db_exec_dept(dept_id: int) -> str:
    with get_db() as db:
        r = db.execute("SELECT name FROM departments WHERE id=?", (dept_id,)).fetchone()
    return r["name"] if r else ""


def dept_subtree_ids(dept_id: int) -> list[int]:
    """部门子树（含自己）：path 已回填，按 path 前缀匹配比递归稳。"""
    if not dept_id:
        return []
    with get_db() as db:
        r = db.execute("SELECT path FROM departments WHERE id=?", (dept_id,)).fetchone()
        if not r or not r["path"]:
            return [dept_id]
        base = r["path"]
        ids = [x["id"] for x in db.execute(
            "SELECT id FROM departments WHERE path=? OR path LIKE ?",
            (base, base + "/%")).fetchall()]
    return ids or [dept_id]


def customer_scope_sql(user: dict, alias: str = "") -> tuple[str, list]:
    """V2.0 数据范围：在「角色」之上再按 scope 收窄能看到哪些客户。

    - scope=all：全部客户（管理层、实施默认）
    - scope=dept：本部门名下客户 + 本人负责的客户（部门共享）
    - scope=self（默认）：本人作为会计或销售负责的客户，和历史行为一致
    注意：新媒体角色没有客户数据权限，仍返回 1=0。
    """
    p = f"{alias}." if alias else ""
    role = user["role"]
    if role in ("admin", "implement") or (user.get("scope") or "self") == "all":
        return "1=1", []
    if role not in ("accountant", "sales"):
        return "1=0", []
    if (user.get("scope") or "self") == "dept" and user.get("department_id"):
        return (f"({p}department_id=? OR {p}accountant_id=? OR {p}sales_id=?)",
                [user["department_id"], user["id"], user["id"]])
    if (user.get("scope") or "self") == "tree" and user.get("department_id"):
        ids = dept_subtree_ids(user["department_id"])
        ph = ",".join("?" * len(ids))
        return (f"({p}department_id IN ({ph}) OR {p}accountant_id=? OR {p}sales_id=?)",
                [*ids, user["id"], user["id"]])
    return f"({p}accountant_id=? OR {p}sales_id=?)", [user["id"], user["id"]]


def can_see_customer(user: dict, customer: dict) -> bool:
    """单客户级的同一套判断，供详情/写操作使用。"""
    if not customer:
        return False
    role = user["role"]
    if role in ("admin", "implement") or (user.get("scope") or "self") == "all":
        return True
    if role not in ("accountant", "sales"):
        return False
    if user["id"] in (customer.get("accountant_id"), customer.get("sales_id")):
        return True
    if (user.get("scope") or "self") == "dept" and user.get("department_id"):
        return customer.get("department_id") == user["department_id"]
    if (user.get("scope") or "self") == "tree" and user.get("department_id"):
        return customer.get("department_id") in dept_subtree_ids(user["department_id"])
    return False


def check_owner(user: dict, owner_id: int | None) -> bool:
    """数据范围：管理层/实施可见全部；会计、销售、新媒体仅本人名下。"""
    if user["role"] in ("admin", "implement"):
        return True
    return owner_id == user["id"]


def audit(user: dict | None, action: str, entity: str = "", entity_id="",
          detail: str = "", ip: str = "") -> None:
    with get_db() as db:
        db.execute("INSERT INTO audit_logs(user_id,user_name,action,entity,entity_id,detail,ip,created_at) "
                   "VALUES(?,?,?,?,?,?,?,?)",
                   (user["id"] if user else None, user["name"] if user else "匿名",
                    action, entity, str(entity_id), detail[:1000], ip, now()))


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    return (fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "-"))


# ---------------------------------------------------------------- 字段级 / 金额级权限（V2.3）
MASKABLE = {
    "amount": "金额", "annual_fee": "年费", "gross": "应发工资", "net": "实发工资",
    "tax_no": "税号", "phone": "电话", "bank_account": "银行账号",
    "profit": "毛利", "price": "价格",
}


def limits_of(user: dict) -> dict:
    return {"max_amount": float(user.get("max_amount") or 0),
            "hidden": {x for x in (user.get("hidden_fields") or "").split(",") if x}}


def mask_value(user: dict, key: str, value):
    """金额超上限或字段被隐藏时返回 "***"，否则原值。只对数字金额做阈值判断。"""
    lim = limits_of(user)
    if key in lim["hidden"]:
        return "***"
    if lim["max_amount"] and isinstance(value, (int, float)) and abs(float(value)) > lim["max_amount"]:
        return "***"
    return value


def mask_item(user: dict, item: dict, amounts=(), fields=(), auto: bool = True) -> dict:
    """按用户权限掩码一个响应对象；被掩的键记到 masked_fields，前端可提示「已按权限隐藏」。"""
    if not item:
        return item
    masked = []
    lim = limits_of(user)
    keys = set(amounts) | set(fields)
    if auto:
        keys |= {k for k in item if k in lim["hidden"]}
    for k in list(keys):
        if k not in item:
            continue
        v = mask_value(user, k, item[k])
        if v != item[k] or v == "***":
            if item[k] != "***":
                item[k] = v
                masked.append(k)
    if masked:
        old = item.get("masked_fields") or []
        item["masked_fields"] = sorted(set(old) | set(masked))
    return item
