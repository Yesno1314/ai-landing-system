"""生成两张电子发票样本（PDF / OFD），用于发票解析的自动化测试与手工演示。

样本不是真实发票，只是按常见票面版式排列的要素文本；号码、金额均为虚构。
用法：python3 scripts/make_invoice_samples.py  → backend/tests/fixtures/invoice_sample.pdf|ofd
"""
import io
import zipfile
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "backend" / "tests" / "fixtures"
OUT.mkdir(parents=True, exist_ok=True)

FIELDS = {
    "发票号码": "26312000000123456789",
    "开票日期": "2026年12月10日",
    "购买方": "济南恒信商贸有限公司",
    "销售方": "山东钢铁贸易有限公司",
    "金额": "1,000.00",
    "税额": "130.00",
    "价税合计": "1,130.00",
}

LINES = [
    "电子发票（增值税专用发票）",
    f"发票号码：{FIELDS['发票号码']}",
    f"开票日期：{FIELDS['开票日期']}",
    "购买方信息",
    f"名称：{FIELDS['购买方']}",
    "统一社会信用代码/纳税人识别号：91370100MA3CXXXXXX",
    "销售方信息",
    f"名称：{FIELDS['销售方']}",
    "统一社会信用代码/纳税人识别号：91371200MA3DYYYYYY",
    "项目名称　规格型号　单位　数量　单价　金额　税率/征收率　税额",
    "钢材　HRB400　吨　10　100　1,000.00　13%　130.00",
    "合计　¥1,000.00　¥130.00",
    "价税合计（大写）壹仟壹佰叁拾圆整　（小写）¥1,130.00",
    "开票人：王敏",
]


def make_pdf() -> Path:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    p = OUT / "invoice_sample.pdf"
    c = canvas.Canvas(str(p), pagesize=A4)
    c.setFont("STSong-Light", 11)
    y = 790
    for line in LINES:
        c.drawString(48, y, line)
        y -= 26
    c.showPage()
    c.save()
    return p


RED_LINES = [
    "电子发票（增值税专用发票）· 红字发票",
    "发票号码：26312000000123456790",
    "开票日期：2026年12月18日",
    "购买方信息",
    "名称：济南恒信商贸有限公司",
    "销售方信息",
    "名称：山东钢铁贸易有限公司",
    "项目名称　规格型号　单位　数量　单价　金额　税率/征收率　税额",
    "钢材　HRB400　吨　-10　100　-1,000.00　13%　-130.00",
    "合计　¥-1,000.00　¥-130.00",
    "价税合计（大写）负壹仟壹佰叁拾圆整　（小写）¥-1,130.00",
    "开具红字发票原因：销售折让",
    "开票人：王敏",
]

VOID_LINES = [
    "电子发票（增值税普通发票）　作废",
    "发票号码：26312000000123456791",
    "开票日期：2026年12月19日",
    "购买方信息",
    "名称：济南恒信商贸有限公司",
    "销售方信息",
    "名称：山东钢铁贸易有限公司",
    "金额　¥500.00　税额　¥65.00",
    "价税合计（小写）¥565.00",
    "开票人：王敏",
]


def _draw(name: str, lines: list[str]) -> Path:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    p = OUT / name
    c = canvas.Canvas(str(p), pagesize=A4)
    c.setFont("STSong-Light", 11)
    y = 790
    for line in lines:
        c.drawString(48, y, line)
        y -= 26
    c.showPage()
    c.save()
    return p


def make_special() -> tuple[Path, Path]:
    """红冲票与作废票各一张，用于红冲识别与入账拦截的回归。"""
    return _draw("invoice_red.pdf", RED_LINES), _draw("invoice_void.pdf", VOID_LINES)


def make_ofd() -> Path:
    """最小可解析的 OFD：zip 包 + Content.xml 里的 ofd:TextCode 文本节点。"""
    p = OUT / "invoice_sample.ofd"
    texts = "\n".join(
        f'<ofd:TextCode X="20" Y="{800 - i * 26}">{line}</ofd:TextCode>' for i, line in enumerate(LINES))
    content = f"""<?xml version="1.0" encoding="UTF-8"?>
<ofd:Page xmlns:ofd="http://www.ofdspec.org/2016">
  <ofd:Content>
    <ofd:Layer ID="1">
      {texts}
    </ofd:Layer>
  </ofd:Content>
</ofd:Page>"""
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("OFD.xml", '<?xml version="1.0" encoding="UTF-8"?><ofd:OFD/>')
        z.writestr("Doc_0/Document.xml", '<?xml version="1.0" encoding="UTF-8"?><ofd:Document/>')
        z.writestr("Doc_0/Pages/Page_0/Content.xml", content)
    return p


if __name__ == "__main__":
    a = make_pdf()
    b = make_ofd()
    c, d = make_special()
    for f in (a, b, c, d):
        print("生成：", f, f.stat().st_size, "字节")
