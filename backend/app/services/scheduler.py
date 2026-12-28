"""定时批量作业（V1.8 / M12-04）。

为什么不是「接 cron」：这套系统是单机自部署给代账公司用的，客户机上再装个 cron/计划任务
是额外运维负担。这里用应用内的轻量调度：startup 起一个每 60 秒的 tick，
到点的规则按 batch.run 跑一次，跑完把结果写回规则行。

口径：
- 每条规则 = 动作 + 期间模式（上月 / 指定）+ 范围 + 覆盖与否 + 每月几号跑；
- 「本月已跑过」用 last_run_at 的前 7 位判断，同一个月不会重复跑（人工 run-now 不写 last_run_at）；
- 跑失败不抛到外层，写 last_status=失败 + last_detail，页面上能直接看到原因。
"""
import asyncio
import datetime as dt
import os
import socket

from ..core.db import execute, get_db, now, row, rows
from . import batch as bt
from . import outbound as ob

OWNER = os.environ.get("APP_SCHED_OWNER") or f"{socket.gethostname()}:{os.getpid()}"

FIELDS = ("name", "action", "period_mode", "period", "scope", "force", "run_day", "enabled")


def _last_month(today: dt.date | None = None) -> str:
    d = today or dt.date.today()
    first = d.replace(day=1)
    prev = first - dt.timedelta(days=1)
    return prev.strftime("%Y-%m")


def period_of(s: dict, today: dt.date | None = None) -> str:
    if (s.get("period_mode") or "上月") == "指定":
        return s.get("period") or ""
    return _last_month(today)


def list_schedules() -> list[dict]:
    items = rows("SELECT * FROM schedules ORDER BY id")
    for x in items:
        x["next_period"] = period_of(x)
    return items


def create(data: dict) -> int:
    if not (data.get("name") or "").strip():
        raise ValueError("规则名称不能为空")
    if data.get("action") not in bt.ACTIONS:
        raise ValueError(f"不支持的动作：{data.get('action')}")
    if (data.get("period_mode") or "上月") == "指定" and not (data.get("period") or "").strip():
        raise ValueError("期间模式为「指定」时必须填期间")
    day = int(data.get("run_day") or 1)
    if not (1 <= day <= 28):
        raise ValueError("每月执行日需在 1~28 之间（避免月末不存在）")
    return execute(
        "INSERT INTO schedules(name,action,period_mode,period,scope,force,run_day,enabled,"
        "created_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (data["name"].strip(), data["action"], data.get("period_mode") or "上月",
         data.get("period") or "", data.get("scope") or "全部",
         1 if data.get("force") else 0, day, 0 if data.get("enabled") is False else 1, now()))


def update(sid: int, data: dict) -> dict:
    s = row("SELECT * FROM schedules WHERE id=?", (sid,))
    if not s:
        raise LookupError("规则不存在")
    sets, args = [], []
    for k in FIELDS:
        if k in data and data[k] is not None:
            if k == "run_day" and not (1 <= int(data[k]) <= 28):
                raise ValueError("每月执行日需在 1~28 之间")
            if k == "action" and data[k] not in bt.ACTIONS:
                raise ValueError(f"不支持的动作：{data[k]}")
            sets.append(f"{k}=?")
            args.append(int(data[k]) if k in ("force", "enabled", "run_day") else data[k])
    if not sets:
        return {"ok": True, "changed": 0}
    args.append(sid)
    execute(f"UPDATE schedules SET {','.join(sets)} WHERE id=?", args)
    return {"ok": True, "changed": len(sets)}


def delete(sid: int) -> dict:
    execute("DELETE FROM schedules WHERE id=?", (sid,))
    return {"ok": True}


def claim(sid: int, period: str, tag: str = "auto") -> bool:
    """抢占「某规则 + 某期间 + 某执行者」的执行权，返回是否抢到。

    为什么需要：应用内调度是每 60 秒 tick 一次，一旦按 `uvicorn --workers N` 或多实例部署，
    每个进程都会 tick 到同一条规则。用一条唯一索引上的 INSERT OR IGNORE 做互斥，
    只有插入成功的那个进程真去跑，其余进程看到「已被抢占」直接跳过。
    tag=auto 是定时自动跑（一期间只能一次）；manual 是人工「立即执行」（不占定时名额）。
    """
    with get_db() as db:
        cur = db.execute(
            "INSERT OR IGNORE INTO schedule_claims(schedule_id,period,tag,created_at,owner) "
            "VALUES(?,?,?,?,?)", (sid, period, tag, now(), OWNER))
        return cur.rowcount == 1


def release(sid: int, period: str, tag: str = "auto") -> None:
    """跑失败或需要重跑时把占位释放掉，避免规则被一条永远不成功的记录钉死。"""
    execute("DELETE FROM schedule_claims WHERE schedule_id=? AND period=? AND tag=?",
            (sid, period, tag))


def claims(sid: int = 0) -> list[dict]:
    sql = "SELECT * FROM schedule_claims"
    args: tuple = ()
    if sid:
        sql += " WHERE schedule_id=?"
        args = (sid,)
    return rows(sql + " ORDER BY id DESC LIMIT 200", args)


def run_one(s: dict, user_id: int | None = None, manual: bool = False) -> dict:
    period = period_of(s)
    if not period:
        raise ValueError("规则没有可用期间")
    try:
        r = bt.run(s["action"], period, None, s["scope"] or "全部", bool(s["force"]), user_id)
        status, detail = "成功", r["summary"]
    except Exception as e:                       # 调度失败必须留痕，不能静默
        r, status, detail = None, "失败", f"{type(e).__name__}: {e}"
        if not manual:                           # 失败释放占位，下个 tick 还能重试
            release(s["id"], period)
    if not manual:
        execute("UPDATE schedules SET last_run_at=?,last_status=?,last_detail=? WHERE id=?",
                (now(), status, detail[:500], s["id"]))
        if r:
            execute("INSERT INTO batch_logs(action,customer_id,status,detail,user_id,created_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (f"定时·{s['name']}", 0, status, detail[:500], user_id, now()))
    return {"ok": status == "成功", "status": status, "detail": detail,
            "period": period, "result": r}


def tick(user_id: int | None = None, today: dt.date | None = None) -> dict:
    d = today or dt.date.today()
    today_str = now()[:10]
    ran, skipped = [], []
    for s in rows("SELECT * FROM schedules WHERE enabled=1 ORDER BY id"):
        if int(s["run_day"] or 1) > d.day:
            continue
        if (s["last_run_at"] or "")[:7] == d.strftime("%Y-%m"):
            skipped.append({"id": s["id"], "name": s["name"], "reason": "本月已执行过"})
            continue
        period = period_of(s, d)
        if not period or not claim(s["id"], period):   # 多实例互斥：没抢到就跳过
            skipped.append({"id": s["id"], "name": s["name"],
                            "reason": "已被其他进程抢占（多实例互斥）" if period else "无可用期间"})
            continue
        r = run_one(s, user_id)
        ran.append({"id": s["id"], "name": s["name"], **r})
    try:                                   # webhook 失败重试（V2.3）：每 tick 捞到期的
        rr = ob.retry_pending()
        if rr["retried"]:
            print(f"[scheduler] webhook retried {rr['retried']}")
    except Exception as e:
        print("[scheduler] webhook retry failed:", e)
    return {"date": today_str, "ran": ran, "skipped": skipped,
            "summary": f"执行 {len(ran)} 条，跳过 {len(skipped)} 条"}


async def loop(stop: asyncio.Event | None = None, interval: int = 60) -> None:
    """每 60 秒看一次；异常只打印，不让调度线程死掉。"""
    while stop is None or not stop.is_set():
        try:
            tick()
        except Exception as e:                   # 调度线程必须自愈
            print("[scheduler] tick failed:", e)
        await asyncio.sleep(interval)
