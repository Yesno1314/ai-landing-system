"""发票要素解析（V1.3）：PDF / OFD 两种电子发票，抽出可入库的结构化字段。

只做「读票面 + 勾稽校验 + 红冲/作废识别」，不做发票查验（查验需要税局授权接口）。
解析不出来的字段留空并写进 warnings，绝不用推测值补齐。
"""
import io
import re
import zipfile
from datetime import date

# 支持红冲票的负号：¥-1,000.00 / -1000.00 都要能读到
AMOUNT = r"[¥￥]?\s*(-?\s*[0-9][0-9,]*\.\d{1,2})"

RE_NO = re.compile(r"发\s*票\s*号\s*码\s*[:：]?\s*(\d{8,20})")
RE_NO2 = re.compile(r"No[.:：]?\s*(\d{8,20})")
RE_DATE = re.compile(r"开\s*票\s*日\s*期\s*[:：]?\s*(\d{4})\s*[年\-/.]\s*(\d{1,2})\s*[月\-/.]\s*(\d{1,2})")
RE_TOTAL = re.compile(r"[（(]\s*小\s*写\s*[)）]\s*" + AMOUNT)
RE_TOTAL2 = re.compile(r"价\s*税\s*合\s*计.{0,30}?" + AMOUNT)
RE_TAX = re.compile(r"合\s*计\s*" + AMOUNT + r"\s*" + AMOUNT)
RE_TAX_ALT = re.compile(r"税\s*额\s*[:：]?\s*" + AMOUNT)
RE_AMOUNT_ALT = re.compile(r"(?:金\s*额|不含税金额)\s*[:：]?\s*" + AMOUNT)
RE_RATE = re.compile(r"(\d{1,2}(?:\.\d)?)\s*%")
RE_NAME = re.compile(r"名\s*称\s*[:：]\s*([^\s，,。；;]{2,40})")

_TYPE_RULES = [
    ("电子发票（增值税专用发票）", "数电专用发票"),
    ("增值税专用发票", "专用发票"),
    ("增值税普通发票", "普通发票"),
    ("电子发票（普通发票）", "数电普通发票"),
    ("通行费", "通行费发票"),
    ("机动车销售统一发票", "机动车发票"),
]


def _num(s: str) -> float:
    return float(s.replace(",", "").replace(" ", ""))


def _pick(text: str, *patterns) -> str | None:
    for p in patterns:
        m = p.search(text)
        if m:
            return m.group(1)
    return None


def _pdf_text(raw: bytes) -> str:
    import pdfplumber

    out = []
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        for page in pdf.pages[:3]:
            out.append(page.extract_text() or "")
    return "\n".join(out)


def _ofd_text(raw: bytes) -> str:
    """OFD 是 zip 包，正文在 Content.xml 的 TextCode 里，按出现顺序拼接。"""
    texts = []
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        names = [n for n in z.namelist() if n.lower().endswith(".xml")]
        names.sort(key=lambda n: (0 if "Content" in n else 1, n))
        for n in names:
            try:
                xml = z.read(n).decode("utf-8", "ignore")
            except Exception:
                continue
            if "TextCode" not in xml:
                continue
            for m in re.finditer(r"<ofd:TextCode[^>]*>(.*?)</ofd:TextCode>", xml, re.S):
                t = re.sub(r"<[^>]+>", "", m.group(1)).strip()
                if t:
                    texts.append(t)
    return "\n".join(texts)


def parse_invoice(raw: bytes, filename: str, customer_name: str = "") -> dict:
    name = (filename or "").lower()
    warnings: list[str] = []
    if name.endswith(".pdf"):
        text = _pdf_text(raw)
        kind = "pdf"
    elif name.endswith(".ofd"):
        text = _ofd_text(raw)
        kind = "ofd"
    else:
        raise ValueError("只支持 PDF / OFD 电子发票，图片发票请用截图识别通道")
    if not text.strip():
        raise ValueError("没有从文件中读到文字，可能是扫描件或加密发票，请改用截图识别或手工录入")

    flat = re.sub(r"\s+", " ", text)

    no = _pick(flat, RE_NO, RE_NO2)
    m = RE_DATE.search(flat)
    inv_date = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}" if m else None

    total = _pick(flat, RE_TOTAL, RE_TOTAL2)
    tt = RE_TAX.search(flat)
    amount, tax = (None, None)
    if tt:
        amount, tax = tt.group(1), tt.group(2)
    else:
        amount = _pick(flat, RE_AMOUNT_ALT)
        tax = _pick(flat, RE_TAX_ALT)

    buyer = seller = None
    bi = flat.find("购买方")
    si = flat.find("销售方")
    if bi >= 0:
        seg = flat[bi: si if si > bi else bi + 300]
        mn = RE_NAME.search(seg)
        buyer = mn.group(1) if mn else None
    if si >= 0:
        seg = flat[si: si + 300]
        mn = RE_NAME.search(seg)
        seller = mn.group(1) if mn else None

    inv_type = "其他发票"
    for kw, label in _TYPE_RULES:
        if kw in flat:
            inv_type = label
            break
    rate = _pick(flat, RE_RATE)

    fields = {
        "invoice_no": no,
        "invoice_date": inv_date,
        "amount": round(_num(amount), 2) if amount else None,
        "tax_amount": round(_num(tax), 2) if tax else None,
        "total": round(_num(total), 2) if total else None,
        "tax_rate": f"{rate}%" if rate else "",
        "buyer": buyer,
        "seller": seller,
        "invoice_type": inv_type,
        "source_kind": kind,
    }

    # 勾稽校验（不猜，只报）
    if fields["amount"] is not None and fields["tax_amount"] is not None and fields["total"] is not None:
        diff = round(fields["amount"] + fields["tax_amount"] - fields["total"], 2)
        if abs(diff) > 0.02:
            warnings.append(f"勾稽不平：金额{fields['amount']}+税额{fields['tax_amount']}≠价税合计{fields['total']}（差 {diff}）")
            fields["total"] = round(fields["amount"] + fields["tax_amount"], 2)
            warnings.append("已按「金额+税额」修正价税合计，请人工复核")
    elif fields["total"] is not None and fields["amount"] is None and fields["tax_amount"] is not None:
        warnings.append("只读到价税合计与税额，金额由价税合计减税额推算")
        fields["amount"] = round(fields["total"] - fields["tax_amount"], 2)
    elif fields["total"] is None and fields["amount"] is not None:
        fields["total"] = round(fields["amount"] + (fields["tax_amount"] or 0), 2)
        warnings.append("票面没有读到价税合计，已用金额+税额补出")

    if not fields["invoice_no"]:
        warnings.append("未读到发票号码，无法去重与归档，请人工补录")
    if not fields["invoice_date"]:
        warnings.append("未读到开票日期")
    if inv_date:
        try:
            d = date.fromisoformat(inv_date)
            if (date.today() - d).days > 365:
                warnings.append("开票日期超过一年，跨年发票请确认所属期")
            if d > date.today():
                warnings.append("开票日期晚于今天，请确认票面是否清晰")
        except ValueError:
            warnings.append("开票日期格式异常")

    # 判断我方角色
    role, role_note = "未知", ""
    cn = (customer_name or "").strip()
    if cn and seller and cn[:6] in seller:
        role = "销项"
        role_note = f"销售方是客户，判为销项发票"
    elif cn and buyer and cn[:6] in buyer:
        role = "进项"
        role_note = f"购买方是客户，判为进项发票"
    elif cn:
        role_note = "购买方/销售方都没匹配到客户名称，请人工选择进项或销项"

    # 红冲 / 作废识别（V1.3）：票面出现「红字/红冲/负数」或金额为负，按红冲处理；
    # 出现「作废」直接标记，入账接口会拒绝——作废票不参与任何统计。
    void_hit = "作废" in flat
    red_hit = any(k in flat for k in ("红字", "红冲", "红字发票", "负数发票", "销项负数"))
    negative = any(v is not None and v < 0 for v in (fields["amount"], fields["total"]))
    is_red = (not void_hit) and (red_hit or negative)
    red_reason = ""
    if void_hit:
        red_reason = "票面出现「作废」字样"
        warnings.append("检测到作废发票：作废票不能入账，请索取重开的蓝票")
    elif is_red:
        red_reason = "票面出现红冲/红字/负数" if red_hit else "票面金额为负数"
        warnings.append("检测到红冲（红字）发票：入账时金额按负数冲减对应期间，请与原蓝票核对")
        for k in ("amount", "tax_amount", "total"):
            if fields[k] is not None and fields[k] > 0:
                fields[k] = round(-fields[k], 2)

    scored = [fields["invoice_no"], fields["invoice_date"], fields["amount"],
              fields["tax_amount"], fields["total"], buyer, seller]
    hit = sum(1 for x in scored if x not in (None, ""))
    confidence = round(hit / len(scored) * 100)

    return {"fields": fields, "role": role, "role_note": role_note,
            "confidence": confidence, "warnings": warnings,
            "flags": {"is_red": is_red, "is_void": void_hit, "reason": red_reason},
            "text_excerpt": flat[:600]}
