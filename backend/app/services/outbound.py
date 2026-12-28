"""出站 webhook：把系统里发生的事推给客户自己的系统（或用它做集成告警）。

口径：
- 事件固定四个，payload 结构稳定（见 docs/接口清单.md 的「出站事件」表）；
- 每个请求都带 HMAC-SHA256 签名头 `X-Signature: sha256=<hex>`，签名原文是
  `"{timestamp}.{body}"`，接收方用同一 secret 验签即可确认不是伪造；
- 投递结果（成功/失败/HTTP 码/摘要）全部落 webhook_deliveries，可手动重发；
- 业务侧调用 `emit()` 是「发完就算」的后台线程，失败不影响业务主流程。

V2.3 增加失败自动重试（M17-03）：
- 每次投递带幂等键 `X-Idempotency-Key`（event + 规范化 payload 的 sha256），接收方按它去重；
- 失败按指数退避排队：30s / 60s / 120s / 240s / 480s（上限 5 次），状态记「待重试」；
- 超过 max_attempts 记「死信」，不再自动发，只留在页面/接口里等人工处理；
- 调度器每 60 秒捞一次到期的「待重试」，成功后 status=成功 且清空 next_retry_at。
"""
import datetime as dt
import hashlib
import hmac
import json
import threading
import time
import urllib.error
import urllib.request

from ..core.db import execute, now, row, rows

EVENTS = {
    "customer.created": "新建客户",
    "ticket.created": "新建服务工单",
    "statement.published": "对账单发布到门户",
    "contract.reminder": "合同到期提醒发出",
}


def sign(secret: str, timestamp: int, body: str) -> str:
    raw = f"{timestamp}.{body}".encode("utf-8")
    return "sha256=" + hmac.new((secret or "").encode("utf-8"), raw, hashlib.sha256).hexdigest()


BACKOFF = (30, 60, 120, 240, 480)          # 第 1..5 次失败后的等待秒数
MAX_ATTEMPTS = 5


def idem_key(event: str, payload: dict) -> str:
    raw = event + json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _next_at(attempts: int) -> str:
    sec = BACKOFF[min(attempts, len(BACKOFF)) - 1]
    return (dt.datetime.now() + dt.timedelta(seconds=sec)).strftime("%Y-%m-%d %H:%M:%S")


def _post(webhook: dict, event: str, body: str, timeout: float = 5.0):
    ts = int(time.time())
    headers = {"Content-Type": "application/json", "X-Event": event,
               "X-Timestamp": str(ts), "X-Signature": sign(webhook.get("secret", ""), ts, body),
               "X-Idempotency-Key": idem_key(event, json.loads(body)["data"])}
    try:
        req = urllib.request.Request(webhook["url"], data=body.encode("utf-8"),
                                     headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            code = resp.status
            return (code, (resp.read() or b"")[:300].decode("utf-8", "ignore"),
                    "成功" if 200 <= code < 300 else "失败")
    except urllib.error.HTTPError as e:
        # 4xx（除 429）是对方明确拒收，重试无意义，直接死信
        try:
            msg = (e.read() or b"")[:300].decode("utf-8", "ignore")
        except Exception:
            msg = ""
        hard = 400 <= e.code < 500 and e.code not in (408, 429)
        return (e.code, f"HTTP {e.code}：{msg}" + ("（对方拒收，不重试）" if hard else ""),
                "死信" if hard else "失败")
    except Exception as e:                       # 网络不通、DNS、超时
        return (0, f"{type(e).__name__}：{str(e)[:300]}", "失败")


def deliver(webhook: dict, event: str, payload: dict, timeout: float = 5.0,
            delivery_id: int | None = None) -> dict:
    """发一次；失败按退避排下一次，超过上限转死信。传 delivery_id 即「重试已有记录」。"""
    ts = int(time.time())
    body = json.dumps({"event": event, "timestamp": ts, "data": payload}, ensure_ascii=False)
    code, detail, verdict = _post(webhook, event, body, timeout)
    if delivery_id:
        d = row("SELECT * FROM webhook_deliveries WHERE id=?", (delivery_id,)) or {}
        attempts = int(d.get("attempts") or 0) + 1
    else:
        attempts = 1
    maxa = int((row("SELECT max_attempts FROM webhook_deliveries WHERE id=?",
                    (delivery_id,)) or {}).get("max_attempts") or MAX_ATTEMPTS) if delivery_id else MAX_ATTEMPTS
    if verdict == "成功":
        status, next_at = "成功", ""
    elif verdict == "死信":
        status, next_at = "死信", ""
    elif attempts >= maxa:
        status, next_at = "死信", ""
    else:
        status, next_at = "待重试", _next_at(attempts)
    if delivery_id:
        execute("UPDATE webhook_deliveries SET status=?,http_status=?,detail=?,attempts=?,"
                "next_retry_at=?,payload=?,idempotency_key=? WHERE id=?",
                (status, code, detail[:800], attempts, next_at, body[:4000],
                 idem_key(event, payload), delivery_id))
        did = delivery_id
    else:
        did = execute("INSERT INTO webhook_deliveries(webhook_id,event,payload,status,http_status,"
                      "detail,created_at,attempts,max_attempts,next_retry_at,idempotency_key) "
                      "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      (webhook["id"], event, body[:4000], status, code, detail[:800], now(),
                       attempts, MAX_ATTEMPTS, next_at, idem_key(event, payload)))
    return {"delivery_id": did, "status": status, "http_status": code, "detail": detail,
            "attempts": attempts, "next_retry_at": next_at}


def retry_pending(limit: int = 20) -> dict:
    """调度器调用：把到期的「待重试」再发一次，返回本轮结果。"""
    due = rows("SELECT d.*,w.url,w.secret FROM webhook_deliveries d "
               "LEFT JOIN outbound_webhooks w ON w.id=d.webhook_id "
               "WHERE d.status='待重试' AND d.next_retry_at<>'' AND d.next_retry_at<=? "
               "ORDER BY d.next_retry_at LIMIT ?", (now(), limit))
    out = []
    for d in due:
        if not d.get("url"):
            execute("UPDATE webhook_deliveries SET status='死信',detail='原 webhook 已删除' WHERE id=?",
                    (d["id"],))
            out.append({"id": d["id"], "status": "死信", "detail": "原 webhook 已删除"})
            continue
        payload = json.loads(d["payload"]).get("data") or {}
        r = deliver({"id": d["webhook_id"], "url": d["url"], "secret": d["secret"]},
                    d["event"], payload, delivery_id=d["id"])
        out.append({"id": d["id"], **r})
    return {"retried": len(out), "items": out}


def resend(delivery_id: int) -> dict:
    """人工重发（死信/历史失败）：不重置 attempts，避免「人工点一次就绕过上限」的误解。"""
    d = row("SELECT d.*,w.url,w.secret FROM webhook_deliveries d "
            "LEFT JOIN outbound_webhooks w ON w.id=d.webhook_id WHERE d.id=?", (delivery_id,))
    if not d:
        raise LookupError("投递记录不存在")
    if not d.get("url"):
        raise ValueError("原 webhook 已删除，无法重发")
    payload = json.loads(d["payload"]).get("data") or {}
    return deliver({"id": d["webhook_id"], "url": d["url"], "secret": d["secret"]},
                   d["event"], payload, delivery_id=delivery_id)


def emit_now(event: str, payload: dict) -> list:
    hooks = rows("SELECT * FROM outbound_webhooks WHERE event=? AND enabled=1", (event,))
    return [deliver(h, event, payload) for h in hooks]


def emit(event: str, payload: dict) -> None:
    """业务里调用的入口：有配置就后台发，没配置什么都不做。"""
    try:
        n = row("SELECT COUNT(*) c FROM outbound_webhooks WHERE event=? AND enabled=1", (event,))["c"]
        if not n:
            return
    except Exception:
        return
    threading.Thread(target=lambda: emit_now(event, payload), daemon=True).start()
