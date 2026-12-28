"""第三方 CA 电子签适配层：把「内置轻签」升级成「带证书的电子合同」。

为什么这么设计：
- 真实厂商（e 签宝 / 法大大）都要企业资质、应用 ID 与密钥，用户还没给，代码不能假装接通。
  所以这里做成「可配置 + 标准 HMAC 协议 + 未配置诚实降级」：
  provider=none  → 走内置轻签（原有能力，不假装有证书）；
  provider=custom→ 自建签署网关或厂商代理，按本文件定义的 HMAC 协议对接（可本地起 mock 验证全链路）；
  provider=esign / fadada → 预留厂商适配位，请求/响应字段按对应开放平台文档映射，
                            拿到账号后只改 `_ADAPTERS` 里的字段名，不改业务层；
- 无论哪家，回调都必须验签后才回写状态，证据包（请求、响应、回调原文）落盘并记 sha256，
  出事时能自证「谁在什么时候签了什么」，这也是《电子签名法》可靠签名要的「可追溯」。
"""
import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.request

from ..core.config import DATA_DIR
from ..core.db import get_setting

PROVIDERS = ("none", "custom", "esign", "fadada")
EVIDENCE_DIR = os.path.join(DATA_DIR, "esign", "evidence")

_ADAPTERS = {
    "custom": {"create_path": "/v1/sign-tasks", "fetch_path": "/v1/sign-tasks/{id}",
               "id_key": "task_id", "url_key": "sign_url", "status_key": "status"},
    "esign": {"create_path": "/v3/signflows", "fetch_path": "/v3/signflows/{id}",
              "id_key": "signFlowId", "url_key": "shortUrl", "status_key": "signFlowStatus"},
    "fadada": {"create_path": "/2.0/signTask", "fetch_path": "/2.0/signTask/{id}",
               "id_key": "taskId", "url_key": "signUrl", "status_key": "taskStatus"},
}


def config() -> dict:
    return {
        "esign.provider": get_setting("esign.provider", "none") or "none",
        "esign.base_url": get_setting("esign.base_url", ""),
        "esign.app_id": get_setting("esign.app_id", ""),
        "esign.app_secret": get_setting("esign.app_secret", ""),
        "esign.callback_url": get_setting("esign.callback_url", ""),
    }


def ready() -> tuple[bool, str]:
    c = config()
    p = c["esign.provider"]
    if p not in PROVIDERS:
        return False, f"provider 只能是 {'/'.join(PROVIDERS)}"
    if p == "none":
        return False, "未接第三方 CA，当前使用内置轻电子签（姓名+手机尾号+同意勾选+IP/UA 留痕）"
    miss = [k for k in ("esign.base_url", "esign.app_id", "esign.app_secret") if not c[k]]
    if miss:
        return False, "第三方 CA 配置不全：缺 " + "、".join(miss)
    return True, f"已配置 {p}，地址 {c['esign.base_url']}"


def _sign(secret: str, ts: str, body: str) -> str:
    return hmac.new(secret.encode(), f"{ts}.{body}".encode(), hashlib.sha256).hexdigest()


def verify(raw: bytes, ts: str, signature: str) -> bool:
    c = config()
    if not c["esign.app_secret"]:
        return False
    return hmac.compare_digest(_sign(c["esign.app_secret"], ts, raw.decode("utf-8", "ignore")),
                               (signature or "").strip())


def _evidence(kind: str, key: str, data) -> dict:
    os.makedirs(EVIDENCE_DIR, exist_ok=True)
    safe = "".join(ch for ch in str(key) if ch.isalnum() or ch in "-_")[:60] or "unknown"
    path = os.path.join(EVIDENCE_DIR, f"{safe}-{kind}-{int(time.time())}.json")
    raw = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(raw)
    return {"path": path, "sha256": hashlib.sha256(raw.encode()).hexdigest(), "at": time.strftime("%Y-%m-%d %H:%M:%S")}


def _call(method: str, path: str, payload: dict | None = None) -> dict:
    c = config()
    url = c["esign.base_url"].rstrip("/") + path
    body = json.dumps(payload or {}, ensure_ascii=False, separators=(",", ":"))
    ts = str(int(time.time()))
    req = urllib.request.Request(url, data=body.encode() if method != "GET" else None, method=method,
                                 headers={"Content-Type": "application/json",
                                          "X-App-Id": c["esign.app_id"], "X-Timestamp": ts,
                                          "X-Signature": _sign(c["esign.app_secret"], ts, body)})
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        detail = e.read().decode()[:300]
        raise RuntimeError(f"第三方 CA 返回 {e.code}：{detail}")
    except Exception as e:
        raise RuntimeError(f"第三方 CA 连接失败：{e}")


def create_task(contract: dict, signer_name: str, signer_phone: str, biz_id: str) -> dict:
    """在厂商侧创建签署任务，返回 task_id / sign_url / 原始响应（用于证据）。"""
    c = config()
    p = c["esign.provider"]
    if p == "none":
        raise RuntimeError("未配置第三方 CA")
    ad = _ADAPTERS[p]
    payload = {"bizId": biz_id, "contractId": contract["id"], "title": f"服务合同 v{contract['version']}",
               "amount": contract["amount"], "signerName": signer_name,
               "signerPhone": signer_phone, "callbackUrl": c["esign.callback_url"] or "",
               "contractStart": contract["start_date"], "contractEnd": contract["end_date"]}
    resp = _call("POST", ad["create_path"], payload)
    data = resp.get("data") or resp
    task_id = str(data.get(ad["id_key"]) or data.get("taskId") or "")
    sign_url = str(data.get(ad["url_key"]) or data.get("signUrl") or "")
    if not task_id or not sign_url:
        raise RuntimeError(f"第三方 CA 响应缺少任务号或签署地址：{json.dumps(resp, ensure_ascii=False)[:200]}")
    ev = _evidence("create", task_id, {"request": payload, "response": resp})
    return {"task_id": task_id, "sign_url": sign_url, "status": str(data.get(ad["status_key"]) or "pending"),
            "evidence": ev}


def fetch_task(task_id: str) -> dict:
    c = config()
    p = c["esign.provider"]
    ad = _ADAPTERS.get(p) or _ADAPTERS["custom"]
    resp = _call("GET", ad["fetch_path"].format(id=task_id))
    return resp


def save_callback(task_id: str, raw: dict) -> dict:
    return _evidence("callback", task_id, raw)
