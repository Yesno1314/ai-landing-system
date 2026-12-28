"""红蓝票自动配对（V1.5）。

背景：红冲发票在系统里是一条负数记录，金额已经自然冲减，账是平的。
会计真正烦的是「这对红蓝票到底配没配到、有没有漏配的红票」——
某张红票没有对应蓝票，往往意味着对方开错了或者我方重复冲了，需要人来查。

这里只做**候选建议**，不自动改账：
1. 同发票号码 → 高置信（红票号码通常与蓝票同号，或带 R/红字前缀）；
2. 同客户 + 金额取反相等 + 同期或相邻期 → 中置信；
3. 其余按「同客户 + 金额取反 + 类型相同 + 90 天内」列为弱候选。

人确认后才写 invoice_offsets.status='已确认' 并给两张票打 offset_id，用于「已配对」视图；
金额、税额、期间一律不动，避免自动改账带来的口径风险。
"""
import datetime as dt

from ..core.db import execute, now, row, rows

# 一条建议的置信度门槛（低于此值不进建议列表，避免噪声淹没真问题）
MIN_SCORE = 0.5


def _norm_no(s: str) -> str:
    """发票号码归一：去空格、去 R/红 前缀，便于红票与蓝票对上号。"""
    s = (s or "").strip().upper().replace(" ", "")
    for pre in ("R", "红字", "红冲", "HZ"):
        if s.startswith(pre) and len(s) > len(pre) + 6:
            s = s[len(pre):]
            break
    return s


def _months_between(a: str, b: str) -> int:
    """两个 YYYY-MM 之间相差几个月（b 晚于 a 为正）。"""
    try:
        ya, ma = int(a[:4]), int(a[5:7])
        yb, mb = int(b[:4]), int(b[5:7])
    except (TypeError, ValueError):
        return 999
    return (yb - ya) * 12 + (mb - ma)


def candidates(customer_id: int) -> list[dict]:
    """算候选对：返回 [{red, blue, score, reason, amount}]，按分数降序。

    red = 负数金额那条（红冲票），blue = 正数金额那条（被冲的蓝票）。
    已被确认配对（offset_id 非空）的票不再参与。
    """
    inv = rows("SELECT id,period,invoice_no,invoice_date,type,category,amount,tax_amount,offset_id "
               "FROM invoices WHERE customer_id=? AND offset_id IS NULL ORDER BY period, id",
               (customer_id,))
    neg = [i for i in inv if (i["amount"] or 0) < 0]
    pos = [i for i in inv if (i["amount"] or 0) > 0]
    out: list[dict] = []
    used_blue: set[int] = set()
    for r in neg:
        best = None
        for b in pos:
            if b["id"] in used_blue:
                continue
            if b["type"] != r["type"]:
                continue
            score, reason = 0.0, ""
            no_r, no_b = _norm_no(r["invoice_no"]), _norm_no(b["invoice_no"])
            same_no = bool(no_r) and no_r == no_b
            same_amt = abs(abs(r["amount"]) - abs(b["amount"])) < 0.01
            gap = abs(_months_between(b["period"], r["period"]))
            if same_no and same_amt:
                score, reason = 0.98, "同发票号码 + 金额取反一致"
            elif same_no:
                score, reason = 0.9, "同发票号码（金额有差异，请核对）"
            elif same_amt and gap == 0:
                score, reason = 0.85, "同客户同期 + 金额取反一致"
            elif same_amt and gap <= 1:
                score, reason = 0.72, f"金额取反一致，跨 {gap} 个月"
            elif same_amt and gap <= 3:
                score, reason = 0.6, f"金额取反一致，跨 {gap} 个月（较远，需确认）"
            if score > (best or {}).get("score", 0):
                best = {"red": r, "blue": b, "score": score, "reason": reason}
        if best and best["score"] >= MIN_SCORE:
            used_blue.add(best["blue"]["id"])
            out.append(best)
    out.sort(key=lambda x: -x["score"])
    return out


def scan(customer_id: int, user: dict | None = None) -> dict:
    """把候选写成「建议」记录（幂等：同一对票已存在建议就不重复插）。"""
    cands = candidates(customer_id)
    created, existed = 0, 0
    for c in cands:
        rid, bid = c["red"]["id"], c["blue"]["id"]
        dup = row("SELECT id FROM invoice_offsets WHERE red_invoice_id=? AND blue_invoice_id=? "
                  "AND status<>'已忽略'", (rid, bid))
        if dup:
            existed += 1
            continue
        execute("INSERT INTO invoice_offsets(customer_id,red_invoice_id,blue_invoice_id,amount,score,"
                "reason,status,created_by,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (customer_id, rid, bid, round(abs(c["red"]["amount"]), 2), c["score"], c["reason"],
                 "建议", (user or {}).get("id"), now()))
        created += 1
    unpaired = len([c for c in candidates(customer_id)]) - created
    return {"candidates": len(cands), "created": created, "existed": existed,
            "unmatched_red": max(0, unpaired)}


def list_offsets(customer_id: int, status: str = "") -> list[dict]:
    sql = ("SELECT o.*, r.invoice_no red_no, r.invoice_date red_date, r.period red_period, "
           "b.invoice_no blue_no, b.invoice_date blue_date, b.period blue_period, "
           "r.type inv_type, r.category category "
           "FROM invoice_offsets o "
           "LEFT JOIN invoices r ON r.id=o.red_invoice_id "
           "LEFT JOIN invoices b ON b.id=o.blue_invoice_id WHERE o.customer_id=?")
    args: list = [customer_id]
    if status:
        sql += " AND o.status=?"
        args.append(status)
    sql += " ORDER BY CASE o.status WHEN '建议' THEN 0 WHEN '已确认' THEN 1 ELSE 2 END, o.score DESC, o.id DESC"
    return rows(sql, args)


def confirm(offset_id: int, user: dict) -> dict:
    """确认配对：只打标记，不动金额。已确认的重复确认直接返回现状。"""
    o = row("SELECT * FROM invoice_offsets WHERE id=?", (offset_id,))
    if not o:
        raise LookupError("配对记录不存在")
    if o["status"] == "已确认":
        return dict(o)
    execute("UPDATE invoice_offsets SET status='已确认', confirmed_at=?, confirmed_by=? WHERE id=?",
            (now(), user.get("id"), offset_id))
    execute("UPDATE invoices SET offset_id=? WHERE id IN (?,?)",
            (offset_id, o["red_invoice_id"], o["blue_invoice_id"]))
    return dict(row("SELECT * FROM invoice_offsets WHERE id=?", (offset_id,)))


def ignore(offset_id: int, user: dict) -> dict:
    o = row("SELECT * FROM invoice_offsets WHERE id=?", (offset_id,))
    if not o:
        raise LookupError("配对记录不存在")
    execute("UPDATE invoice_offsets SET status='已忽略', confirmed_at=?, confirmed_by=? WHERE id=?",
            (now(), user.get("id"), offset_id))
    return dict(row("SELECT * FROM invoice_offsets WHERE id=?", (offset_id,)))


def stats(customer_id: int) -> dict:
    """红蓝票配对概览：待确认建议、已确认、已忽略、孤立红票（没有候选的红冲票）。"""
    by = {r["status"]: r["c"] for r in
          rows("SELECT status,COUNT(*) c FROM invoice_offsets WHERE customer_id=? GROUP BY status",
               (customer_id,))}
    reds = rows("SELECT id,invoice_no,amount,period FROM invoices WHERE customer_id=? AND amount<0 "
                "AND offset_id IS NULL", (customer_id,))
    orphan = []
    if reds:
        cset = {c["red"]["id"] for c in candidates(customer_id)}
        orphan = [dict(r) for r in reds if r["id"] not in cset]
    return {"suggested": by.get("建议", 0), "confirmed": by.get("已确认", 0),
            "ignored": by.get("已忽略", 0), "orphan_red": len(orphan), "orphan": orphan[:10],
            "checked_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
