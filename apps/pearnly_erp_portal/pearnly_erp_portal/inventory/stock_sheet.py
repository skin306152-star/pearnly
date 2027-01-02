"""库存页「导出」出的 Excel：在库一览（列同原来的 CSV），可带每件物料的图片与最新库存卡（用户 2027-01-02）。

- 不带图：`file`，照共用导出（`exports.service`）。带图：`step`，一律分段在后台做（`exports.stepped`），一张图要去原件层取，边取边写进磁盘。
- 行与权限同库存页（`api.stock_export_rows`）；图只取挂在**这件物料名下**的文件：那一格里可以填任何地址，填了别处的文件地址也拿不到它的图。
- 表里放小图；点图打开库存页看大图，要登录、看得到这件物料才看得到。同一件在几个仓各占一行，图只存一份。
- 一张坏图、已被清理的那一格写明读不出；存放处连不上就整份不成，不给少了图却不说的文件。做到一半图被换掉的，取换上的那张。
"""
from __future__ import annotations

import os
import zipfile
from urllib.parse import quote

import frappe
from frappe import _

from pearnly_core.exports import packing, picture_sheet

PICTURES = (("image_url", "product.field.image"), ("stock_card", "stock.card.title"))  # 物料上的格 → 列头
CHUNK = 500      # 一条查询查几件物料
BATCH = 40       # 一次取几张小图
SIZE = 30_000    # 一张小图约多大（480 长边实测平均 28 KB）：开工前看磁盘够不够
FILENAME = "stock.xlsx"
CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
HERE = "pearnly_erp_portal.inventory.stock_sheet."
LINK = "/desk/pearnly-inventory?photo="
UNREAD = "That photo could not be read"


def file(**kwargs) -> bytes:
    """不带图的那一份。"""
    import io

    from pearnly_erp_portal.inventory import api

    out = io.BytesIO()
    _book([api.stock_export_line(row) for row in api.stock_export_rows(**kwargs)]).save(out)
    return out.getvalue()


def step(args, state, path, more):
    """带图的那一份（``args`` 同 `company_export`：哪家公司、弹窗里的几格；``limit``：最大多少字节，放进对话的才有）。"""
    from pearnly_erp_portal.masters import company as companies

    with companies.acting(args.get("company")):
        if not state:
            return _begin(args.get("args") or {}, path), False
        packing.rewind(path, state)
        with zipfile.ZipFile(path, "a", zipfile.ZIP_STORED) as pack:
            while state["at"] < state["total"] and more(state["at"]):
                chunk = state["files"][state["at"]:state["at"] + BATCH]
                for number, picture in enumerate(_read(chunk), state["at"]):  # loop-query: 一批至多 BATCH 张，一批几条查询
                    state["sizes"].append(picture_sheet.add(pack, number, picture) if picture else None)
                    state["bytes"] = max(0, state["bytes"] - SIZE)
                state["at"] += len(chunk)
                _fits(pack.start_dir, args)
            done = state["at"] >= state["total"]
            if done:
                _finish(pack, state)
            cut = packing.end(pack)
        if done:
            _fits(os.path.getsize(path), args)
            return {"filename": FILENAME}, True
        return packing.remember(path, state, cut), False


def _fits(size, args):
    limit = args.get("limit")
    if limit and size > limit:
        frappe.throw(_("The file is over {0} MB and cannot be added to this conversation. Choose one warehouse, or export it from the {1} page.")
                     .format(limit // 1024 ** 2, _("nav.inventory")))


def _begin(kwargs, path) -> dict:
    from pearnly_erp_portal.inventory import api

    rows = api.stock_export_rows(**kwargs)
    files, at = [], {}
    for product, held in _pictures([row["product"] for row in rows]).items():
        for field, _label in PICTURES:
            if held.get(field):
                at[product, field] = len(files)
                files.append([*held[field], product, field])
    lines = [[api.stock_export_line(row), [at.get((row["product"], field)) for field, _label in PICTURES]] for row in rows]
    with zipfile.ZipFile(path, "a", zipfile.ZIP_STORED) as pack:
        cut = packing.end(pack)
    return packing.remember(path, {"at": 0, "total": len(files), "files": files, "lines": lines, "sizes": [], "bytes": len(files) * SIZE}, cut)


def _pictures(products) -> dict:
    """``{物料: {格: (File 名, 地址)}}``：格里填着、又真挂在这件名下的。"""
    products, out = list(dict.fromkeys(products)), {}
    for start in range(0, len(products), CHUNK):
        names = products[start:start + CHUNK]
        held = {(row.attached_to_name, row.file_url): row.name for row in frappe.get_all(  # loop-query: 一批 CHUNK 件一条  # bounded: 这一批的
            "File", filters={"attached_to_doctype": "ERP Product", "attached_to_name": ["in", names]},
            fields=["name", "file_url", "attached_to_name"], limit_page_length=0)}
        for row in frappe.get_all("ERP Product", filters={"name": ["in", names]},  # loop-query: 同上  # bounded: 同上
                                  fields=["name", *(field for field, _label in PICTURES)], limit_page_length=0):
            out[row.name] = {field: (held[row.name, row[field]], row[field]) for field, _label in PICTURES if (row.name, row[field]) in held}
    return out


def _read(chunk) -> list:
    """一批小图（JPEG）；读不出的是 ``None``。取不到的再看一次物料现在是哪张：做到一半时可能换过。"""
    found = _small([item[0] for item in chunk])
    gone = [item for item in chunk if not found.get(item[0])]
    if gone:
        now = _pictures([product for _name, _url, product, _field in gone])
        for item in gone:
            item[:2] = (now.get(item[2]) or {}).get(item[3]) or item[:2]
        found.update(_small([item[0] for item in gone if item[0] not in found]))
    return [found.get(item[0]) for item in chunk]


def _small(names) -> dict:
    from pearnly_core.originals import registered

    try:
        return packing.patiently(lambda: registered.small_pictures(names)) if names else {}
    except Exception:
        frappe.logger("pearnly.exports").warning("stock pictures unreachable", exc_info=True)
        frappe.throw(_("The pictures could not be read. Please try again shortly."))


def _finish(pack, state):
    from openpyxl.styles import Alignment

    placed, unread = [], []
    for row, (_values, pictures) in enumerate(state["lines"], 2):
        for column, number in enumerate(pictures, 1):
            if number is not None:
                (placed if state["sizes"][number] else unread).append((row, column, number))
    links = {number: frappe.utils.get_url(LINK + quote(url, safe="/")) for number, (_name, url, _product, _field) in enumerate(state["files"])}
    book = _book([values for values, _pictures in state["lines"]], pictures=True)
    sheet = book.active
    for row in range(2, len(state["lines"]) + 2 if placed else 2):  # 每行一样高，没图的也是：Excel 排序不搬行高，图落进矮行会被压扁
        sheet.row_dimensions[row].height = picture_sheet.ROW_POINTS
    for row, column, _number in unread:
        sheet.cell(row, column, _(UNREAD)).alignment = Alignment(vertical="center", wrap_text=True)
    picture_sheet.finish(pack, book, placed, state["sizes"], links)


def _book(lines, pictures=False):
    """``lines``：各行的值，次序同 `api.EXPORT_COLUMNS`；带图的前面空出两列。"""
    from openpyxl import Workbook
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Alignment, Font
    from openpyxl.utils import get_column_letter

    from pearnly_core.exports import print_setup
    from pearnly_erp_portal.inventory import api

    first = len(PICTURES) if pictures else 0
    heads = [*(_(label) for _field, label in PICTURES[:first]), *(api.column_label(key) for _field, key in api.EXPORT_COLUMNS)]
    book = Workbook()
    sheet = book.active
    sheet.title = "Stock"
    for column, label in enumerate(heads, 1):
        cell = sheet.cell(1, column, label)
        cell.font, cell.alignment = Font(bold=True), Alignment(vertical="center", wrap_text=True)
        field = api.EXPORT_COLUMNS[column - 1 - first][0] if column > first else None
        sheet.column_dimensions[get_column_letter(column)].width = (
            picture_sheet.COLUMN_WIDTH if field is None else 40 if field == "product_name" else 20 if field == "barcode" else 14)
    middle = Alignment(vertical="center")
    for row, values in enumerate(lines, 2):
        for column, value in enumerate(values, first + 1):
            if value is None or value == "":
                continue
            text = isinstance(value, str)
            cell = sheet.cell(row, column, ILLEGAL_CHARACTERS_RE.sub("", value) if text else value)
            if text:
                cell.data_type = "s"  # 用户填的字以 = 开头也照字面放，不变成公式
            if pictures:
                cell.alignment = middle
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(heads))}{len(lines) + 1}"
    print_setup.fit(book)
    return book


__all__ = ["CONTENT_TYPE", "FILENAME", "file", "step"]
