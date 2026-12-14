#!/usr/bin/env python3
"""自造「每页几张小票 × 超过一段」的扫描件样本（2026-12-14，70 页油票漏 109 张）：A4 页上排 1–3 张虚构的油站税票，
公司、税号、地址、车牌全是虚构的（税号按泰国校验位生成，不对应真实主体），不含任何真实客户原件。
写出 ``<out>/dense-<页数>p.pdf`` 与 ``<out>/expect.json``（``{编号: 张数, …}``），交 ``gate.py invoices --set dense`` 核张数。

用法：python3 scripts/claude-ocr/make_dense_sample.py <输出目录> [--pages 12] [--seed 1214]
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


def tax_id(rng, head="0105"):
    digits = [int(c) for c in head] + [rng.randrange(10) for _ in range(12 - len(head))]
    check = (11 - sum(d * (13 - i) for i, d in enumerate(digits)) % 11) % 10
    return "".join(map(str, digits + [check]))


SELLER = ("บริษัท ตัวอย่างพลังงาน จำกัด (มหาชน)", tax_id(random.Random(1)), "00123",
          "99 ถนนตัวอย่าง แขวงทดสอบ เขตทดสอบ กรุงเทพมหานคร 10999")
BUYER = ("บริษัท สมมติขนส่ง จำกัด", tax_id(random.Random(2)), "00000",
         "1/2 หมู่ 3 ตำบลสมมติ อำเภอสมมติ จังหวัดปทุมธานี 12999")


def slip_html(number, liters, plate):
    total = (PRICE * liters).quantize(Decimal("0.01"))
    vat = (total * 7 / 107).quantize(Decimal("0.01"))
    rows = [f"<b>{SELLER[0]}</b>", f"เลขประจำตัวผู้เสียภาษี {SELLER[1]} &nbsp; สาขาที่ {SELLER[2]}", SELLER[3],
            "<b>ใบกำกับภาษี / ใบเสร็จรับเงิน &nbsp; TAX INVOICE</b>", f"TAX INV No. {number}", "วันที่ 28/11/2026 &nbsp; เวลา 10:15",
            f"ลูกค้า {BUYER[0]}", f"เลขประจำตัวผู้เสียภาษี {BUYER[1]} &nbsp; สาขาที่ {BUYER[2]}", BUYER[3], f"ทะเบียนรถ {plate}",
            f"ดีเซล B7 &nbsp; {liters:.2f} L x {PRICE} &nbsp; {total:,.2f}",
            f"มูลค่าสินค้า {total - vat:,.2f} &nbsp; ภาษีมูลค่าเพิ่ม 7% {vat:,.2f}", f"<b>รวมเงิน {total:,.2f} บาท</b>"]
    return "".join(f"<p style='margin:0 0 2px 0'>{row}</p>" for row in rows)


def build(out, pages, seed, font_path):
    """先用 pymupdf 排版（泰文要字形整形），再按 150 dpi 栅格化、轻微歪斜，拼成图片 PDF（扫描件的样子）。"""
    import pymupdf

    rng = random.Random(seed)
    css = f"@font-face {{font-family: th; src: url({Path(font_path).name});}} * {{font-family: th; font-size: 10.5pt;}}"
    archive = pymupdf.Archive(str(Path(font_path).parent))
    scans, count, serial = [], 0, 100
    for _page in range(pages):
        doc = pymupdf.open()
        page = doc.new_page(width=595, height=842)
        per = rng.choice((3, 3, 3, 3, 2, 1))
        for n in range(per):
            serial += rng.randrange(1, 9)
            box = pymupdf.Rect(36, 28 + n * 268, 559, 28 + n * 268 + 255)
            page.draw_rect(box, width=1)
            page.insert_htmlbox(box + (10, 8, -10, -6), slip_html(f"TI9X{seed}A-2611-{serial:06d}", Decimal(rng.randrange(20, 60)),
                                                                  f"{rng.randrange(10, 99)}-{rng.randrange(1000, 9999)} ปทุมธานี"),
                                css=css, archive=archive)
        image = Image.open(io.BytesIO(page.get_pixmap(dpi=150, colorspace=pymupdf.csGRAY).tobytes("png")))
        scans.append(image.rotate(rng.uniform(-0.6, 0.6), fillcolor=255))  # 扫描件的轻微歪斜
        count += per
    out.mkdir(parents=True, exist_ok=True)
    name = f"dense-{pages}p"
    buffer = io.BytesIO()
    scans[0].save(buffer, "PDF", resolution=150, save_all=True, append_images=scans[1:])
    (out / f"{name}.pdf").write_bytes(buffer.getvalue())
    expect_path = out / "expect.json"
    expect = json.loads(expect_path.read_text()) if expect_path.exists() else {}
    expect[name] = count
    expect_path.write_text(json.dumps(expect, indent=1))
    return name, count


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--pages", type=int, default=12)
    parser.add_argument("--seed", type=int, default=1214)
    parser.add_argument("--font", default="/System/Library/Fonts/Supplemental/Thonburi.ttc")
    args = parser.parse_args()
    print(*build(args.out, args.pages, args.seed, args.font))


if __name__ == "__main__":
    main()
