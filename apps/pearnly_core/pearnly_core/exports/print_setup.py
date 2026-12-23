"""导出的 Excel 打印时不切栏（三个产品共用，12-24）：存盘前调一次 :func:`fit`。

openpyxl 存出来的表默认 A4 / Letter 纵向、不缩放，栏一多，右边几栏就落到别的页。规则只在这里：

- 纵向放得下的用纵向；放不下用横向，缩到一页宽；
- 一页宽要缩到 :data:`MIN_SCALE` 以下的（采购、销售记录几十栏），字小得看不清：用最少的几页宽，每页重复第一栏；
- 高度不限，每页重复表头。

只写打印设置，不动内容、栏宽和屏幕上的样子。交给程序读的文件（MR.ERP 导入）不用。
"""
from __future__ import annotations

from io import BytesIO
from math import ceil

A4 = "9"
WIDTH, HEIGHT = 8.27, 11.69      # A4，英寸
MIN_SCALE = 0.5
DEFAULT_COLUMN = 9.14            # 没设栏宽时的一栏（64 像素），按字符算
PIXELS, DPI = 7, 96              # 栏宽一个字符 7 像素


def _inches(sheet) -> float:
    """这张表打印出来有多宽（隐藏的、没内容的栏不算）。列号用换算，不取格子：取一下就会新建出空格子，把没内容的栏也算进来。"""
    from openpyxl.utils import column_index_from_string

    widths = {}
    for letter, dimension in sheet.column_dimensions.items():
        first = dimension.min or column_index_from_string(letter)
        for index in range(first, (dimension.max or first) + 1):
            widths[index] = 0 if dimension.hidden else (dimension.width if dimension.customWidth else DEFAULT_COLUMN)
    return sum(widths.get(index, DEFAULT_COLUMN) for index in range(1, sheet.max_column + 1)) * PIXELS / DPI


def fit(book, header=None) -> None:
    """给整本每一张表写上打印设置。``header``：每页重复的表头是第几行，或 ``(第一行, 最后一行)``；不给就是冻结窗格上面那一行，
    没冻结的不重复。"""
    from openpyxl.utils.cell import coordinate_to_tuple

    for sheet in book.worksheets:
        frozen = coordinate_to_tuple(sheet.freeze_panes)[0] - 1 if sheet.freeze_panes else 0
        first, last = header if isinstance(header, tuple) else (header or frozen,) * 2
        sides = sheet.page_margins.left + sheet.page_margins.right
        width = _inches(sheet)
        landscape = width > WIDTH - sides
        across = max(1, ceil(width * MIN_SCALE / (HEIGHT - sides))) if landscape else 1
        setup = sheet.page_setup
        setup.paperSize, setup.orientation = A4, "landscape" if landscape else "portrait"
        setup.fitToWidth, setup.fitToHeight = across, 0
        sheet.sheet_properties.pageSetUpPr = _fit_to_page(sheet)
        if first:
            sheet.print_title_rows = f"{first}:{last}"
        if across > 1:
            sheet.print_title_cols = "A:A"


def _fit_to_page(sheet):
    from openpyxl.worksheet.properties import PageSetupProperties

    found = sheet.sheet_properties.pageSetUpPr or PageSetupProperties()
    found.fitToPage = True
    return found


def fitted(content: bytes, header=1) -> bytes:
    """已经存成文件的（Frappe 的 ``make_xlsx``）：读回来补上再存。"""
    from openpyxl import load_workbook

    book = load_workbook(BytesIO(content))
    fit(book, header)
    output = BytesIO()
    book.save(output)
    return output.getvalue()
