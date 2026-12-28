"""客户门户行为分析（V1.5）。

门户是「客户会不会看」的唯一窗口：链接发出去没人点，那就说明客户根本不关心月报，
会计再努力做也没用。所以这里只回答三个问题：
1. 最近有没有人看（谁家冷了）；
2. 在看什么（档案 / 经营概览 / 哪个月的月报）；
3. 从什么设备看（手机为主 → 内容要更适合手机看）。

只记录粗粒度行为（打开、看月报、看概览）+ 设备粗分类，不记录点击轨迹、不存完整 IP
（存脱敏后的前两段），避免把客户隐私做成了监控。
"""
import datetime as dt

from ..core.db import execute, now, row, rows


def _device(ua: str) -> str:
    ua = (ua or "").lower()
    if any(k in ua for k in ("iphone", "android", "mobile", "micromessenger")):
        return "手机"
    if "ipad" in ua or "tablet" in ua:
        return "平板"
    return "电脑"


def _mask_ip(ip: str) -> str:
    """只留网段：192.168.1.23 → 192.168.1.*，够判断「是不是同一个人反复看」。
    不是合法 IP（代理名、hostname、内网测试客户端）就不记，避免存无意义串。"""
    import ipaddress
    ip = (ip or "").strip()
    if not ip:
        return ""
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        return ""
    if ":" in ip:                                  # IPv6 只留前两组
        return ":".join(ip.split(":")[:2]) + ":*"
    parts = ip.split(".")
    if len(parts) == 4:
        return ".".join(parts[:3]) + ".*"
    return ip


def track(link_id: int | None, customer_id: int, event: str, target: str = "",
          ip: str = "", ua: str = "") -> int:
    return execute("INSERT INTO portal_events(link_id,customer_id,event,target,ip,ua,created_at) "
                   "VALUES(?,?,?,?,?,?,?)",
                   (link_id, customer_id, event, target, _mask_ip(ip), _device(ua), now()))


def customer_insight(customer_id: int, days: int = 30) -> dict:
    since = (dt.datetime.now() - dt.timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    total = row("SELECT COUNT(*) c, MAX(created_at) last FROM portal_events WHERE customer_id=?",
                (customer_id,)) or {}
    recent = row("SELECT COUNT(*) c FROM portal_events WHERE customer_id=? AND created_at>=?",
                 (customer_id, since)) or {}
    by_event = rows("SELECT event, COUNT(*) c FROM portal_events WHERE customer_id=? "
                    "GROUP BY event ORDER BY c DESC", (customer_id,))
    by_dev = rows("SELECT ua device, COUNT(*) c FROM portal_events WHERE customer_id=? "
                  "GROUP BY ua", (customer_id,))
    last_reports = rows("SELECT target, COUNT(*) c, MAX(created_at) last FROM portal_events "
                        "WHERE customer_id=? AND event='看月报' AND target<>'' "
                        "GROUP BY target ORDER BY c DESC LIMIT 5", (customer_id,))
    link = row("SELECT id,token,view_count,last_view_at,status FROM portal_links WHERE customer_id=? "
               "ORDER BY id DESC LIMIT 1", (customer_id,))
    n_recent = recent.get("c") or 0
    # 热度：只看近 30 天，0 次=冷，1~2=温，3+ = 热（阈值按 30 天滚动）
    heat = "冷" if n_recent == 0 else ("温" if n_recent <= 2 else "热")
    return {"customer_id": customer_id, "days": days, "events_total": total.get("c") or 0,
            "events_recent": n_recent, "last_seen": total.get("last"),
            "heat": heat, "by_event": by_event, "by_device": by_dev,
            "top_reports": last_reports, "link": link}


def overview(days: int = 30) -> dict:
    """全公司热度排行：谁最近没看、谁在看、看什么。"""
    since = (dt.datetime.now() - dt.timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    custs = rows("SELECT id,name FROM customers ORDER BY id")
    ev = {r["customer_id"]: r for r in rows(
        "SELECT customer_id, COUNT(*) c, MAX(created_at) last FROM portal_events "
        "WHERE created_at>=? GROUP BY customer_id", (since,))}
    all_time = {r["customer_id"]: r["c"] for r in rows(
        "SELECT customer_id, COUNT(*) c FROM portal_events GROUP BY customer_id")}
    out = []
    for c in custs:
        n = (ev.get(c["id"]) or {}).get("c") or 0
        out.append({"customer_id": c["id"], "name": c["name"], "events_recent": n,
                    "events_total": all_time.get(c["id"], 0),
                    "last_seen": (ev.get(c["id"]) or {}).get("last"),
                    "heat": "冷" if n == 0 else ("温" if n <= 2 else "热")})
    out.sort(key=lambda x: (-x["events_recent"], -x["events_total"]))
    cold = [x for x in out if x["events_recent"] == 0]
    return {"days": days, "customers": out, "cold_count": len(cold),
            "hot_count": len([x for x in out if x["heat"] == "热"]),
            "total_events": sum(x["events_total"] for x in out)}


def recent_events(customer_id: int = 0, limit: int = 50) -> list[dict]:
    sql = ("SELECT e.*, c.name customer_name FROM portal_events e "
           "LEFT JOIN customers c ON c.id=e.customer_id")
    args: list = []
    if customer_id:
        sql += " WHERE e.customer_id=?"
        args.append(customer_id)
    sql += " ORDER BY e.id DESC LIMIT ?"
    args.append(max(1, min(limit, 200)))
    return rows(sql, args)
