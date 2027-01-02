"""库存域接口层。业务与权限在 services，这里只做参数解析。"""

import frappe
from frappe import _
from frappe.utils import flt

from pearnly_core.desk import sheet_import
from pearnly_core.transaction import conflicts
from pearnly_erp_portal.inventory import (
    attachments,
    count as counts,
    count_import,
    documents,
    openings,
    opening_batch,
    report,
    stock,
    workbook,
    warehouses,
)
from pearnly_erp_portal.numbering import service as numbering
from pearnly_erp_portal.access import guard

# 盘点表读不动时的提示（用户可见，走语言包）。解析层只报 token，文案在这一层翻。
STOCK_FILE_ERRORS = {
    "file_invalid": "That file could not be read; please use the template",
    "headers_invalid": "The sheet needs a product code or barcode column",
    "empty": "That file has no rows",
    "too_many_rows": "That file has too many rows",
}


def _clean(kwargs):
    kwargs.pop("cmd", None)
    kwargs.pop("internal", None)
    kwargs.pop("allow_inactive", None)
    kwargs.pop("system", None)  # 系统路径（Express 同步）专用，页面不能传
    return kwargs


def _json_args(kwargs, *names):
    for name in names:
        if isinstance(kwargs.get(name), str):
            kwargs[name] = frappe.parse_json(kwargs[name])
    return kwargs


# ── 仓库 ────────────────────────────────────────────────────────────────────


@frappe.whitelist(methods=["POST"])
def api_create_warehouse(**kwargs):
    return warehouses.create_warehouse(**_clean(kwargs))


@frappe.whitelist(methods=["POST"])
def api_update_warehouse(**kwargs):
    kwargs = _clean(kwargs)
    return warehouses.update_warehouse(kwargs.pop("name", None), **kwargs)


# ── 出入库单据 ──────────────────────────────────────────────────────────────


@frappe.whitelist(methods=["POST"])
def api_create_stock_entry(**kwargs):
    guard.require("stock." + str(kwargs.get("direction")))
    for key in ("numbering_direction", "commit", "stock_count", "trusted", "location", "to_location"):
        kwargs.pop(key, None)  # 盘点来的调整单只由盘点生成（`count.adjustment_draft`），接口不收；仓位 11-19 取消（旧页面带来的不收）
    _json_args(kwargs, "lines", "attachments")
    kwargs = _clean(kwargs)
    # 幂等键（12-02）：网页这一次打开表单生成的 ``web:<号>``、CC 引导的 ``cc:guide:<运行>:<版本>``。同一个键再交（连点、等锁超时整笔
    # 重来、用原按钮再交）回已建的那一张，不建第二张（库存单上 ``dedupe_key`` 唯一）
    kwargs["dedupe_key"] = str(kwargs.get("dedupe_key") or "").strip()[:140] or None
    files = kwargs.pop("attachments", None)
    frappe.db.commit()  # 到这里还没写过：结束请求开头的读视图，重来与查重读到别人刚提交的
    # busy：取号等锁 1205 整笔重来（锁等待 8 秒、最多 3 次，12-02）；建单与挂附件同一个事务、最后一次提交（以前先提交单子再挂附件，
    # 挂附件出错会留下单子）
    return conflicts.attempt(_create_stock_entry, kwargs, files, busy=True)



def _create_stock_entry(kwargs, files):
    key = kwargs.get("dedupe_key")
    if key:
        found = frappe.db.get_value(documents.DOCTYPE, {"dedupe_key": key}, ["name", "doc_no", "status"], as_dict=True,
                                    for_update=True)
        if found:
            return {"name": found.name, "doc_no": found.doc_no, "status": found.status, "duplicate": True}
    # 新建时先选好的附件（已传到原件层的登记 File）：建单前先核，建好后挂上（`inventory.attachments`）。认出是同一次提交之后才核：
    # 那时附件已经挂在建好的那张上，先核会报没有权限（12-28）
    files = attachments.check(files)
    result = documents.create_entry(**kwargs, commit=False)
    if files:
        attachments.bind(documents._get(result["name"]), files)
    frappe.db.commit()
    return result


@frappe.whitelist()
def api_list_stock_entries(**kwargs):
    from pearnly_erp_portal.express import waiting

    # 这一页里排队中、此刻在等 Express 关闭的出入库 / 调拨 / 调整单多带只读的 ``ledger_waiting``（一次查完）
    return waiting.mark("ERP Stock Entry", documents.list_entries(**_clean(kwargs)))


@frappe.whitelist()
def api_next_stock_entry_number(**kwargs):
    """表单上显示"当前要发的单据号"（只读预览，不占号）—— MR.ERP 的表单也是这样把号
    填进只读输入框给用户看的。"""
    kwargs = _clean(kwargs)
    # 只给能开出入库单的人（原来没有守卫，任何登录账号能看到各类单据的流水号，10-27 回归基线 B）
    if not any(guard.has(capability) for capability in ("stock.in", "stock.out", "stock.transfer", "stock.adjust", "count.write")):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    return {"doc_no": numbering.preview(direction=kwargs.get("direction"),
                                        on=kwargs.get("posting_date"))}


@frappe.whitelist()
def api_get_stock_entry(**kwargs):
    kwargs = _clean(kwargs)
    return documents.get_entry(kwargs.get("name"))


@frappe.whitelist(methods=["POST"])
def api_update_stock_entry(**kwargs):
    _json_args(kwargs, "lines", "attachments")
    kwargs = _clean(kwargs)
    name = kwargs.pop("name", None)
    # 附件先核再改单（验收 10-26：原来改单提交之后才挂，挂不上时单已改好、文件没挂上）
    files = kwargs.pop("attachments", None)
    files = attachments.check(files, attachments._entry(name, write=True)) if files else None
    result = documents.update_entry(name, **kwargs)
    if files:
        attachments.add(name, files)
    return result


# ── 出入库单附件（统一原件层；`inventory.attachments`）─────────────────────────────
_UPLOAD_DIRECTIONS = {"in": "stock_in", "out": "stock_out", "transfer": "stock_transfer", "adjust": "stock_adjust",
                      "count": "stock_count"}


def _upload_direction(direction):
    if direction not in _UPLOAD_DIRECTIONS:
        frappe.throw(_("Invalid value"))
    return _UPLOAD_DIRECTIONS[direction]


@frappe.whitelist(methods=["POST"])
def api_stock_upload_begin(direction, filename, byte_size, request_key, photo=None):
    """附件 / 盘点照片原件直传第一步（`recognition.originals`）；``direction`` = in / out / count；``photo``：明细行的库存卡。"""
    from pearnly_erp_portal.recognition import originals

    return originals.begin(_upload_direction(direction), filename, byte_size, request_key, photo=photo in (1, "1", True))


@frappe.whitelist(methods=["POST"])
def api_stock_upload_finish(direction, filename, byte_size, request_key):
    from pearnly_erp_portal.recognition import originals

    return originals.finish(_upload_direction(direction), filename, byte_size, request_key)


@frappe.whitelist(methods=["POST"])
def api_stock_upload(direction, request_key, photo=None):
    """经服务器上传一份（iPhone 照片、站点没配原件层）。"""
    from pearnly_erp_portal.recognition import originals

    return originals.upload(_upload_direction(direction), request_key, photo=photo in (1, "1", True))


@frappe.whitelist()
def api_stock_entry_files(name):
    return attachments.files(name)


@frappe.whitelist(methods=["POST"])
def api_add_stock_entry_files(name, files):
    return attachments.add(name, frappe.parse_json(files) if isinstance(files, str) else files)


@frappe.whitelist(methods=["POST"])
def api_remove_stock_entry_file(name, file):
    return attachments.remove(name, file)


@frappe.whitelist()
def api_default_unit_cost(product=None, warehouse=None, unit=None):
    """物料调整增加行的默认单价（这个仓现在的均价，没有就物料参考成本；页面选物料 / 换仓时带出，人可以改）。
    只给开得了物料调整、看得到成本的人；仓要是当前公司的。"""
    guard.require("stock.adjust")
    if not guard.cost_visible() or not product:
        return {"unit_cost": None}
    warehouse = warehouses.required(warehouse)
    cost = documents.default_unit_cost(product, warehouse, unit or None)
    return {"unit_cost": None if cost is None else float(cost)}


@frappe.whitelist(methods=["POST"])
def api_delete_stock_entry_draft(name):
    """删一张草稿（盘点生成的物料调整单草稿删了，盘点可以再生成）。"""
    return documents.delete_draft(name)


@frappe.whitelist(methods=["POST"])
def api_submit_stock_entry(**kwargs):
    kwargs = _clean(kwargs)
    return documents.submit_entry(kwargs.get("name"))


@frappe.whitelist(methods=["POST"])
def api_void_stock_entry(**kwargs):
    kwargs = _clean(kwargs)
    frappe.db.commit()  # 结束请求开头建的读视图：作废在新事务里先锁单据再读（11-28 B ③，同采购 / 销售作废）
    return conflicts.attempt(documents.void_entry, kwargs.get("name"))


# ── 直接动库存（盘点 / 调整 / 快速出入）─────────────────────────────────────


@frappe.whitelist(methods=["POST"])
def api_receive(**kwargs):
    """入库。不带仓库时落**这家公司卖货的那个仓**（`warehouses.receiving`）。"""
    guard.require("stock.in")
    _json_args(kwargs, "lines")
    kwargs = _clean(kwargs)
    warehouse = kwargs.pop("warehouse", None)
    return stock.apply_lines(warehouse=warehouse, movement_type="stock_in",
                             lines=kwargs.pop("lines"), **kwargs)


@frappe.whitelist(methods=["POST"])
def api_issue(**kwargs):
    """出库。"""
    guard.require("stock.out")
    _json_args(kwargs, "lines")
    kwargs = _clean(kwargs)
    warehouse = kwargs.pop("warehouse", None)
    return stock.apply_lines(warehouse=warehouse, movement_type="stock_out",
                             lines=kwargs.pop("lines"), **kwargs)


@frappe.whitelist(methods=["POST"])
def api_adjust(**kwargs):
    guard.require("stock.manage")
    kwargs = _clean(kwargs)
    warehouse = kwargs.pop("warehouse", None)
    from pearnly_erp_portal.inventory import opening_batch, serials
    from pearnly_erp_portal.masters import company as companies

    if serials.tracked([kwargs.get("product")], warehouses.company_of(warehouse) if warehouse else companies.active_company()):
        frappe.throw(_(opening_batch.TRACKED))  # 按台管理的商品只经带台的单据动库存
    return stock.apply_movement(warehouse=warehouse, movement_type="adjust", **kwargs)


# ── 在库、报表、期初 ────────────────────────────────────────────────────────


@frappe.whitelist()
def api_stock(with_pictures=None, **kwargs):
    """``with_pictures``：带上物料图片与库存卡（网格、图片列显示时才要，只查这一页的）。"""
    rows = stock.stock_overview(**_clean(kwargs))
    if with_pictures in (1, "1", True):
        from pearnly_erp_portal.products import stock_card

        stock_card.on_rows(rows)
    return rows


@frappe.whitelist()
def api_stock_totals(**kwargs):
    return stock.stock_totals(**_clean(kwargs))


@frappe.whitelist()
def api_stock_count(**kwargs):
    return stock.stock_count(**_clean(kwargs))


# 导出 CSV 的列：字段 → 语言包里的键（与页面用的是同一批键，措辞就不会两样）。
EXPORT_COLUMNS = (
    ("product_name", "stock.col.name"),
    ("code", "stock.col.code"),
    ("category_name", "stock.col.category"),
    ("attribute", "product.col.attribute"),
    ("barcode", "stock.col.barcode"),
    ("warehouse_name", "stock.col.warehouse"),
    ("unit", "stock.col.unit"),
    ("qty_on_hand", "stock.col.onHand"),
    ("unit_cost", "stock.col.cost"),
    ("value", "stock.col.value"),
    ("status", "stock.col.status"),
)
STATUS_LABELS = {"ok": "stock.status.ok", "low": "stock.status.low", "out": "stock.status.out"}

# 导出里的数字列 → 最多几位（按实际值写，不留固定的尾随 0）。
# 与页面同一条规矩：用户 2026-09-22 定"全站涉及到数量、金额的地方都按实际显示"。
EXPORT_NUMBERS = {"qty_on_hand": 3, "unit_cost": 2, "value": 2}


def _num(value, decimals=3) -> str:
    """数字按实际值写成文本：8.000 → 8，3.500 → 3.5。空值仍然是空（不是 0）。"""
    if value is None or value == "":
        return ""
    try:
        number = flt(value, decimals)
    except (TypeError, ValueError):
        return str(value)
    text = f"{number:.{decimals}f}".rstrip("0").rstrip(".")
    return text if text not in ("", "-0") else "0"


def _label(key) -> str:
    """取本站语言的那一句。**不走 `_()`**：短词（Code/Value/Status）会被框架自带的译文
    抢走（"Code" 会变成"代码"），导出与页面对不上；页面本来就是按**键**取包的。
    """
    from pearnly_core import browser_text

    lang = (frappe.local.lang or browser_text.FALLBACK_LANG)[:2]
    texts = browser_text.all_languages(key)
    return texts.get(lang) or texts.get("en") or key


def _csv(rows) -> bytes:
    """在库一览的 CSV。表头与状态都走语言包；成本没权限时那两列留空（不是 0）。"""
    import csv as csvlib
    import io

    buffer = io.StringIO()
    writer = csvlib.writer(buffer)
    writer.writerow([_label(key) for _field, key in EXPORT_COLUMNS])
    for row in rows:
        line = []
        for field, _key in EXPORT_COLUMNS:
            if field == "status":
                key = STATUS_LABELS.get(row.get(field))
                line.append(_label(key) if key else (row.get(field) or ""))
            elif field in EXPORT_NUMBERS:
                line.append(_num(row.get(field), EXPORT_NUMBERS[field]))
            else:
                value = row.get(field)
                line.append("" if value is None else value)
        writer.writerow(line)
    # BOM：Excel 打开泰文/中文不乱码。
    return buffer.getvalue().encode("utf-8-sig")


# 导出弹窗里的几格：看法（按仓库 / 按物料）、仓库、物料、在库数量
EXPORT_CHOICES = {"view": ("position", "product"), "warehouse": "text", "product": "text",
                  "qty_op": ("=", "!=", ">", "<", ">=", "<="), "qty_value": "number"}


def _stock_export_rows(warehouse=None, q=None, include_zero=None, only_low=None, conditions=None,
                       qty_op=None, qty_value=None, view=None, product=None):
    return stock.stock_overview(warehouse=warehouse, q=q, include_zero=bool(include_zero),
                                only_low=bool(only_low), qty_op=qty_op, qty_value=qty_value, limit=0, conditions=conditions,
                                view=view, product=product)


def stock_export_size(**kwargs):
    """在库一览导出的行数（权限检查在 `stock_overview` 里，与生成同一道）。"""
    return len(_stock_export_rows(**kwargs))


def stock_export_file(**kwargs):
    return _csv(_stock_export_rows(**kwargs))


@frappe.whitelist(methods=["POST"])
def api_stock_export(**kwargs):
    """导出在库一览：范围只由导出弹窗里的几格定（:data:`EXPORT_CHOICES`，用户 12-27），不带列表上的搜索与筛选。
    小的当场回文件，大的排后台、做完推送下载（`pearnly_core.exports`）。"""
    from pearnly_core.exports import choices

    from pearnly_erp_portal.masters import company_export

    args = choices.chosen(_clean(kwargs), EXPORT_CHOICES)
    if "qty_op" in args and "qty_value" not in args:  # 只有比较符没有数，出来的会是全部
        frappe.throw(_("Invalid value"))
    return company_export.web(refuse_empty=True, count="pearnly_erp_portal.inventory.api.stock_export_size",
                              build="pearnly_erp_portal.inventory.api.stock_export_file", args=args,
                              filename="stock.csv", content_type="text/csv; charset=utf-8")


@frappe.whitelist()
def api_stock_card(**kwargs):
    return report.card(**_clean(kwargs))


# ── 盘点（任务 / 记录 / 结束 / 过账 / 导出）──────────────────────────────────

# 导出用的列：字段 → 语言包里的键（与页面同一批键）。
COUNT_COLUMNS = (
    ("code", "stock.col.code"),
    ("product_name", "stock.col.name"),
    # 分类、特性/颜色（岳父 11-01）：按物料现值（`counts.list_items` 带好）
    ("category", "stock.col.category"),
    ("attribute", "product.col.attribute"),
    ("barcode", "stock.col.barcode"),
    ("unit", "stock.col.unit"),
    ("warehouse_name", "stock.col.warehouse"),
    ("actual_positions", "stock.workbench.actualPositions"),
    ("book_qty", "stock.count.book"),
    ("counted_qty", "stock.count.counted"),
    ("difference", "stock.count.difference"),
    ("status", "stock.col.status"),
)
COUNT_DETAIL_COLUMNS = (
    ("code", "stock.col.code"),
    ("product_name", "stock.col.name"),
    ("category", "stock.col.category"),
    ("attribute", "product.col.attribute"),
    ("book_warehouse_name", "stock.col.warehouse"),
    ("warehouse_name", "stock.workbench.actualWarehouse"),
    ("location", "stock.workbench.actualLocation"),
    ("unit", "stock.col.unit"),
    ("qty", "stock.count.qty"),
    ("note", "stock.count.note"),
    ("counted_by_name", "stock.count.countedBy"),
    ("counted_at", "stock.count.countedAt"),
    ("state", "stock.col.status"),
    ("photo_total", "stock.count.photos"),
)


def _count_status_key(row) -> str:
    if not row.get("counted"):
        return "stock.count.rowUncounted"
    return "stock.count.rowDifference" if row.get("difference") or row.get("location_difference") else "stock.count.rowMatch"


def _count_datetime(value):
    """导出里的时间按界面同一条规矩：`2026-09-22 20:10`（库里的微秒不上表）。
    导出与页面看到同一个形状，省得又是一处一处报（用户 2026-09-22 口径）。"""
    if value in (None, ""):
        return ""
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d %H:%M")
    text = str(value).replace("T", " ").split(".")[0]
    return text[:16]


# 有差异的格子标红。色值与网页、差异看板同一个红（框架的 `--red-600`），
# 这样导出来的表和工作台上看到的是同一处红（用户 2026-09-22 口径）。
COUNT_DANGER_COLOR = "CC2929"


def _count_summary_marks(row, columns) -> set:
    """汇总行里"在讲差异"的那几格：差异数量 / 差异金额 / 状态，以及实际仓位对不上时那一格。"""
    fields = set()
    if row.get("counted") and flt(row.get("difference") or 0):
        fields |= {"difference", "status"}
        if row.get("difference_value") is not None:
            fields.add("difference_value")
    if row.get("location_difference"):
        fields.add("actual_positions")
    return {field for field in fields if field in columns}


def _count_detail_marks(entry, book, columns) -> set:
    """明细行里实盘仓库与账面不同的那一格（账面只到仓库，仓位只记货在哪找到）；不计入合计的作废记录不标。"""
    if entry.get("voided") or not book:
        return set()
    fields = set()
    if entry.get("warehouse") != book.get("warehouse"):
        fields.add("warehouse_name")
    return {field for field in fields if field in columns}


# 照片页里每张图的落脚尺寸（像素）。行高按它设，图不会溢到下一行。
COUNT_PHOTO_WIDTH = 200
COUNT_PHOTO_HEIGHT = 140


def _count_photo_files(entries) -> dict:
    """每条记录挂着的照片（私有 File），按记录名分组。读的权限跟记录本身同一档。"""
    names = [row["name"] for row in entries]
    if not names:
        return {}
    grouped = {}
    for row in frappe.get_list(
            "File", filters={"attached_to_doctype": counts.ENTRY, "attached_to_name": ("in", names)},
            fields=["name", "file_url", "file_name", "attached_to_name"],
            order_by="creation asc", limit_page_length=0):
        grouped.setdefault(row["attached_to_name"], []).append(row)
    return grouped


def _count_picture(photo_name: str, offline: set):
    """把照片缩到表格放得下的尺寸，返回 (JPEG 字节, 宽, 高)；取不到、不是图片就返回空，别毁掉整份导出。

    照片的原件可能在原件层、本站 File 只有一段登记（`_store_photos`），所以内容一律经 ``registered.content`` 取：直接
    ``File.get_content()`` 拿到的是登记文本，带照片的盘点导出必失败（线上 12-21）。原因记进 Error Log。
    ``offline``：这次导出里连不上的存放处记在这里，其余登记的照片就不再逐张等超时。
    """
    import io

    import requests
    from PIL import Image as PILImage
    from PIL import ImageOps

    from pearnly_core.execution.errors import Deferred
    from pearnly_core.originals import registered

    if offline and registered.entry(photo_name):
        return None, 0, 0
    try:
        with PILImage.open(io.BytesIO(registered.content(photo_name))) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
        scale = min(COUNT_PHOTO_WIDTH / image.width, COUNT_PHOTO_HEIGHT / image.height, 1)
        if scale < 1:
            image = image.resize((max(1, int(image.width * scale)), max(1, int(image.height * scale))))
        buffer = io.BytesIO()
        image.save(buffer, "JPEG", quality=85, optimize=True)
        return buffer.getvalue(), image.width, image.height
    except Exception as error:
        # 只认「连不上」；存放处答了但这一张取不到（`oracle_error`）、单张坏图都不算
        if isinstance(error, (requests.ConnectionError, requests.Timeout)) \
                or (isinstance(error, Deferred) and error.reason != "oracle_error"):
            offline.add("originals")
        frappe.log_error(title="Stock count export photo", reference_doctype="File", reference_name=photo_name)
        return None, 0, 0


def _count_photo_sheet(book, entries, summary_rows, detail_rows) -> None:
    """照片页（旧项目那份导出也有这一页）：一张图一行，带"返回汇总 / 返回记录"的跳转。"""
    grouped = _count_photo_files(entries)
    if not grouped:
        return

    import io

    from openpyxl.drawing.image import Image as SheetImage
    from openpyxl.styles import Font
    from openpyxl.worksheet.hyperlink import Hyperlink

    def link(cell, sheet_name, row, label):
        cell.value = label
        cell.hyperlink = Hyperlink(ref=cell.coordinate, location=f"'{sheet_name}'!A{row}",
                                   display=label)
        cell.font = Font(color="0563C1", underline="single")

    sheet = book.create_sheet(_label("stock.count.photos"))
    sheet.append([_label("stock.count.photos"), _label("stock.count.photoInfo"),
                  _label("stock.count.linkSummary"), _label("stock.count.linkEntries")])
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for column, width in zip("ABCD", (26, 46, 16, 16)):
        sheet.column_dimensions[column].width = width
    row_number, offline = 2, set()
    for entry in entries:
        group = grouped.get(entry["name"]) or []
        if not group:
            continue
        caption = " / ".join(str(value) for value in (
            entry.get("product_name"), entry.get("warehouse_name"), entry.get("location"),
            entry.get("counted_by_name"), _count_datetime(entry.get("counted_at"))) if value not in (None, ""))
        if entry.get("voided"):
            caption = f"{caption} ({_label('stock.count.entryVoided')})"
        for photo in group:
            sheet.cell(row_number, 2, caption)
            link(sheet.cell(row_number, 3), "Summary",
                 summary_rows.get(entry.get("item"), 2), _label("stock.count.linkSummary"))
            link(sheet.cell(row_number, 4), "Entries",
                 detail_rows.get(entry["name"], 2), _label("stock.count.linkEntries"))
            content, width, height = _count_picture(photo["name"], offline)
            if content:
                picture = SheetImage(io.BytesIO(content))
                picture.width, picture.height = width, height
                sheet.add_image(picture, f"A{row_number}")
            else:
                sheet.cell(row_number, 1, _("That photo could not be read"))
            sheet.row_dimensions[row_number].height = 108
            row_number += 1


def _count_workbook(task, items, entries, blind=False) -> bytes:
    """两张表：汇总（每行账面/实盘/差异）+ 明细（每条记录、谁、何时、几张照片）。``blind``：进行中的盲盘导出，不出账面与差异。"""
    import io

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, Side
    from openpyxl.utils import get_column_letter
    from pearnly_core.exports import print_setup

    warehouses = {w["name"]: w["warehouse_name"] for w in frappe.get_list(
        "ERP Warehouse", fields=["name", "warehouse_name"], limit_page_length=0)}

    book = Workbook()
    columns = list(COUNT_COLUMNS)
    if any("difference_value" in row for row in items) and not blind:
        columns.insert(-1, ("difference_value", "stock.count.differenceValue"))
    if blind:
        columns = [column for column in columns if column[0] not in ("book_qty", "difference")]
    danger = Font(color=COUNT_DANGER_COLOR)
    summary_columns = {field: index for index, (field, _key) in enumerate(columns, start=1)}
    detail_columns = {field: index for index, (field, _key) in enumerate(COUNT_DETAIL_COLUMNS, start=1)}
    book_items = {row["name"]: row for row in items}
    summary = book.active
    summary.title = "Summary"
    summary.append([_label(key) for _field, key in columns])
    for cell in summary[1]:
        cell.font = Font(bold=True)
    for at, row in enumerate(items, start=2):  # 行号自己数：``max_row`` 每读一次都数整张表
        line = []
        for field, _key in columns:
            if field == "status":
                line.append(_label(_count_status_key(row)))
            elif field == "warehouse_name":
                line.append(row.get("warehouse_name") if task.get("from_sheet") else warehouses.get(row.get("warehouse"), row.get("warehouse")))
            else:
                value = row.get(field)
                line.append("" if value is None else value)
        summary.append(line)
        for field in _count_summary_marks(row, summary_columns):
            summary.cell(at, summary_columns[field]).font = danger
    detail = book.create_sheet("Entries")
    detail.append([_label(key) for _field, key in COUNT_DETAIL_COLUMNS])
    for cell in detail[1]:
        cell.font = Font(bold=True)
    for at, row in enumerate(entries, start=2):
        line = []
        for field, _key in COUNT_DETAIL_COLUMNS:
            if field == "state":
                line.append(_label("stock.count.entryVoided" if row.get("voided")
                                   else "stock.count.entryLive"))
            elif field == "warehouse_name":
                line.append(row.get("warehouse_name") if task.get("from_sheet") else warehouses.get(row.get("warehouse"), row.get("warehouse")))
            elif field == "counted_at":
                line.append(_count_datetime(row.get(field)))
            elif field in ("category", "attribute"):
                line.append((book_items.get(row.get("item")) or {}).get(field) or "")
            else:
                value = row.get(field)
                line.append("" if value is None else value)
        detail.append(line)
        for field in _count_detail_marks(row, book_items.get(row.get("item")) or {}, detail_columns):
            detail.cell(at, detail_columns[field]).font = danger
    for sheet in (summary, detail):
        for index, _key in enumerate(sheet is summary and columns or COUNT_DETAIL_COLUMNS,
                                     start=1):
            sheet.column_dimensions[get_column_letter(index)].width = 18
    # 照片页只在真有人传过图时才建（旧项目也是这么做的）。
    _count_photo_sheet(book, entries,
                       {row["name"]: index for index, row in enumerate(items, start=2)},
                       {row["name"]: index for index, row in enumerate(entries, start=2)})
    # 冻结首行 + 自动筛选 + 细边框：旧项目那份导出就是这样，读表的人不用自己再拉一遍。
    edge = Side(style="thin", color="A6ACB3")
    border = Border(left=edge, right=edge, top=edge, bottom=edge)
    for sheet in book:
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        sheet.row_dimensions[1].height = 26
        for cells in sheet.iter_rows():
            for cell in cells:
                cell.alignment = Alignment(vertical="center")
                cell.border = border
    print_setup.fit(book)
    buffer = io.BytesIO()
    book.save(buffer)
    book.close()
    return buffer.getvalue()


@frappe.whitelist()
def api_list_stock_counts(**kwargs):
    return counts.list_counts(**_clean(kwargs))


@frappe.whitelist()
def api_stock_count_total(**kwargs):
    return counts.count_total(**_clean(kwargs))


@frappe.whitelist()
def api_get_stock_count(**kwargs):
    kwargs = _clean(kwargs)
    return counts.get_count(kwargs.get("name"))


@frappe.whitelist(methods=["POST"])
def api_create_stock_count(**kwargs):
    """开一份盘点。带 `file_url` 就是"上传导入"：先建空任务，再把表里的行并进去。"""
    kwargs = _clean(kwargs)
    file_url = str(kwargs.pop("file_url", "") or "").strip()
    rows, problems = _stock_rows(file_url) if file_url else ([], [])
    task = counts.create_count(**{**kwargs, "snapshot": not file_url})
    if not file_url:
        return task
    if len(rows) > count_import.INLINE_ROWS:
        # 大表后台进（12-31：线上 883 行页面停了 68 秒）：先回盘点号，页面按 `pearnly_core.desk.sheet_import.state` 显示真实进度
        return {**task, **count_import.start(task["name"], file_url, len(rows))}
    count_import.loading(task["name"], True)  # 请求半路被掐断时也看得出这份没进完
    try:
        imported = counts.apply_import(count=task["name"], rows=rows)
        count_import.loading(task["name"], False)
    except Exception:  # noqa: BLE001 - 原样往外抛，只先收掉半截的盘点（成批写会先提交编号，请求回滚收不干净）
        count_import.discard(task["name"])
        raise
    return {**task, "rows": imported["rows"], "counted": imported["counted"],
            "problems": imported["problems"] + problems}


@frappe.whitelist()
def api_stock_count_template(**kwargs):
    """下载盘点表。

    - 带 `name`：按那份盘点的快照给（把这次数到的填进"实盘数量"再传回来）；
    - 不带：按当前结存给（先导表、离线填、再开"上传导入"）。

    走 `binary` 直接回文件内容，不在租户里留 `File` 记录。
    """
    from pearnly_core.exports import service as exports

    kwargs = _clean(kwargs)
    name = kwargs.get("name")
    rows = counts.template_rows(name=name, warehouse=kwargs.get("warehouse"))
    kind = counts.template_unit_kind(name=name, warehouse=kwargs.get("warehouse"))
    return exports.give(f"{name or 'stock-count'}-template.xlsx", workbook.build_bytes(_stock_headers(kind), rows, kind), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def _stock_label_texts() -> dict:
    """界面标签 → 字段：四种语言都给（表可能是在另一种语言的站点上下载的）。"""
    from pearnly_core import browser_text

    labels: dict = {}
    # 按台公司的号码三列：车 / 电器两套叫法都认
    for field, key in (*workbook.FIELD_LABELS, *(pair for pairs in workbook.UNIT_LABELS.values() for pair in pairs)):
        labels[key] = field
        for text in browser_text.all_languages(key).values():
            if text:
                labels[text] = field
    return labels


def _stock_headers(unit_kind=None) -> list:
    from pearnly_core import browser_text

    # 取词就走共享那一份（`pearnly_core.browser_text.label`），别在页面层再写一遍 ——
    # 导出件、模板、界面必须是同一句话。
    return workbook.template_headers(browser_text.label, unit_kind)


def _stock_rows(file_url) -> tuple:
    """上传的原生文件（`File` 记录）按 URL 读回内容，再交给纯解析层。"""
    url = str(file_url or "").strip()
    name = frappe.db.get_value("File", {"file_url": url}, "name", order_by="creation desc") \
        if url else None
    if not name:
        frappe.throw(_("Choose a file to import"))
    try:
        return workbook.parse_workbook(frappe.get_doc("File", name).get_content(encodings=()),
                                       workbook.header_aliases(_stock_label_texts()))
    except ValueError as error:
        frappe.throw(_(STOCK_FILE_ERRORS.get(str(error), "That file could not be read; "
                                                       "please use the template")))


@frappe.whitelist()
def api_stock_count_photos(**kwargs):
    kwargs = _clean(kwargs)
    return counts.entry_photos(kwargs.get("entry"))


@frappe.whitelist()
def api_stock_count_item_photos(**kwargs):
    """该商品在本任务里的全部照片（记录弹窗表格下面那一片）。"""
    kwargs = _clean(kwargs)
    return counts.item_photos(count=kwargs.get("count"), item=kwargs.get("item"))


@frappe.whitelist(methods=["POST"])
def api_stock_count_add_entry(**kwargs):
    _json_args(kwargs, "photos")
    return counts.add_entry(**_clean(kwargs))


@frappe.whitelist(methods=["POST"])
def api_stock_count_edit_entry(**kwargs):
    _json_args(kwargs, "photos")
    return counts.edit_entry(**_clean(kwargs))


@frappe.whitelist(methods=["POST"])
def api_stock_count_close(**kwargs):
    kwargs = _clean(kwargs)
    return counts.close_count(kwargs.get("name"), review_token=kwargs.get("review_token"))


@frappe.whitelist(methods=["POST"])
def api_stock_count_adjust(**kwargs):
    """「按盘点结果调整物料」：已结束的盘点生成物料调整单草稿（已有就回那一张）。"""
    kwargs = _clean(kwargs)
    return counts.adjustment_draft(kwargs.get("name"))


@frappe.whitelist()
def api_stock_count_review(name):
    return counts.review_count(name)


@frappe.whitelist()
def api_stock_count_lookup(**kwargs):
    return counts.lookup_count(**_clean(kwargs))


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def api_stock_count_product_search(doctype, txt, searchfield, start, page_len, filters):
    """盘点录入框的选择框查询（原生 Link 的 `get_query`，框架按页传 `start` / `page_len`）。"""
    filters = frappe.parse_json(filters) if isinstance(filters, str) else (filters or {})
    units = counts.search_count_units(count=filters.get("count"), txt=txt) if not int(start or 0) else []
    return units + counts.search_count_products(count=filters.get("count"), txt=txt, start=start, page_len=page_len)


@frappe.whitelist(methods=["POST"])
def api_stock_count_create_product(**kwargs):
    """盘点里扫到系统没有的码：当场建商品（有盘点录入权即可，`count.create_product_here`）。"""
    return counts.create_product_here(**_clean(kwargs))


@frappe.whitelist()
def api_stock_count_next_product_code(**kwargs):
    return counts.next_product_code(**_clean(kwargs))


@frappe.whitelist(methods=["POST"])
def api_stock_count_recount(**kwargs):
    return counts.recount_product(**_clean(kwargs))


@frappe.whitelist(methods=["POST"])
def api_stock_count_delete(**kwargs):
    kwargs = _clean(kwargs)
    return counts.delete_count(kwargs.get("name"))


# 导出时一张照片折成几行算大小：照片要逐张从原件层取回（一张约零点几秒），50 张以上就排后台，不占网页进程。
COUNT_PHOTO_ROWS = 20


COUNT_ONLY = ("counted", "uncounted", "differences")  # 「仅显示」的几种，`contracts.count_rows`


def _count_chosen(name, only, warehouse) -> tuple:
    """弹窗里选的「仅显示 / 仓库」留下的行与它们的逐笔记录。"""
    from pearnly_erp_portal.inventory import contracts as stock_contracts

    items = stock_contracts.count_rows(counts.list_items(count=name, limit=0), only=only or "", warehouse=warehouse or "",
                                       own=counts.is_sheet(name))
    kept = {row["name"] for row in items}
    return items, [row for row in counts.list_entries(count=name, limit=0) if row.get("item") in kept]


def stock_count_export_size(name=None, only=None, warehouse=None, **_filters):
    """盘点导出的大小：汇总行（任务上记着的品项数）+ 明细记录数 + 照片折算；前两处都带盘点的读权限检查。"""
    if only or warehouse:
        items, entries = _count_chosen(name, only, warehouse)
        if not items:
            return 0
        rows = len(items) + len(entries)
    else:
        rows = int(counts.get_count(name).get("item_total") or 0) + int(counts.entries_total(count=name) or 0)
    return rows + COUNT_PHOTO_ROWS * counts.photos_total(count=name)


def stock_count_export_file(name=None, only=None, warehouse=None, mode=None):
    """按打印弹窗里选的「只看 / 仓库」导出（用户 10-29）；进行中默认盲盘（不出账面与差异），选核对表且有库存管理权才出。"""
    task = counts.get_count(name)
    items, entries = _count_chosen(name, only, warehouse)
    blind = task.get("status") == "Active" and not (mode == "check" and guard.has("stock.manage"))
    return {"filename": f"{name}.xlsx", "content": _count_workbook(task, items, entries, blind=blind)}


@frappe.whitelist(methods=["POST"])
def api_stock_count_export(**kwargs):
    """导出盘点：汇总 + 明细两张表（明细里每条记录都带谁、何时、几张照片）。
    小的当场回文件，大的排后台、做完推送下载（`pearnly_core.exports`）。"""
    from pearnly_core.exports import choices

    from pearnly_erp_portal.masters import company_export

    args = choices.chosen(_clean(kwargs), {"name": choices.TEXT, "only": COUNT_ONLY, "warehouse": choices.TEXT, "mode": ("check",)})
    name = args.get("name")
    return company_export.web(refuse_empty=True, count="pearnly_erp_portal.inventory.api.stock_count_export_size",
                              build="pearnly_erp_portal.inventory.api.stock_count_export_file", args=args,
                              filename=f"{name}.xlsx",
                              content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")



@frappe.whitelist()
def api_stock_summary(**kwargs):
    return report.summary(**_clean(kwargs))


@frappe.whitelist()
def api_stock_summary_page(**kwargs):
    # 收发存汇总列表一页（大租户只算这一页，report.summary_page）
    return report.summary_page(**_clean(kwargs))


@frappe.whitelist(methods=["POST"])
def api_stock_card_export(**kwargs):
    """收发存报表导出（合并全部仓 / 分仓 / 汇总 / 汇总 · 分仓；Excel / PDF）。业务在 `card_export`，CC 工具调同一组函数。
    小的当场回文件，大的排后台、做完推送下载（`pearnly_core.exports`）。"""
    from pearnly_erp_portal.inventory import card_export
    from pearnly_erp_portal.masters import company_export

    kwargs = _clean(kwargs)
    args = {key: kwargs.get(key) for key in card_export.ARGS if kwargs.get(key) not in (None, "")}
    return company_export.web(refuse_empty=True, count="pearnly_erp_portal.inventory.card_export.size",
                              build="pearnly_erp_portal.inventory.card_export.build", args=args,
                              filename=f"stock-card.{args.get('format') or 'xlsx'}",
                              content_type=card_export.content_type(args.get("format")))


@frappe.whitelist(methods=["POST"])
def api_preview_stock_opening(warehouse, as_of_date, rows, note=None):
    return opening_batch.preview(warehouse=warehouse, as_of_date=as_of_date, rows=rows, note=note)


def _opening_transaction(operation, **kwargs):
    """Retry only a dedicated local RPC with no caller-owned pending writes.

    MariaDB snapshot isolation can raise 1020 when a product lock is followed by
    a current read of a concurrently inserted opening. A fresh transaction must
    reauthorize and review every row. Domain callers use opening_batch directly;
    they own their surrounding transaction and are never silently restarted.
    """
    retry_safe = getattr(frappe.db, "transaction_writes", None) == 0
    if not retry_safe:
        return operation(**kwargs)
    return conflicts.attempt(operation, **kwargs)  # 两种冲突都整笔重来，用尽回「请稍后重试」（B ①）


@frappe.whitelist(methods=["POST"])
def api_submit_stock_opening(warehouse, as_of_date, rows, review_token, note=None):
    given = {"warehouse": warehouse, "as_of_date": as_of_date, "rows": opening_batch._rows(rows), "review_token": review_token, "note": note}
    if len(given["rows"]) > OPENING_INLINE_ROWS:
        opening_batch.require_batch_access()
        return sheet_import.start("pearnly_erp_portal.inventory.api.run_stock_opening", total=len(given["rows"]), given=given)
    return _opening_transaction(opening_batch.submit, **given)


OPENING_INLINE_ROWS = 100  # 不超过这么多行当场放，更多的排后台、显示进度：上限 5,000 行，在一个网页请求里放不完


def run_stock_opening(job, given, lang=None) -> None:
    """后台任务：期初批量提交（核对、审核签名、分段提交都同当场提交）。中途失败已放的留着，重新预览时显示为已有，再交只放剩下的。"""
    def doing(progress):
        done = _opening_transaction(opening_batch.submit, **given, progress=progress)
        return {"created": done["created"], "skipped": done["skipped"]}

    sheet_import.work(job, lang, doing, title="Opening stock import failed")


@frappe.whitelist()
def api_stock_opening_template(warehouse):
    from pearnly_core.exports import service as exports

    content = opening_batch.template(warehouse)
    return exports.give("stock-opening-template.xlsx", content, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@frappe.whitelist(methods=["POST"])
def api_read_stock_opening_file(file_url):
    return opening_batch.read_file(file_url)


@frappe.whitelist()
def api_stock_entry_total(**kwargs):
    kwargs = _clean(kwargs)
    kwargs.pop("start", None)
    kwargs.pop("limit", None)
    kwargs.pop("sort_by", None)
    kwargs.pop("sort_order", None)
    return documents.count_entries(**kwargs)
