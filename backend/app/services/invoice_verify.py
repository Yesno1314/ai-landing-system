"""发票真伪查验（V2.3 / M17-04）。

诚实边界（很重要，文档和界面都要写）：
- **没有税局直连**。国家税务总局全国增值税发票查验平台要人工/验证码逐张查，且禁止批量抓取；
  要自动查只有两条路：① 官方/授权服务商（航信、百望、票根等）的查验 API，需企业资质与额度；
  ② 客户自己上传「已查验截图」。这两条都属于外部前提，本版本不假设已有。
- 所以这里做的是**可本地验证的三层校验**：
  1) 票面自检：发票号码位数（8 位老版 / 20 位全电）、金额>0、税率区间、开票日期不晚于今天；
  2) 库内查重：同客户同票号是否已入账、金额是否一致（防重复报销）；
  3) 可选外部网关：settings 里配了 `verify.provider=custom` + 地址/密钥，就调对方接口，
     把对方返回的状态原样落库（provider 字段写明是谁查的）。
- 结论分三档：`本地校验通过` / `存在风险` / `外部查验通过` / `无法查验`，**绝不写「真票」**，
  因为本地规则无法证明票面是真的。
"""
import datetime as dt
import json

from ..core.db import now, row, rows
from ..core.db import get_setting

PROVIDERS = ("none", "custom")
STATUS_OK = "本地校验通过"
STATUS_RISK = "存在风险"
STATUS_EXT = "外部查验通过"
STATUS_UNKNOWN = "无法查验"


def config() -> dict:
    return {"provider": get_setting("verify.provider", "none") or "none",
            "base_url": get_setting("verify.base_url", "") or "",
            "app_key": get_setting("verify.app_key", "") or ""}


def ready() -> tuple[bool, str]:
    c = config()
    if c["provider"] == "none":
        return False, "未配置外部查验通道，只做本地校验（票面自检 + 库内查重）"
    if not c["base_url"]:
        return False, "已选外部查验但没填接口地址"
    return True, f"外部查验通道：{c['base_url']}"


def _bad_date(d: str) -> bool:
    try:
        dt.date.fromisoformat((d or "")[:10])
        return dt.date.fromisoformat((d or "")[:10]) > dt.date.today()
    except Exception:
        return False


def local_check(data: dict, customer_id: int = 0, exclude_invoice_id: int = 0) -> dict:
    errors, warns, notes = [], [], []
    no = (data.get("invoice_no") or "").strip()
    if not no:
        warns.append("没有发票号码，无法查重")
    elif not no.isdigit():
        errors.append("发票号码应为纯数字")
    elif len(no) not in (8, 20):
        warns.append(f"发票号码 {len(no)} 位，常见为 8 位（老版）或 20 位（全电）")
    amount = data.get("amount")
    if amount in (None, ""):
        errors.append("缺金额")
    else:
        try:
            if float(amount) <= 0:
                errors.append("金额必须大于 0")
        except Exception:
            errors.append("金额不是数字")
    tax = data.get("tax_amount")
    if tax not in (None, ""):
        try:
            if float(tax) < 0:
                errors.append("税额不能为负（红冲票应走红字流程）")
            if float(amount or 0) and abs(float(tax)) > abs(float(amount or 0)):
                errors.append("税额大于金额，票面不合逻辑")
        except Exception:
            errors.append("税额不是数字")
    if _bad_date(data.get("invoice_date") or ""):
        errors.append("开票日期晚于今天")
    if no and customer_id:
        dup = rows("SELECT id,period,amount,invoice_date FROM invoices WHERE customer_id=? "
                   "AND invoice_no=? AND id<>?", (customer_id, no, exclude_invoice_id))
        if dup:
            d0 = dup[0]
            if amount not in (None, "") and abs(float(d0["amount"] or 0) - float(amount)) > 0.01:
                errors.append(f"同票号已入账但金额不一致（已入账 {d0['amount']}，本次 {amount}）")
            else:
                warns.append(f"同票号已入账（发票 {d0['id']}，期间 {d0['period']}），疑似重复提交")
    if not errors and not warns:
        notes.append("票面自检与库内查重均未发现问题")
    return {"errors": errors, "warnings": warns, "notes": notes}


def _external(data: dict) -> dict:
    import urllib.request
    c = config()
    body = json.dumps({"invoice_no": data.get("invoice_no"), "invoice_date": data.get("invoice_date"),
                       "amount": data.get("amount"), "tax_amount": data.get("tax_amount"),
                       "tax_no": data.get("tax_no", "")}, ensure_ascii=False).encode()
    req = urllib.request.Request(c["base_url"], data=body, method="POST",
                                 headers={"Content-Type": "application/json",
                                          "Authorization": f"Bearer {c['app_key']}"})
    with urllib.request.urlopen(req, timeout=6) as r:
        j = json.loads((r.read() or b"{}").decode("utf-8", "ignore") or "{}")
    return {"status": j.get("status") or j.get("result") or "",
            "message": j.get("message") or j.get("msg") or "", "raw": j}


def verify(data: dict, customer_id: int = 0, exclude_invoice_id: int = 0) -> dict:
    loc = local_check(data, customer_id, exclude_invoice_id)
    provider = "本地规则"
    risky = bool(loc["errors"]) or any(w.startswith("同票号") for w in loc["warnings"])
    status = STATUS_RISK if risky else STATUS_OK
    detail = loc["errors"] + loc["warnings"] + loc["notes"]
    ok, note = ready()
    if ok:
        try:
            ext = _external(data)
            provider = config()["base_url"]
            st = str(ext["status"])
            if loc["errors"]:
                status = STATUS_RISK
                detail = loc["errors"] + [f"外部通道返回：{st} {ext['message']}"]
            elif st in ("true", "True", "ok", "OK", "正常", "一致", "通过"):
                status = STATUS_EXT
                detail = loc["warnings"] + [f"外部通道：{ext['message'] or '查验通过'}"]
            elif st in ("false", "False", "不一致", "作废", "查无此票"):
                status = STATUS_RISK
                detail = loc["warnings"] + [f"外部通道：{ext['message'] or st}"]
            else:
                status = STATUS_UNKNOWN
                detail = loc["warnings"] + [f"外部通道返回未识别状态：{st} {ext['message']}"]
        except Exception as e:
            status = STATUS_UNKNOWN if not loc["errors"] else STATUS_RISK
            detail = loc["errors"] + loc["warnings"] + [f"外部查验失败：{type(e).__name__}：{str(e)[:160]}"]
    return {"status": status, "provider": provider,
            "detail": "；".join([d for d in detail if d])[:800],
            "errors": loc["errors"], "warnings": loc["warnings"],
            "checked_at": now(), "external_ready": ok, "external_note": note}


def persist(invoice_id: int, r: dict) -> None:
    from ..core.db import execute
    execute("UPDATE invoices SET verify_status=?,verify_provider=?,verify_detail=?,"
            "verified_at=? WHERE id=?",
            (r["status"], r["provider"], r["detail"], r["checked_at"], invoice_id))


def verify_invoice(invoice_id: int) -> dict:
    inv = row("SELECT * FROM invoices WHERE id=?", (invoice_id,))
    if not inv:
        raise LookupError("发票不存在")
    r = verify(inv, inv["customer_id"], invoice_id)
    persist(invoice_id, r)
    return {**r, "invoice_id": invoice_id}
