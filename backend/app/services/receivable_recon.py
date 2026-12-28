"""应收按发票重算（V1.9 / M13-03）。

为什么做：应收台账原来是手工录的，跟发票、收款两本账各自长各自的，
到月底「应收余额」对不上发票+回款，会计只能一行行核。
这里把**销项发票**当唯一事实：应收 = 销项发票合计 − 已收款合计，
收款按发票日期先进先出冲抵，一张票一行，差的每一分钱都能指到哪张票上。

安全边界：
- 默认只出预览（不动库），页面看到差异清单再点「应用」；
- 应用前把原应收行导成 CSV 备份到 exports/，返回备份文件名，可回滚；
- 只动该客户的 receivables，不碰发票与流水；进项发票不纳入（那是应付）。
"""
import csv
import datetime as dt
from pathlib import Path

from ..core.config import EXPORT_DIR
from ..core.db import execute, now, row, rows

AUTO_TAG = "按发票重算"


def _num(v) -> float:
    return round(float(v or 0), 2)


def preview(customer_id: int) -> dict:
    c = row("SELECT id,name FROM customers WHERE id=?", (customer_id,))
    if not c:
        raise LookupError("客户不存在")
    invs = rows("SELECT * FROM invoices WHERE customer_id=? AND type='销项' "
                "ORDER BY COALESCE(invoice_date,''), id", (customer_id,))
    pays = rows("SELECT * FROM transactions WHERE customer_id=? AND direction='收入' "
                "ORDER BY COALESCE(trade_date,''), id", (customer_id,))
    ars = rows("SELECT * FROM receivables WHERE customer_id=?", (customer_id,))

    inv_total = _num(sum(_num(i["amount"]) for i in invs))
    pay_total = _num(sum(_num(p["amount"]) for p in pays))
    target_open = _num(inv_total - pay_total)
    cur_open = _num(sum(_num(a["amount"]) - _num(a["received_amount"]) for a in ars))

    # FIFO：按发票日期顺序把收款分配到发票上
    left = pay_total
    plan, warn = [], []
    for i in invs:
        amt = _num(i["amount"])
        got = _num(min(left, amt)) if amt > 0 else 0.0
        left = _num(left - got)
        open_amt = _num(amt - got)
        if amt <= 0:
            warn.append(f"{i['invoice_no'] or '无票号'} 金额 {amt}（红冲或异常），按 0 处理并请人工核对")
        plan.append({
            "invoice_id": i["id"], "invoice_no": i["invoice_no"] or "",
            "invoice_date": i["invoice_date"] or "", "period": i["period"] or "",
            "amount": amt, "received": got, "open": open_amt,
            "due_date": (dt.date.fromisoformat(i["invoice_date"][:10]) +
                         dt.timedelta(days=30)).isoformat() if i["invoice_date"] else "",
        })
    if left > 0:
        warn.append(f"收款合计比开票合计多 {_num(left):,.2f}，差额属预收，不挂应收")
    if not invs:
        warn.append("该客户没有销项发票，重算后应收会变成 0，请先确认发票已导入")
    if ars:
        ratios = [(_num(a["amount"]) - _num(a["received_amount"])) / _num(a["amount"])
                  for a in ars if _num(a["amount"]) > 0]
        if ratios and min(ratios) < -0.001:
            warn.append("现有应收里存在「已收大于应收」的行，重算会把它纠正为 0")

    return {"customer_id": customer_id, "customer": c["name"],
            "invoices": len(invs), "inv_total": inv_total,
            "payments": len(pays), "pay_total": pay_total,
            "target_open": target_open, "current_open": cur_open,
            "diff": _num(cur_open - target_open),
            "current_rows": len(ars), "plan": plan, "warnings": warn,
            "plan_open": _num(sum(x["open"] for x in plan))}


def _backup(customer_id: int, ars: list[dict]) -> str:
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    ts = dt.datetime.now().strftime("%Y%m%d%H%M%S")
    path = Path(EXPORT_DIR) / f"应收重算备份_{customer_id}_{ts}.csv"
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "counterparty", "period", "due_date", "amount",
                    "received_amount", "created_at"])
        for a in ars:
            w.writerow([a["id"], a["counterparty"] or "", a["period"] or "",
                        a["due_date"] or "", a["amount"], a["received_amount"],
                        a["created_at"] or ""])
    return path.name


def apply(customer_id: int, user_id: int | None = None) -> dict:
    d = preview(customer_id)
    ars = rows("SELECT * FROM receivables WHERE customer_id=?", (customer_id,))
    backup = _backup(customer_id, ars) if ars else ""
    execute("DELETE FROM receivables WHERE customer_id=?", (customer_id,))
    t = now()
    n = 0
    for x in d["plan"]:
        if x["amount"] == 0 and x["open"] == 0:
            continue
        execute("INSERT INTO receivables(customer_id,period,due_date,amount,received_amount,"
                "counterparty,created_at) VALUES(?,?,?,?,?,?,?)",
                (customer_id, x["period"] or (x["invoice_date"] or "")[:7], x["due_date"],
                 x["amount"], x["received"], AUTO_TAG, t))
        n += 1
    return {"ok": True, "rows": n, "open": d["plan_open"], "backup": backup,
            "before_open": d["current_open"], "diff": d["diff"], "warnings": d["warnings"]}


def overview() -> list[dict]:
    """全部客户一张差异总表：谁对不上、差多少。"""
    out = []
    for c in rows("SELECT id,name FROM customers ORDER BY id"):
        try:
            d = preview(c["id"])
        except LookupError:
            continue
        out.append({"customer_id": c["id"], "customer": c["name"],
                    "inv_total": d["inv_total"], "pay_total": d["pay_total"],
                    "target_open": d["target_open"], "current_open": d["current_open"],
                    "diff": d["diff"], "rows": d["current_rows"],
                    "warnings": len(d["warnings"])})
    return out
