"""客户版月报：把经营数据翻译成客户看得懂的话。

与内部《经营分析》的区别：
- 只讲客户关心的四件事：赚了多少、成本多少、有没有欠款要收、这个月我们替他做了什么；
- 不出现内部术语（口径、勾稽、账龄分档），一律换成「还没收的钱」「超过 90 天没收的钱」；
- 数字全部来自 report.build_report 的同一套口径，保证与内部报表一致，不做二次估算。
"""
import datetime as dt

from ..core.db import row, rows
from .report import build_report

WEEK = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def _wan(v: float) -> str:
    v = float(v or 0)
    if abs(v) >= 10000:
        return f"{v / 10000:.1f} 万"
    return f"{v:,.0f}"


def _pct(v: float) -> str:
    return f"{float(v or 0) * 100:.1f}%"


def _delta(cur: float, prev: float) -> str:
    if not prev:
        return "上期无数据"
    chg = (cur - prev) / prev
    if abs(chg) < 0.005:
        return "与上期基本持平"
    return f"较上期{'增长' if chg > 0 else '下降'} {abs(chg) * 100:.1f}%"


def _period_end(period: str) -> dt.date:
    y, m = int(period[:4]), int(period[5:7])
    nxt = dt.date(y + (m // 12), (m % 12) + 1, 1)
    return nxt - dt.timedelta(days=1)


def _deadline(period: str) -> str:
    """月度申报截止：次月 15 日（遇周末不顺延，与电子税务局实际口径一致）。"""
    y, m = int(period[:4]), int(period[5:7])
    y2, m2 = (y + 1, 1) if m == 12 else (y, m + 1)
    d = dt.date(y2, m2, 15)
    return f"{y2}-{m2:02d}-15（{WEEK[d.weekday()]}）"


def build_monthly(customer_id: int, period: str, ledger_id: int = 0) -> dict:
    cust = row("SELECT * FROM customers WHERE id=?", (customer_id,))
    if not cust:
        raise ValueError("客户不存在")
    try:
        rep = build_report(customer_id, "月度", period, with_ai=False, ledger_id=ledger_id)
    except ValueError:
        raise
    s = rep["summary"]
    ar = rep["receivables"]

    # 本月服务记录
    logs = rows("SELECT action,content,created_at FROM customer_logs WHERE customer_id=? "
                "AND substr(created_at,1,7)=? ORDER BY id DESC", (customer_id, period))
    # 本月消息往来条数（体现响应速度）
    msg = row("SELECT COUNT(*) n, MIN(msg_at) first_at FROM messages m "
              "JOIN conversations c ON c.id=m.conversation_id "
              "WHERE c.customer_id=? AND substr(m.msg_at,1,7)=?", (customer_id, period)) or {"n": 0}
    # 本月已开票张数
    clause, extra = (" AND ledger_id=?", [ledger_id]) if ledger_id else ("", [])
    inv_n = row("SELECT COUNT(*) n FROM invoices WHERE customer_id=? AND period=?" + clause,
                [customer_id, period] + extra) or {"n": 0}

    attention = []
    if ar["over_90"] > 0:
        attention.append(f"有 {_wan(ar['over_90'])} 的应收已超过 90 天未收回，建议本月优先催收")
    if ar["total"] > 0 and s["income"] and ar["total"] > s["income"] * 0.4:
        attention.append(f"未收账款 {_wan(ar['total'])} 已超过本期收入的四成，注意现金流")
    if s["purchase"] == 0:
        attention.append("本期没有进项发票，成本票缺失会让利润偏高、所得税多缴，建议尽快索取")
    if s["income_growth"] < -0.1:
        attention.append(f"本期收入{_delta(s['income'], s['prev_income'])}，如果是有意收缩可忽略，否则建议聊聊客户结构")
    if not attention:
        attention.append("本期没有发现需要特别处理的风险项，保持现有节奏即可")

    next_month = []
    next_month.append(f"月度申报截止 {_deadline(period)}，我们会提前 3 天把申报表发您确认")
    if rep["data_quality"]["warnings"]:
        next_month.append("补齐资料：" + "；".join(rep["data_quality"]["warnings"]))
    next_month.append("下月我们会把发票、收支台账在本月 25 日前核对完，避免跨月调账")

    kpis = [
        {"key": "income", "label": "开票收入", "value": s["income"], "text": _wan(s["income"]),
         "delta": _delta(s["income"], s["prev_income"]), "hint": f"{inv_n['n']} 张发票"},
        {"key": "cost", "label": "成本费用", "value": s["cost"], "text": _wan(s["cost"]),
         "delta": _delta(s["cost"], s["prev_cost"]), "hint": "进项发票 + 费用支出"},
        {"key": "profit", "label": "利润", "value": s["profit"], "text": _wan(s["profit"]),
         "delta": _delta(s["profit"], s["prev_profit"]), "hint": f"利润率 {_pct(s['margin'])}"},
        {"key": "receivable", "label": "还没收的钱", "value": ar["total"], "text": _wan(ar["total"]),
         "delta": f"超 90 天 {_wan(ar['over_90'])}", "hint": "截至本期期末"},
    ]

    payload = {
        "ledger": rep.get("ledger", {"id": 0, "name": "全部账套"}),
        "customer": {"id": cust["id"], "name": cust["name"], "industry": cust["industry"],
                     "service_type": cust["service_type"], "contract_end": cust["contract_end"]},
        "period": period, "period_end": _period_end(period).isoformat(),
        "kpis": kpis,
        "income_breakdown": rep["expense_structure"],
        "trend": rep["trend"],
        "receivable": {"total": ar["total"], "over_90": ar["over_90"],
                       "top": ar["detail"][:5]},
        "service": {"log_count": len(logs), "recent": logs[:5],
                    "message_count": msg.get("n", 0)},
        "attention": attention,
        "next_month": next_month,
        "caliber": ("账套：" + rep.get("ledger", {}).get("name", "全部账套") +
                    "；数据来源：本期开票发票、收支台账、应收账款与客户服务记录；"
                    "与内部经营分析同一口径。"),
    }

    md = _render_md(payload)
    suffix = "" if not ledger_id else f"（{rep.get('ledger', {}).get('name', '')}）"
    return {"title": f"{cust['name']} {period} 经营月报{suffix}", "payload": payload, "content_md": md}


def _render_md(p: dict) -> str:
    s = p["kpis"]
    lines = [
        f"# {p['customer']['name']} {p['period']} 经营月报",
        "",
        f"> 出具方：AI 落地系统 · 代账服务团队　｜　数据截至 {p['period_end']}　｜　"
        f"服务类型：{p['customer']['service_type'] or '—'}",
        "",
        "## 一句话概览",
        "",
        f"本期开票收入 **{s[0]['text']}**（{s[0]['delta']}），成本费用 **{s[1]['text']}**，"
        f"利润 **{s[2]['text']}**，利润率 {s[2]['hint'].replace('利润率 ', '')}；"
        f"还有 **{s[3]['text']}** 的货款未收，其中超过 90 天的 {s[3]['delta'].replace('超 90 天 ', '')}。",
        "",
        "## 关键数字",
        "",
        "| 指标 | 本期 | 说明 |",
        "| --- | --- | --- |",
    ]
    for k in s:
        lines.append(f"| {k['label']} | {k['text']} | {k['delta']}　{k['hint']} |")
    lines += ["", "## 我们本月为您做的事", ""]
    if p["service"]["recent"]:
        for it in p["service"]["recent"]:
            lines.append(f"- {it['created_at'][:10]}　{it['action']}：{it['content']}")
    else:
        lines.append("- 本期无额外服务记录，申报与台账核对按常规进行")
    lines.append(f"- 本月与您往来消息 {p['service']['message_count']} 条，服务记录 "
                 f"{p['service']['log_count']} 条")
    lines += ["", "## 需要您关注", ""]
    lines += [f"- {a}" for a in p["attention"]]
    lines += ["", "## 下月安排", ""]
    lines += [f"- {a}" for a in p["next_month"]]
    lines += ["", "---", "",
              f"口径说明：{p['caliber']}", "",
              "本报告由系统按账务数据自动生成，如有疑问直接在企业微信群里问我们，当天回。"]
    return "\n".join(lines)
