"""数字员工多轮会话（V1.5 / M9-03）。

原来是「一问一答」：问完就断，追问「那它多久报一次」根本接不上。
这里做的事很窄但很关键：
1. 会话落库（会话 + 消息），关掉浏览器回来还能接着聊；
2. **上下文改写**——识别指代式短问句，把上一轮问题并进检索词，
   让「它的周期呢」「还有别的吗」这类追问能命中同一份资料；
3. 答案、出处、置信度、是否用了上下文一并落库，便于回看与追溯。

注意：不编造知识。答案仍完全来自 kb.ask（本地知识库 + 可选 WeKnora），
检索不到就直说没有，不因为是「多轮」就顺口拟一段。
"""
import json
import re

from ..core.db import execute, now, row, rows
from .kb import ask as kb_ask

MAX_TURNS = 4          # 带进上下文的历史轮数
SHORT_Q = 8            # 字数小于它且带指代 → 判为追问
PRONOUNS = ("那", "这个", "那个", "它", "还有", "上面", "刚才", "此", "其", "这几",
            "多久", "然后", "再", "具体", "为什么", "怎么算", "呢")


def _title(q: str) -> str:
    t = re.sub(r"\s+", " ", q.strip())
    return (t[:24] + "…") if len(t) > 24 else (t or "新会话")


def _new_session(user_id: int, q: str) -> int:
    ts = now()
    return execute("INSERT INTO agent_sessions(user_id,title,created_at,updated_at) VALUES(?,?,?,?)",
                   (user_id, _title(q), ts, ts))


def _own(sid: int, user_id: int, is_admin: bool = False) -> dict:
    s = row("SELECT * FROM agent_sessions WHERE id=?", (sid,))
    if not s or (s["user_id"] != user_id and not is_admin):
        raise PermissionError("会话不存在或不属于当前用户")
    return s


def list_sessions(user_id: int, limit: int = 30) -> list[dict]:
    return rows("""SELECT s.id,s.title,s.created_at,s.updated_at,
                 (SELECT COUNT(*) FROM agent_messages m WHERE m.session_id=s.id) turns,
                 (SELECT content FROM agent_messages m WHERE m.session_id=s.id
                   ORDER BY m.id DESC LIMIT 1) last_text
                 FROM agent_sessions s WHERE s.user_id=? ORDER BY s.updated_at DESC,s.id DESC LIMIT ?""",
                (user_id, max(1, min(limit, 100))))


def list_messages(sid: int, user_id: int, is_admin: bool = False) -> list[dict]:
    _own(sid, user_id, is_admin)
    ms = rows("SELECT * FROM agent_messages WHERE session_id=? ORDER BY id", (sid,))
    for m in ms:
        try:
            m["citations"] = json.loads(m["citations"] or "[]")
        except Exception:
            m["citations"] = []
    return ms


def _history(sid: int) -> list[dict]:
    return rows("SELECT role,content,question FROM agent_messages WHERE session_id=? "
                "ORDER BY id DESC LIMIT ?", (sid, MAX_TURNS * 2))


def _is_followup(q: str, hist: list[dict]) -> bool:
    if not hist:
        return False
    if len(q) <= SHORT_Q:
        return True
    return any(q.startswith(p) for p in PRONOUNS)


def _build_query(q: str, hist: list[dict]) -> tuple[str, bool]:
    """追问时把上一条问题并进来。返回 (检索用 query, 是否用了上下文)。"""
    prevs = [h["question"] or h["content"] for h in hist if h["role"] == "user"][:2]
    if not prevs or not _is_followup(q, hist):
        return q, False
    prev = prevs[0]
    # 上一条本身是追问时，继续往前找到「实质问句」
    if len(prev) <= SHORT_Q and len(prevs) > 1:
        prev = prevs[1]
    return f"{prev} {q}", True


def ask(sid: int | None, question: str, user_id: int, role: str,
        is_admin: bool = False) -> dict:
    q = (question or "").strip()
    if len(q) < 2:
        raise ValueError("请把问题说清楚一些")
    if not sid:
        sid = _new_session(user_id, q)
    _own(sid, user_id, is_admin)
    hist = _history(sid)
    query, ctx_used = _build_query(q, hist)

    execute("INSERT INTO agent_messages(session_id,role,content,created_at) VALUES(?,?,?,?)",
            (sid, "user", q, now()))
    res = kb_ask(query, role=role, user_id=user_id, top_k=3)
    # 追问命中同一段资料时，答案文字会与上一轮一模一样；这时明确提示怎么问得更细，
    # 而不是假装给了新内容。
    if ctx_used:
        prev = next((h for h in hist if h["role"] == "assistant"), None)
        if prev and (prev["content"] or "").strip() == (res.get("answer") or "").strip():
            res["answer"] = (res.get("answer") or "") + (
                "\n\n（与上一轮命中的是同一份资料，摘录式回答不会自行改写；"
                "要取具体条款/日期，建议用资料里的说法再问一次，例如「申报时点」。）")
    mid = execute(
        "INSERT INTO agent_messages(session_id,role,content,question,context_used,citations,"
        "provider,confidence,latency_ms,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (sid, "assistant", res.get("answer", ""), query, 1 if ctx_used else 0,
         json.dumps(res.get("citations") or [], ensure_ascii=False),
         res.get("provider", ""), float(res.get("confidence") or 0),
         int(res.get("latency_ms") or 0), now()))
    execute("UPDATE agent_sessions SET updated_at=?, title=CASE WHEN title='新会话' THEN ? ELSE title END "
            "WHERE id=?", (now(), _title(q), sid))
    return {"session_id": sid, "message_id": mid, "query": query, "context_used": ctx_used,
            "answered": res.get("answered"), "answer": res.get("answer"),
            "citations": res.get("citations") or [], "near_miss": res.get("near_miss") or [],
            "confidence": res.get("confidence"), "provider": res.get("provider"),
            "detail": res.get("detail"), "latency_ms": res.get("latency_ms"),
            "external": res.get("external")}


def rename(sid: int, title: str, user_id: int, is_admin: bool = False) -> None:
    _own(sid, user_id, is_admin)
    t = (title or "").strip()
    if not t:
        raise ValueError("标题不能为空")
    execute("UPDATE agent_sessions SET title=? WHERE id=?", (t[:40], sid))


def remove(sid: int, user_id: int, is_admin: bool = False) -> None:
    _own(sid, user_id, is_admin)
    execute("DELETE FROM agent_messages WHERE session_id=?", (sid,))
    execute("DELETE FROM agent_sessions WHERE id=?", (sid,))
