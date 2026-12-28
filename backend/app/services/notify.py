"""外发通道：真实发送邮件 / 群机器人 Webhook，不发假回执。

设计原则（V1.3）：
1. 通道只有三种状态：未配置（none）、邮件（smtp）、Webhook（webhook）；
2. 未配置时**不允许**把队列项标成「已发送」，只返回 not_configured，由调用方保持「待发送」；
3. 配置了就真发：SMTP 走 smtplib（支持 STARTTLS 与登录），Webhook 走 urllib POST（企微机器人 / 通用 JSON）；
4. 发送结果一律返回结构化结果（ok / detail / message_id），失败原因截断到 200 字，可直接写进推送记录给人看。
"""
import json
import logging
import smtplib
import ssl
import urllib.error
import urllib.request
from email.header import Header
from email.mime.text import MIMEText
from email.utils import formataddr, make_msgid

from ..core.db import get_setting

log = logging.getLogger(__name__)

CHANNELS = ("none", "smtp", "webhook")
SEND_TIMEOUT = 15
MAX_DETAIL = 200


def _s(key: str, default: str = "") -> str:
    return (get_setting(key, default) or "").strip()


def config() -> dict:
    """当前通道配置（密码不回显，只给是否已配置）。"""
    channel = _s("notify.channel", "none") or "none"
    if channel not in CHANNELS:
        channel = "none"
    pwd = _s("notify.smtp_password")
    return {
        "channel": channel,
        "smtp_host": _s("notify.smtp_host"),
        "smtp_port": _s("notify.smtp_port", "465"),
        "smtp_user": _s("notify.smtp_user"),
        "smtp_from": _s("notify.smtp_from"),
        "smtp_tls": _s("notify.smtp_tls", "1") or "1",
        "smtp_password_set": bool(pwd),
        "webhook_url": _s("notify.webhook_url"),
        "webhook_kind": _s("notify.webhook_kind", "wecom") or "wecom",
    }


def ready() -> tuple[bool, str]:
    """是否具备真实发送能力；返回 (可用, 不可用原因/通道名)。"""
    c = config()
    if c["channel"] == "none":
        return False, "未配置外发通道（系统设置 → 外发通道）"
    if c["channel"] == "smtp":
        if not (c["smtp_host"] and c["smtp_from"]):
            return False, "SMTP 未填发件服务器或发件邮箱"
        return True, f"邮件 SMTP · {c['smtp_host']}:{c['smtp_port']}"
    if not c["webhook_url"].startswith("http"):
        return False, "Webhook 地址为空或不是 http(s) 链接"
    kind = "企业微信群机器人" if c["webhook_kind"] == "wecom" else "通用 Webhook"
    return True, f"{kind} · {c['webhook_url'][:48]}"


def _clip(text: str) -> str:
    text = (text or "").replace("\n", " ").strip()
    return text[:MAX_DETAIL]


def _send_smtp(c: dict, target: str, subject: str, body: str) -> dict:
    if not target or "@" not in target:
        return {"ok": False, "channel": "smtp", "detail": f"收件邮箱不合法：{target or '空'}"}
    try:
        port = int(c["smtp_port"] or 465)
    except ValueError:
        return {"ok": False, "channel": "smtp", "detail": f"SMTP 端口不是数字：{c['smtp_port']}"}

    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = Header(subject, "utf-8")
    msg["From"] = formataddr((str(Header("AI 落地系统", "utf-8")), c["smtp_from"]))
    msg["To"] = target
    mid = make_msgid()
    msg["Message-ID"] = mid

    pwd = _s("notify.smtp_password")
    try:
        if port == 465:
            server = smtplib.SMTP_SSL(c["smtp_host"], port, timeout=SEND_TIMEOUT,
                                      context=ssl.create_default_context())
        else:
            server = smtplib.SMTP(c["smtp_host"], port, timeout=SEND_TIMEOUT)
        with server:
            if port != 465 and c["smtp_tls"] == "1":
                server.starttls(context=ssl.create_default_context())
            if c["smtp_user"] and pwd:
                server.login(c["smtp_user"], pwd)
            server.sendmail(c["smtp_from"], [target], msg.as_string())
        return {"ok": True, "channel": "smtp", "message_id": mid,
                "detail": f"{target} 已投递到 {c['smtp_host']}:{port}"}
    except Exception as e:                                    # 网络/认证/被拒收都要如实回报
        log.warning("smtp send failed: %s", e)
        return {"ok": False, "channel": "smtp", "detail": _clip(f"{type(e).__name__}: {e}")}


def _send_webhook(c: dict, target: str, subject: str, body: str) -> dict:
    url = c["webhook_url"]
    if c["webhook_kind"] == "wecom":
        payload = {"msgtype": "text",
                   "text": {"content": f"{subject}\n{body}" + (f"\n收件人：{target}" if target else "")}}
    else:
        payload = {"subject": subject, "body": body, "target": target}
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=SEND_TIMEOUT) as resp:
            raw = resp.read(2000).decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as e:
        return {"ok": False, "channel": "webhook",
                "detail": _clip(f"HTTP {e.code}: {e.read(300).decode('utf-8', 'replace')}")}
    except Exception as e:
        return {"ok": False, "channel": "webhook", "detail": _clip(f"{type(e).__name__}: {e}")}

    # 企微机器人成功返回 errcode:0；通用 webhook 只要 2xx 就算投递成功
    if c["webhook_kind"] == "wecom":
        try:
            got = json.loads(raw or "{}")
        except json.JSONDecodeError:
            return {"ok": False, "channel": "webhook", "detail": _clip(f"返回不是 JSON：{raw}")}
        if got.get("errcode") not in (0, None):
            return {"ok": False, "channel": "webhook",
                    "detail": _clip(f"errcode={got.get('errcode')} {got.get('errmsg', '')}")}
        return {"ok": True, "channel": "webhook", "detail": f"HTTP {status} errcode=0"}
    return {"ok": True, "channel": "webhook", "detail": f"HTTP {status}"}


def send(subject: str, body: str, target: str = "", prefer: str = "") -> dict:
    """按配置真实发送；未配置返回 not_configured，绝不返回假的成功。

    prefer：调用方希望的通道（如月报的「邮件」→ smtp、「微信」→ webhook），
    与当前配置不符时以配置为准，并在 detail 里说明实际用了哪条通道。
    """
    ok, info = ready()
    if not ok:
        return {"ok": False, "status": "not_configured", "channel": config()["channel"],
                "detail": info}
    c = config()
    if c["channel"] == "smtp":
        out = _send_smtp(c, target, subject, body)
    else:
        out = _send_webhook(c, target, subject, body)
    if prefer and prefer != out.get("channel"):
        out["detail"] = f"{out.get('detail', '')}（请求渠道 {prefer}，实际按配置走 {out.get('channel')}）"
    out["status"] = "sent" if out.get("ok") else "failed"
    return out
