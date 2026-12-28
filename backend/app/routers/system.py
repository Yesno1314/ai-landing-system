import platform
import sys

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..ai import gateway
from ..core.config import DB_PATH
from ..core.db import get_db, get_setting, rows, set_setting
from ..services import kb_external as kb_ext, notify
from ..core.security import audit, current_user, require

router = APIRouter(prefix="/api", tags=["系统"])

EDITABLE = ["ai.provider", "ai.base_url", "ai.api_key", "ai.model_text", "ai.model_vision",
            "ai.timeout", "alert.contract_days", "alert.receivable_days", "org.name",
            "notify.channel", "notify.smtp_host", "notify.smtp_port", "notify.smtp_user",
            "notify.smtp_password", "notify.smtp_from", "notify.smtp_tls",
            "notify.webhook_url", "notify.webhook_kind",
            "kb.weknora_url", "kb.weknora_api_key", "kb.weknora_tenant_id",
            "kb.weknora_kb_ids", "kb.weknora_mode", "kb.weknora_topk",
            # V2.1：第三方 CA 电子签
            "esign.provider", "esign.base_url", "esign.app_id", "esign.app_secret",
            "esign.callback_url",
            # V2.1：备份异地同步
            "backup.remote_kind", "backup.remote_dir", "backup.remote_url",
            "backup.remote_token", "backup.remote_keep",
            # V2.3：发票查验通道
            "verify.provider", "verify.base_url", "verify.app_key"]


class SettingsIn(BaseModel):
    values: dict


@router.get("/health")
async def health():
    with get_db() as db:
        n = db.execute("SELECT COUNT(*) c FROM customers").fetchone()["c"]
    return {"status": "ok", "customers": n, "db": str(DB_PATH.name)}


@router.get("/system/settings")
async def get_settings(user: dict = Depends(require("admin"))):
    data = {k: get_setting(k, "") for k in EDITABLE}
    key = data.get("ai.api_key") or ""
    data["ai.api_key_set"] = bool(key)
    data["ai.api_key_masked"] = (key[:4] + "****" + key[-4:]) if len(key) >= 8 else ("已配置" if key else "")
    data["ai.api_key"] = ""          # 密钥永不回显
    # 外发通道：密码同样不回显，只给配置概览
    data.update(notify.config())
    data["notify.smtp_password"] = ""
    data["notify_ready"], data["notify_ready_note"] = notify.ready()
    # 外部知识源：API Key 同样不回显
    data.update(kb_ext.config())
    data["kb.weknora_api_key"] = ""
    data["kb_ready"], data["kb_ready_note"] = kb_ext.ready()
    # 第三方 CA 与异地备份：密钥/令牌不回显，只给是否已配置 + 可用性判断
    from ..services import backup as bk, esign_ca
    ca = esign_ca.config()
    ca_ok, ca_note = esign_ca.ready()
    data["esign.app_secret"] = ""
    data["esign.secret_set"] = bool(ca["esign.app_secret"])
    data["esign.ready"] = ca_ok
    data["esign.ready_note"] = ca_note
    data["esign.providers"] = list(esign_ca.PROVIDERS)
    from ..services import invoice_verify as iv
    data["verify.provider"] = iv.config()["provider"]
    data["verify.base_url"] = iv.config()["base_url"]
    data["verify.app_key"] = ""
    data["verify.key_set"] = bool(iv.config()["app_key"])
    data["verify.ready"], data["verify.ready_note"] = iv.ready()
    data["verify.providers"] = list(iv.PROVIDERS)
    rc = bk.remote_config()
    r_ok, r_note = bk.remote_ready(rc)
    data["backup.remote_token"] = ""
    data["backup.token_set"] = bool(rc["token"])
    data["backup.remote_ready"] = r_ok
    data["backup.remote_note"] = r_note
    return data


@router.put("/system/settings")
async def put_settings(body: SettingsIn, user: dict = Depends(require("admin"))):
    changed = []
    for k, v in body.values.items():
        if k not in EDITABLE:
            raise HTTPException(400, f"不支持的配置项：{k}")
        if k == "ai.provider" and v not in ("auto", "local", "openai"):
            raise HTTPException(400, "AI 策略只能是 auto/local/openai")
        if k == "notify.channel" and v not in ("none", "smtp", "webhook"):
            raise HTTPException(400, "外发通道只能是 none/smtp/webhook")
        if k == "notify.webhook_kind" and v not in ("wecom", "generic"):
            raise HTTPException(400, "Webhook 类型只能是 wecom/generic")
        if k == "esign.provider" and v not in ("none", "custom", "esign", "fadada"):
            raise HTTPException(400, "电子签通道只能是 none/custom/esign/fadada")
        if k == "backup.remote_kind" and v not in ("none", "dir", "http"):
            raise HTTPException(400, "异地备份类型只能是 none/dir/http")
        if k == "verify.provider" and v not in ("none", "custom"):
            raise HTTPException(400, "发票查验通道只能是 none/custom")
        set_setting(k, str(v))
        changed.append(k)
    audit(user, "修改系统配置", "settings", "", "、".join(changed))
    return {"ok": True, "changed": changed, "provider_now": gateway.provider_mode()}


@router.post("/system/settings/test")
async def test_ai(user: dict = Depends(require("admin"))):
    if not (get_setting("ai.base_url") and get_setting("ai.api_key")):
        raise HTTPException(400, "请先填写接口地址与 API Key")
    try:
        out = gateway._llm_chat([{"role": "user", "content": "只回复：OK"}],
                                get_setting("ai.model_text", ""), timeout=20)
        audit(user, "测试AI通道", "settings", "", out[:100])
        return {"ok": True, "reply": out[:200], "provider": gateway.provider_mode()}
    except Exception as e:
        raise HTTPException(400, f"连接失败：{e}")


class NotifyTestIn(BaseModel):
    target: str = ""
    text: str = ""


@router.post("/notify/test")
async def test_notify(body: NotifyTestIn | None = None,
                      user: dict = Depends(require("admin"))):
    """真实发一条测试消息：通道没配就明确报未配置，不伪造成功。"""
    ok, info = notify.ready()
    if not ok:
        raise HTTPException(400, info)
    body = body or NotifyTestIn()
    out = notify.send("AI 落地系统 · 外发通道测试",
                      body.text or "这是一条测试消息，收到说明外发通道已打通。", target=body.target)
    audit(user, "测试外发通道", "settings", "", f"{out.get('status')} {out.get('detail', '')[:80]}")
    if not out.get("ok"):
        raise HTTPException(502, f"发送失败：{out.get('detail')}")
    return {"ok": True, "channel": out.get("channel"), "detail": out.get("detail"),
            "message_id": out.get("message_id")}


@router.get("/system/info")
async def info(user: dict = Depends(current_user)):
    counts = {
        "customers": rows("SELECT COUNT(*) c FROM customers")[0]["c"],
        "invoices": rows("SELECT COUNT(*) c FROM invoices")[0]["c"],
        "transactions": rows("SELECT COUNT(*) c FROM transactions")[0]["c"],
        "receivables": rows("SELECT COUNT(*) c FROM receivables")[0]["c"],
        "reports": rows("SELECT COUNT(*) c FROM reports")[0]["c"],
        "leads": rows("SELECT COUNT(*) c FROM leads")[0]["c"],
        "contents": rows("SELECT COUNT(*) c FROM contents")[0]["c"],
        "users": rows("SELECT COUNT(*) c FROM users")[0]["c"],
        "files": rows("SELECT COUNT(*) c FROM files")[0]["c"],
        "audit_logs": rows("SELECT COUNT(*) c FROM audit_logs")[0]["c"],
        "ai_calls": rows("SELECT COUNT(*) c FROM ai_calls")[0]["c"],
    }
    return {"version": "2.3.0", "counts": counts,
            "python": sys.version.split()[0], "platform": platform.platform(),
            "db_size_kb": round(DB_PATH.stat().st_size / 1024, 1) if DB_PATH.exists() else 0,
            "org": get_setting("org.name", "")}
