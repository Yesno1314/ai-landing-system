"""语音转写异步任务（V1.5 / M9-04）。

为什么要异步：一场 40 分钟的客户沟通录音，small 模型在 CPU 上要跑好几分钟，
同步接口会让浏览器一直转圈、代理超时、用户以为坏了。
这里把「上传」和「转写」拆开：
  上传 → 建任务（排队）→ 立即返回 job_id → 页面轮询状态
CPU 只有 4 核/4G，whisper 又吃内存，所以**单线程串行**跑，不并发。
服务重启时把没跑完的任务标为「中断」，绝不假装成功。
"""
import json
import os
import queue
import threading
import traceback

from ..core.db import execute, now, row, rows
from . import asr
from .kb import reindex_doc

_q: "queue.Queue[int]" = queue.Queue()
_worker: threading.Thread | None = None
_lock = threading.Lock()


def recover_stale() -> int:
    """启动时清理：上次进程死掉留下的「排队/转写中」都是假的完成态，标成中断。"""
    from ..core.db import get_db
    with get_db() as db:
        cur = db.execute("UPDATE asr_jobs SET status='中断', finished_at=?, "
                         "detail='服务重启导致中断，请重新提交' WHERE status IN ('排队','转写中')",
                         (now(),))
        return cur.rowcount or 0


def create(user: dict, data: bytes, filename: str, language: str = "zh",
           model_size: str = "small", as_kb_doc: bool = False, title: str = "",
           category: str = "通用") -> dict:
    path = asr.save_upload(data, filename or "")
    jid = execute("INSERT INTO asr_jobs(user_id,user_name,filename,path,language,model_size,"
                  "as_kb_doc,title,category,status,created_at) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                  (user["id"], user["name"], filename or "", path, language,
                   model_size if model_size in ("tiny", "base", "small", "medium", "large-v3") else "small",
                   1 if as_kb_doc else 0, title or "", category or "通用", "排队", now()))
    _ensure_worker()
    _q.put(jid)
    return get(jid)


def _ensure_worker() -> None:
    global _worker
    with _lock:
        if _worker and _worker.is_alive():
            return
        _worker = threading.Thread(target=_loop, name="asr-job-worker", daemon=True)
        _worker.start()


def _loop() -> None:
    while True:
        jid = _q.get()
        try:
            _run(jid)
        except Exception:                                   # 任何异常都不能让 worker 死掉
            try:
                execute("UPDATE asr_jobs SET status='失败', detail=?, finished_at=? WHERE id=?",
                        ("转写进程异常：" + traceback.format_exc(limit=2)[-180:], now(), jid))
            except Exception:
                pass
        finally:
            _q.task_done()


def _run(jid: int) -> None:
    j = row("SELECT * FROM asr_jobs WHERE id=?", (jid,))
    if not j or j["status"] != "排队":
        return
    execute("UPDATE asr_jobs SET status='转写中', started_at=? WHERE id=?", (now(), jid))
    try:
        out = asr.transcribe(j["path"], language=j["language"] or "zh",
                             model_size=j["model_size"] or "small")
    finally:
        try:
            os.remove(j["path"])
        except OSError:
            pass
        execute("UPDATE asr_jobs SET path='' WHERE id=?", (jid,))

    if not out.get("ok"):
        execute("UPDATE asr_jobs SET status='失败', engine=?, detail=?, finished_at=? WHERE id=?",
                (out.get("engine") or "", (out.get("detail") or out.get("status") or "")[:300],
                 now(), jid))
        return

    did = None
    if j["as_kb_doc"]:
        doc_title = (j["title"] or "").strip() or f"录音转写 {now()[:16]}"
        did = execute("INSERT INTO kb_docs(title,category,tags,content,source,roles,chunk_count,"
                      "created_by,created_at,updated_at) VALUES(?,?,?,?,?,?,0,?,?,?)",
                      (doc_title, j["category"] or "通用", "语音转写", (out.get("text") or "").strip(),
                       f"语音转写（后台任务 #{jid}）：{j['filename']}", "", j["user_id"], now(), now()))
        reindex_doc(did)

    execute("UPDATE asr_jobs SET status='完成', engine=?, text=?, segments=?, duration=?, "
            "detail=?, kb_doc_id=?, finished_at=? WHERE id=?",
            (out.get("engine") or "", out.get("text") or "",
             json.dumps(out.get("segments") or [], ensure_ascii=False),
             float(out.get("duration") or 0), (out.get("detail") or "")[:300], did, now(), jid))


def get(jid: int) -> dict | None:
    j = row("SELECT * FROM asr_jobs WHERE id=?", (jid,))
    return _shape(j) if j else None


def _shape(j: dict) -> dict:
    j = dict(j)
    j.pop("path", None)
    try:
        j["segments"] = json.loads(j.get("segments") or "[]")
    except Exception:
        j["segments"] = []
    return j


def list_jobs(user_id: int = 0, limit: int = 20) -> list[dict]:
    sql = "SELECT * FROM asr_jobs"
    args: list = []
    if user_id:
        sql += " WHERE user_id=?"
        args.append(user_id)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(max(1, min(limit, 100)))
    return [_shape(j) for j in rows(sql, args)]


def stats() -> dict:
    d = {r["status"]: r["c"] for r in rows(
        "SELECT status, COUNT(*) c FROM asr_jobs GROUP BY status")}
    return {"queued": d.get("排队", 0), "running": d.get("转写中", 0), "done": d.get("完成", 0),
            "failed": d.get("失败", 0) + d.get("中断", 0), "total": sum(d.values()),
            "busy": bool(_worker and _worker.is_alive() and (d.get("排队") or d.get("转写中")))}
