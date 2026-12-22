"""网页打印同一个打印格式出 PDF（CC 引导「打印」放进对话用；单据卡与库存四单卡同一个写法）。

框架原生 `printview.get_html_and_style`（查读权限、跑 `before_print`，即网页打印同一条），样式内联后交 `get_pdf`（同凭证、收发存报表的
出 PDF 写法：不引站点资源地址，容器里解析不到自己的域名也能出）。写法取自单据卡原来的私有函数，提成公用：单据卡
（`express.guide_pending._print`）与库存单卡（`inventory.stock_guide`）都调这里，不各留一份。

外面套一层 `print-format`（同原生打印页 `printview.html`）：版面样式全写在这个类下面，少了它出来的 PDF 一点版式都没有（12-22 前 CC 打印就是这样）。
"""
from __future__ import annotations

import frappe
from frappe import _

PDF = "application/pdf"


def format_pdf(doctype, name, print_format) -> bytes:
    from frappe.utils.pdf import get_pdf
    from frappe.www.printview import get_html_and_style

    found = get_html_and_style(doctype, name, print_format)
    if not found.get("html"):
        frappe.throw(_("Not found"), frappe.DoesNotExistError)
    return get_pdf(f'<!DOCTYPE html><html><head><meta charset="utf-8"><style>{found.get("style") or ""}</style></head>'
                   f'<body><div class="print-format">{found["html"]}</div></body></html>')
