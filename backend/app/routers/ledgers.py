"""多账套：同一客户可以有多套账（默认账套 / 内账 / 外账 / 其他），财务四张表按账套归属。

设计口径（写进口径说明书）：
- 账套挂在客户下面，一个客户至少一个「默认账套」，不能删到没有；
- 单据（发票、流水、应收、凭证）由 ledger_id 归属账套，历史单据在升级时回填默认账套；
- 列表接口 ledger_id=0 表示「全部账套」（默认），传具体 id 只看该账套；
- 删除账套前必须先清空（或转移）该账套下的单据，避免数据变成孤儿。
"""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..core.db import execute, now, row, rows
from ..core.security import audit, client_ip, require

router = APIRouter(prefix="/api/ledgers", tags=["多账套"])
LEDGER_ROLES = ("admin", "accountant", "implement")
TABLES = ("invoices", "transactions", "receivables", "vouchers")


class LedgerIn(BaseModel):
    customer_id: int
    name: str
    kind: str = "其他"
    remark: str = ""


def _check_customer(cid: int, user: dict) -> dict:
    c = row("SELECT * FROM customers WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "客户不存在")
    if user["role"] not in ("admin", "implement") and user["id"] not in (c["accountant_id"], c["sales_id"]):
        raise HTTPException(403, "无权操作该客户账套")
    return c


def default_ledger_id(cid: int) -> int:
    r = row("SELECT id FROM ledgers WHERE customer_id=? ORDER BY id LIMIT 1", (cid,))
    if r:
        return r["id"]
    return execute("INSERT INTO ledgers(customer_id,name,kind,status,created_at) VALUES(?,?,?,?,?)",
                   (cid, "默认账套", "默认账套", "启用", now()))


def counts(lid: int) -> dict:
    out = {}
    for tb in TABLES:
        out[tb] = row(f"SELECT COUNT(*) c FROM {tb} WHERE ledger_id=?", (lid,))["c"]
    return out


@router.get("")
async def list_ledgers(customer_id: int = 0, user: dict = Depends(require(*LEDGER_ROLES))):
    """客户不传就返回「我能看到的」所有账套（客户名一并带上，方便顶部切换器用）。"""
    from .customers import _scope_sql
    scope, args = _scope_sql(user)
    sql = f"SELECT l.*, c.name customer_name FROM ledgers l JOIN customers c ON c.id=l.customer_id WHERE {scope}"
    if customer_id:
        sql += " AND l.customer_id=?"
        args.append(customer_id)
    items = rows(sql + " ORDER BY l.customer_id, l.id", args)
    for it in items:
        it["counts"] = counts(it["id"])
        it["total_docs"] = sum(it["counts"].values())
    return {"items": items}


@router.post("")
async def create_ledger(body: LedgerIn, request: Request,
                        user: dict = Depends(require(*LEDGER_ROLES))):
    name = (body.name or "").strip()
    if not name:
        raise HTTPException(400, "账套名称不能为空")
    c = _check_customer(body.customer_id, user)
    dup = row("SELECT id FROM ledgers WHERE customer_id=? AND name=?", (body.customer_id, name))
    if dup:
        raise HTTPException(400, "该客户下已有同名账套")
    lid = execute("INSERT INTO ledgers(customer_id,name,kind,status,remark,created_at) VALUES(?,?,?,?,?,?)",
                  (body.customer_id, name, body.kind or "其他", "启用", body.remark or "", now()))
    audit(user, "新建账套", "ledgers", lid, f"{c['name']} / {name}（{body.kind}）", ip=client_ip(request))
    return row("SELECT * FROM ledgers WHERE id=?", (lid,))


@router.put("/{lid}")
async def update_ledger(lid: int, body: LedgerIn, request: Request,
                        user: dict = Depends(require(*LEDGER_ROLES))):
    old = row("SELECT * FROM ledgers WHERE id=?", (lid,))
    if not old:
        raise HTTPException(404, "账套不存在")
    _check_customer(old["customer_id"], user)
    name = (body.name or "").strip()
    if not name:
        raise HTTPException(400, "账套名称不能为空")
    dup = row("SELECT id FROM ledgers WHERE customer_id=? AND name=? AND id<>?",
              (old["customer_id"], name, lid))
    if dup:
        raise HTTPException(400, "该客户下已有同名账套")
    is_default = row("SELECT id FROM ledgers WHERE customer_id=? ORDER BY id LIMIT 1",
                     (old["customer_id"],))["id"] == lid
    execute("UPDATE ledgers SET name=?,kind=?,remark=? WHERE id=?",
            (name, body.kind or old["kind"], body.remark or "", lid))
    audit(user, "修改账套", "ledgers", lid,
          f"{old['name']} → {name}" + ("（默认账套改名，历史回填口径不变）" if is_default else ""),
          ip=client_ip(request))
    return row("SELECT * FROM ledgers WHERE id=?", (lid,))


@router.delete("/{lid}")
async def delete_ledger(lid: int, request: Request,
                        user: dict = Depends(require(*LEDGER_ROLES))):
    old = row("SELECT * FROM ledgers WHERE id=?", (lid,))
    if not old:
        raise HTTPException(404, "账套不存在")
    _check_customer(old["customer_id"], user)
    total = sum(counts(lid).values())
    if total:
        raise HTTPException(400, f"该账套下还有 {total} 条单据，不能删除；请先转移或清空")
    left = row("SELECT COUNT(*) c FROM ledgers WHERE customer_id=?", (old["customer_id"],))["c"]
    if left <= 1:
        raise HTTPException(400, "每个客户至少要保留一个账套")
    execute("DELETE FROM ledgers WHERE id=?", (lid,))
    audit(user, "删除空账套", "ledgers", lid, old["name"], ip=client_ip(request))
    return {"ok": True}


@router.get("/{lid}/docs")
async def ledger_docs(lid: int, user: dict = Depends(require(*LEDGER_ROLES))):
    """账套里有什么：四张表各多少条 + 最近 5 条发票，用于切换器旁边的确认提示。"""
    l = row("SELECT * FROM ledgers WHERE id=?", (lid,))
    if not l:
        raise HTTPException(404, "账套不存在")
    _check_customer(l["customer_id"], user)
    return {"ledger": l, "counts": counts(lid),
            "recent_invoices": rows("SELECT id,period,invoice_no,type,amount FROM invoices "
                                    "WHERE ledger_id=? ORDER BY id DESC LIMIT 5", (lid,))}
