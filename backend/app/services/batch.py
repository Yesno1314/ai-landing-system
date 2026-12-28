"""批量作业中心（V1.7 / M11-04）。

业务口径（对齐视频里「月底十几个客户，一个个点生成月报、对账单，点到手酸」）：
- 一次选好动作 + 期间 + 客户范围，系统逐户跑，返回逐户结果：成功 / 跳过 / 失败 + 原因；
- **不允许静默失败**：任何一户出错都要单独列出来，不许整批「看起来成功」；
- 已有同期间记录的默认「跳过」（不重复生成），要覆盖必须显式 force；
- 批量发布只发布草稿，已发布的跳过；批量生成凭证会返回每户借贷是否平衡。
"""
import json

from ..core.db import execute, now, row, rows
from ..services import statement as st
from ..services import voucher as vc
from ..services.monthly import build_monthly

ACTIONS = ("月报生成", "月报发布", "对账单生成", "对账单发布", "凭证生成")


def _customers(customer_ids: list[int] | None, scope: str) -> list[dict]:
    sql = "SELECT id,name,status FROM customers WHERE 1=1"
    args: list = []
    if customer_ids:
        sql += f" AND id IN ({','.join('?' * len(customer_ids))})"
        args += customer_ids
    elif scope == "服务中":
        sql += " AND status='服务中'"
    return rows(sql + " ORDER BY id", args)


# ------------------------------------------------------------------ 单动作实现
def _gen_monthly(c: dict, period: str, force: bool, user_id: int) -> dict:
    old = row("SELECT id,status FROM monthly_reports WHERE customer_id=? AND period=?",
              (c["id"], period))
    if old and not force:
        return {"status": "跳过", "detail": f"已有 {period} 月报（{old['status']}），未覆盖"}
    built = build_monthly(c["id"], period)
    payload = json.dumps(built["payload"], ensure_ascii=False)
    if old:
        execute("UPDATE monthly_reports SET title=?,payload=?,content_md=?,status='草稿',"
                "published_at=NULL WHERE id=?",
                (built["title"], payload, built["content_md"], old["id"]))
        rid = old["id"]
    else:
        rid = execute("INSERT INTO monthly_reports(customer_id,period,title,payload,content_md,"
                      "status,created_by,created_at) VALUES(?,?,?,?,?,'草稿',?,?)",
                      (c["id"], period, built["title"], payload, built["content_md"], user_id, now()))
    return {"status": "成功", "detail": f"月报 #{rid}", "id": rid}


def _pub_monthly(c: dict, period: str, force: bool, user_id: int) -> dict:
    r = row("SELECT id,status,published_at FROM monthly_reports WHERE customer_id=? AND period=?",
            (c["id"], period))
    if not r:
        return {"status": "跳过", "detail": f"{period} 还没有月报，先生成"}
    if r["status"] == "已发布" and not force:
        return {"status": "跳过", "detail": "已发布", "id": r["id"]}
    execute("UPDATE monthly_reports SET status='已发布', published_at=? WHERE id=?",
            (now(), r["id"]))
    execute("INSERT INTO customer_logs(customer_id,action,content,operator_id,created_at) "
            "VALUES(?,?,?,?,?)",
            (c["id"], "月报发布", f"{period} 客户月报已发布到门户", user_id, now()))
    return {"status": "成功", "detail": "已发布", "id": r["id"]}


def _gen_statement(c: dict, period: str, force: bool, user_id: int) -> dict:
    old = row("SELECT id,status FROM statements WHERE customer_id=? AND period_from=? "
              "AND period_to=?", (c["id"], period, period))
    if old and not force:
        return {"status": "跳过", "detail": f"已有 {period} 对账单（{old['status']}）"}
    if old and force:
        payload = st.build(c["id"], period, period)
        st.save(c["id"], period, period, payload, user_id)
        return {"status": "成功", "detail": "已覆盖重算", "id": old["id"]}
    payload = st.build(c["id"], period, period)
    if not payload.get("count_invoice") and not payload.get("count_receipt") \
            and abs(float(payload.get("closing") or 0)) < 0.004:
        return {"status": "跳过", "detail": "该期无往来发生额，未生成空对账单"}
    sid = st.save(c["id"], period, period, payload, user_id)
    return {"status": "成功", "detail": f"对账单 #{sid}，期末应收 {payload['closing']:,.2f}",
            "id": sid}


def _pub_statement(c: dict, period: str, force: bool, user_id: int) -> dict:
    r = row("SELECT id,status FROM statements WHERE customer_id=? AND period_from=? "
            "AND period_to=?", (c["id"], period, period))
    if not r:
        return {"status": "跳过", "detail": f"{period} 还没有对账单"}
    if r["status"] == "已发布" and not force:
        return {"status": "跳过", "detail": "已发布", "id": r["id"]}
    st.publish(r["id"])
    return {"status": "成功", "detail": "已发布到门户", "id": r["id"]}


def _gen_voucher(c: dict, period: str, force: bool, user_id: int) -> dict:
    r = vc.generate(c["id"], period, user_id, force)
    if r.get("created") == 0 and r.get("existed"):
        return {"status": "跳过", "detail": f"已有 {r['existed']} 张凭证，未覆盖"}
    detail = f"新增 {r.get('created', 0)} 张"
    if r.get("unbalanced"):
        detail += f"，{len(r['unbalanced'])} 张不平未入账"
    return {"status": "成功", "detail": detail,
            "unbalanced": len(r.get("unbalanced") or [])}


HANDLERS = {
    "月报生成": _gen_monthly,
    "月报发布": _pub_monthly,
    "对账单生成": _gen_statement,
    "对账单发布": _pub_statement,
    "凭证生成": _gen_voucher,
}


def run(action: str, period: str, customer_ids: list[int] | None = None,
        scope: str = "全部", force: bool = False, user_id: int | None = None) -> dict:
    if action not in HANDLERS:
        raise ValueError(f"不支持的动作：{action}")
    if len(period) != 7 or period[4] != "-":
        raise ValueError("期间格式应为 YYYY-MM")
    cs = _customers(customer_ids, scope)
    if not cs:
        raise ValueError("没有匹配的客户")
    handler = HANDLERS[action]
    items: list[dict] = []
    for c in cs:
        try:
            r = handler(c, period, force, user_id)
        except Exception as e:                     # 单户失败不影响其他户，且必须如实报出
            r = {"status": "失败", "detail": f"{type(e).__name__}: {e}"}
        items.append({"customer_id": c["id"], "name": c["name"], **r})
        if r["status"] == "成功":
            execute("INSERT INTO batch_logs(action,customer_id,status,detail,user_id,created_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (action, c["id"], "成功", r.get("detail", ""), user_id, now()))
    ok = len([x for x in items if x["status"] == "成功"])
    skip = len([x for x in items if x["status"] == "跳过"])
    fail = len([x for x in items if x["status"] == "失败"])
    return {"action": action, "period": period, "total": len(items), "ok": ok,
            "skipped": skip, "failed": fail, "items": items,
            "summary": f"{action} {period}：成功 {ok} · 跳过 {skip} · 失败 {fail}"}
