#!/usr/bin/env python3
"""自造「长文件分段识别」各形态的扫描件样本（2026-12-14，70 页油票漏 109 张）：公司、税号、地址、车牌、单号全是虚构的
（税号按泰国校验位生成，不对应真实主体），不含任何真实客户原件。每种形态一份 PDF（先排版、再按 150 dpi 栅格化成扫描件的样子）：

- ``dense``：12 页，每页 1–3 张油站税票（超过一段、一段内票多到一次输出写不完）
- ``crowded``：一页挤 40 张小票，后面一页 3 张（单独一页票很多）
- ``longinv``：一张 10 页、260 行明细的税票，后面一页 2 张小票（一张单跨很多页）
- ``blanks``：封面 + 中间两页空白，其余每页 3 张（空白页 / 封面）
- ``mixed``：每页一张税票 + 一张收据 + 一张报价单（一页混不同类型；报价单不录）
- ``rotated``：10 页每页 2–3 张，第 3、6 页横放，第 8 页倒放（横放 / 倒放）
- ``layouts``：12 页，前 6 页竖排小票、后 6 页横排表格式税票（前后版式不同）

写出 ``<out>/<形态>.pdf`` 与 ``<out>/expect.json``：``{编号: {"count": 要录的张数, "numbers": [单号…], "totals": {单号: 合计}}}``，
交 ``gate.py invoices --set dense`` 核张数，或本机实测脚本逐张核对。

用法：python3 scripts/claude-ocr/make_dense_sample.py <输出目录> [--shapes dense,crowded,…] [--seed 1214]
需要 pymupdf、Pillow 与一款泰文字体（默认 macOS Thonburi；``--font`` 指定）。
"""
import argparse
import io
import json
import random
from decimal import Decimal
from pathlib import Path

from PIL import Image

PRICE = Decimal("33.55")
SHAPES = ("dense", "crowded", "longinv", "blanks", "mixed", "rotated", "layouts")


def tax_id(rng, head="0105"):
    digits = [int(c) for c in head] + [rng.randrange(10) for _ in range(12 - len(head))]
    check = (11 - sum(d * (13 - i) for i, d in enumerate(digits)) % 11) % 10
    return "".join(map(str, digits + [check]))


SELLER = ("บริษัท ตัวอย่างพลังงาน จำกัด (มหาชน)", tax_id(random.Random(1)), "00123",
          "99 ถนนตัวอย่าง แขวงทดสอบ เขตทดสอบ กรุงเทพมหานคร 10999")
SHOP = ("ร้านสมมติวัสดุ", tax_id(random.Random(3), "3"), "88 ถนนจำลอง อำเภอเมือง จังหวัดนนทบุรี 11999")
BUYER = ("บริษัท สมมติขนส่ง จำกัด", tax_id(random.Random(2)), "00000",
         "1/2 หมู่ 3 ตำบลสมมติ อำเภอสมมติ จังหวัดปทุมธานี 12999")


def money(value):
    return f"{value:,.2f}"


def vat_of(total):
    return (total * 7 / 107).quantize(Decimal("0.01"))


def _rows(rows):
    return "".join(f"<p style='margin:0 0 2px 0'>{row}</p>" for row in rows)


def fuel_slip(number, liters, plate):
    total = (PRICE * liters).quantize(Decimal("0.01"))
    vat = vat_of(total)
    html = _rows([f"<b>{SELLER[0]}</b>", f"เลขประจำตัวผู้เสียภาษี {SELLER[1]} &nbsp; สาขาที่ {SELLER[2]}", SELLER[3],
                  "<b>ใบกำกับภาษี / ใบเสร็จรับเงิน &nbsp; TAX INVOICE</b>", f"TAX INV No. {number}",
                  "วันที่ 28/11/2026 &nbsp; เวลา 10:15", f"ลูกค้า {BUYER[0]}",
                  f"เลขประจำตัวผู้เสียภาษี {BUYER[1]} &nbsp; สาขาที่ {BUYER[2]}", BUYER[3], f"ทะเบียนรถ {plate}",
                  f"ดีเซล B7 &nbsp; {liters:.2f} L x {PRICE} &nbsp; {money(total)}",
                  f"มูลค่าสินค้า {money(total - vat)} &nbsp; ภาษีมูลค่าเพิ่ม 7% {money(vat)}", f"<b>รวมเงิน {money(total)} บาท</b>"])
    return html, total


def mini_slip(number, amount):
    vat = vat_of(amount)
    html = (f"<div style='font-size:5.5pt;line-height:1.15'><b>{SELLER[0]}</b><br>TAX ID {SELLER[1]} สาขา {SELLER[2]}<br>"
            f"ใบกำกับภาษีอย่างย่อ<br>No. {number}<br>28/11/2026<br>ดีเซล {money(amount - vat)}<br>VAT {money(vat)}<br>"
            f"<b>รวม {money(amount)}</b></div>")
    return html, amount


def receipt(number, amount):
    html = _rows([f"<b>{SHOP[0]}</b>", f"เลขประจำตัวผู้เสียภาษี {SHOP[1]}", SHOP[2], "<b>ใบเสร็จรับเงิน (RECEIPT)</b>",
                  f"เลขที่ {number} &nbsp; วันที่ 27/11/2026", f"ได้รับเงินจาก {BUYER[0]}",
                  f"ค่าอุปกรณ์สำนักงาน 1 ชุด &nbsp; {money(amount)}", f"<b>รวมเงิน {money(amount)} บาท</b>",
                  "(ไม่ได้จดทะเบียนภาษีมูลค่าเพิ่ม)"])
    return html, amount


def quotation(number, amount):
    return _rows([f"<b>{SHOP[0]}</b>", "<b>ใบเสนอราคา (QUOTATION)</b>", f"เลขที่ {number} &nbsp; วันที่ 26/11/2026",
                  f"เสนอ {BUYER[0]}", f"ชั้นวางเหล็ก 2 ชุด &nbsp; {money(amount)}", f"รวม {money(amount)} บาท",
                  "ยืนราคา 30 วัน"]), amount


def table_invoice(number, liters):
    total = (PRICE * liters).quantize(Decimal("0.01"))
    vat = vat_of(total)
    html = (f"<table style='width:100%;border-collapse:collapse' border='1'><tr><td colspan='4'><b>{SELLER[0]}</b> "
            f"&nbsp; Tax ID {SELLER[1]} &nbsp; Branch {SELLER[2]}</td></tr>"
            f"<tr><td>TAX INVOICE</td><td>{number}</td><td>Date</td><td>28-11-2026</td></tr>"
            f"<tr><td>Customer</td><td colspan='3'>{BUYER[0]} &nbsp; {BUYER[1]} ({BUYER[2]})</td></tr>"
            f"<tr><td>Item</td><td>Qty</td><td>Price</td><td>Amount</td></tr>"
            f"<tr><td>Diesel B7</td><td>{liters:.2f}</td><td>{PRICE}</td><td>{money(total)}</td></tr>"
            f"<tr><td colspan='3'>Before VAT / VAT 7%</td><td>{money(total - vat)} / {money(vat)}</td></tr>"
            f"<tr><td colspan='3'><b>Grand total</b></td><td><b>{money(total)}</b></td></tr></table>")
    return html, total


def long_invoice_pages(number, rows_total, per_page, rng):
    """一张跨多页的税票：每页印表头（第 n / N 页），明细分页，合计印在最后一页。"""
    lines = [(f"วัสดุก่อสร้าง รายการที่ {i + 1}", rng.randrange(1, 20), Decimal(rng.randrange(50, 900))) for i in range(rows_total)]
    total = sum(Decimal(q) * p for _n, q, p in lines)
    pages_n = (rows_total + per_page - 1) // per_page
    out = []
    for page in range(pages_n):
        chunk = lines[page * per_page:(page + 1) * per_page]
        body = "".join(f"<tr><td>{name}</td><td>{qty}</td><td>{money(price)}</td><td>{money(qty * price)}</td></tr>"
                       for name, qty, price in chunk)
        foot = ""
        if page == pages_n - 1:
            vat = vat_of(total)
            foot = (f"<p>มูลค่าสินค้า {money(total - vat)} &nbsp; ภาษีมูลค่าเพิ่ม 7% {money(vat)}</p>"
                    f"<p><b>รวมเงินทั้งสิ้น {money(total)} บาท</b></p>")
        out.append(f"<p><b>{SHOP[0]}</b> &nbsp; เลขประจำตัวผู้เสียภาษี {SHOP[1]}</p><p><b>ใบกำกับภาษี TAX INVOICE</b> &nbsp; "
                   f"เลขที่ {number} &nbsp; วันที่ 25/11/2026 &nbsp; หน้า {page + 1}/{pages_n}</p><p>ลูกค้า {BUYER[0]} "
                   f"{BUYER[1]}</p><table style='width:100%;font-size:7pt' border='1'>{body}</table>{foot}")
    return out, total


class Doc:
    def __init__(self, font_path):
        import pymupdf

        self.pymupdf = pymupdf
        self.css = f"@font-face {{font-family: th; src: url({Path(font_path).name});}} * {{font-family: th; font-size: 10.5pt;}}"
        self.archive = pymupdf.Archive(str(Path(font_path).parent))
        self.scans, self.numbers, self.totals = [], [], {}

    def page(self, boxes, rotate=0, rng=None):
        """``boxes``：[(html, 单号或 None, 合计)]，竖排成几块；``rotate``：栅格化后转几度（横放 / 倒放）。"""
        doc = self.pymupdf.open()
        page = doc.new_page(width=595, height=842)
        height = (842 - 40) / max(1, len(boxes))
        for n, (html, number, total) in enumerate(boxes):
            box = self.pymupdf.Rect(36, 20 + n * height, 559, 20 + (n + 1) * height - 8)
            page.draw_rect(box, width=0.8)
            page.insert_htmlbox(box + (8, 6, -8, -4), html, css=self.css, archive=self.archive)
            if number:
                self.numbers.append(number)
                self.totals[number] = str(total)
        self._scan(page, rotate, rng)

    def grid(self, cells, cols, rows):
        doc = self.pymupdf.open()
        page = doc.new_page(width=595, height=842)
        width, height = (595 - 30) / cols, (842 - 30) / rows
        for n, (html, number, total) in enumerate(cells):
            col, row = n % cols, n // cols
            box = self.pymupdf.Rect(15 + col * width, 15 + row * height, 15 + (col + 1) * width - 4, 15 + (row + 1) * height - 4)
            page.draw_rect(box, width=0.5)
            page.insert_htmlbox(box + (3, 2, -3, -2), html, css=self.css, archive=self.archive)
            self.numbers.append(number)
            self.totals[number] = str(total)
        self._scan(page, 0, None, dpi=200)

    def blank(self, text=""):
        doc = self.pymupdf.open()
        page = doc.new_page(width=595, height=842)
        if text:
            page.insert_htmlbox(self.pymupdf.Rect(60, 300, 535, 500), text, css=self.css, archive=self.archive)
        self._scan(page, 0, None)

    def _scan(self, page, rotate, rng, dpi=150):
        image = Image.open(io.BytesIO(page.get_pixmap(dpi=dpi, colorspace=self.pymupdf.csGRAY).tobytes("png")))
        tilt = (rng or random.Random(len(self.scans))).uniform(-0.6, 0.6)
        image = image.rotate(tilt, fillcolor=255)
        if rotate:
            image = image.rotate(rotate, expand=True, fillcolor=255)
        self.scans.append(image)

    def save(self, path):
        buffer = io.BytesIO()
        self.scans[0].save(buffer, "PDF", resolution=150, save_all=True, append_images=self.scans[1:])
        path.write_bytes(buffer.getvalue())


def build(shape, rng, font_path):
    doc, serial = Doc(font_path), [100]

    def number(prefix="TI9X1214A-2611-"):
        serial[0] += rng.randrange(1, 9)
        return f"{prefix}{serial[0]:06d}"

    def plate():
        return f"{rng.randrange(10, 99)}-{rng.randrange(1000, 9999)} ปทุมธานี"

    def fuel(count, rotate=0):
        boxes = []
        for _ in range(count):
            n = number()
            html, total = fuel_slip(n, Decimal(rng.randrange(20, 60)), plate())
            boxes.append((html, n, total))
        doc.page(boxes, rotate, rng)

    if shape == "dense":
        for _ in range(12):
            fuel(rng.choice((3, 3, 3, 3, 2, 1)))
    elif shape == "crowded":
        cells = []
        for _ in range(40):
            n = number("R9X-")
            html, total = mini_slip(n, Decimal(rng.randrange(200, 1500)))
            cells.append((html, n, total))
        doc.grid(cells, 5, 8)
        fuel(3)
    elif shape == "longinv":
        n = number("INV-L-")
        pages, total = long_invoice_pages(n, 260, 26, rng)
        for html in pages:
            doc.page([(html, None, total)], 0, rng)
        doc.numbers.append(n)
        doc.totals[n] = str(total)
        fuel(2)
    elif shape == "blanks":
        doc.blank("<p style='font-size:28pt;text-align:center'><b>เอกสารประกอบการบันทึกบัญชี</b></p>"
                  "<p style='text-align:center'>ใบกำกับภาษีค่าน้ำมัน เดือนพฤศจิกายน 2569</p>")
        for page in range(2, 13):
            doc.blank() if page in (5, 9) else fuel(3)
    elif shape == "mixed":
        for _ in range(9):
            n1, n2, n3 = number(), number("RC-"), number("QT-")
            html1, total1 = fuel_slip(n1, Decimal(rng.randrange(20, 60)), plate())
            html2, total2 = receipt(n2, Decimal(rng.randrange(300, 3000)))
            html3, total3 = quotation(n3, Decimal(rng.randrange(1000, 9000)))
            doc.page([(html1, n1, total1), (html2, n2, total2), (html3, None, total3)], 0, rng)
    elif shape == "rotated":
        for page in range(1, 11):
            fuel(rng.choice((2, 3)), rotate={3: 90, 6: 270, 8: 180}.get(page, 0))
    elif shape == "layouts":
        for _ in range(6):
            fuel(3)
        for _ in range(6):
            boxes = []
            for _ in range(2):
                n = number("TX-")
                html, total = table_invoice(n, Decimal(rng.randrange(20, 60)))
                boxes.append((html, n, total))
            doc.page(boxes, 0, rng)
    return doc


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--shapes", default=",".join(SHAPES))
    parser.add_argument("--seed", type=int, default=1214)
    parser.add_argument("--font", default="/System/Library/Fonts/Supplemental/Thonburi.ttc")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    expect_path = args.out / "expect.json"
    expect = json.loads(expect_path.read_text()) if expect_path.exists() else {}
    for shape in args.shapes.split(","):
        doc = build(shape, random.Random(f"{args.seed}-{shape}"), args.font)
        doc.save(args.out / f"{shape}.pdf")
        expect[shape] = {"count": len(doc.numbers), "pages": len(doc.scans), "numbers": doc.numbers, "totals": doc.totals}
        print(shape, len(doc.scans), "pages", len(doc.numbers), "documents")
    expect_path.write_text(json.dumps(expect, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
