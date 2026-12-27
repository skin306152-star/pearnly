"""下载收款凭证（网页「收款」页头按钮，用户 12-23）：按录入日期 / 收款日期 / 收款员选一批收款，打一个压缩包——全部凭证（文件名是
Express 单号）和一份清单。清单一条收款一行，写明每条有没有凭证、没有的是现金还是缺，另两张表是各张发票与各种收款方式（原来单独的
「导出」有的都在这里，用户 12-27）；取数与权限同列表（`records.query`）。
"""
import base64
import contextvars
import os
import re
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from decimal import Decimal
from io import BytesIO

import frappe
from frappe import _

from pearnly_core.account.names import display_name, display_names
from pearnly_core.desk import list_filters
from pearnly_core.exports import print_setup

from pearnly_erp_portal.collection import contracts, records, texts
from pearnly_erp_portal.masters import company as companies

READERS = 4  # 同时取几张：原件在甲骨文，等的是网络
BATCH_FILES, BATCH_BYTES = 2 * READERS, 24 * 1024 ** 2  # 一批最多几张、多大：一张可到 40 MB，取回途中要占三四倍内存，大的单独一批
GIVE_UP_SECONDS = 15  # 一张已经等了这么久还取不到就不再试：后面排着写账
# 一条收款的凭证情况：汇总表最上面的数量与每行的「凭证说明」
ATTACHED, PARTLY_CASH, CASH_ONLY, MISSING, NOTHING = ("Transfer, {0} slips", "Transfer, {0} slips; cash part has none", "Cash, no slip",
                                                      "Transfer without a slip", "No amount received, no slip")
INVOICE_CHUNK = 500  # 发票明细一次取几条收款的
MONEY = '#,##0.00;-#,##0.00;""'  # 没用到的方式留空，一眼看出是哪种
# 另两张表（列与次序同原来的「导出」）：(字段, 列头, 宽)
INVOICES = (("docnum", "Invoice No", 20), ("invoice_date", "Invoice Date", 12), ("remaining", "Outstanding Amount", 16), ("amount", "Amount", 14),
            ("salesman", "Salesman", 18))
PAYMENTS = (("prefix", "Prefix", 10), ("type_name", "Collection Method", 32), ("amount", "Amount", 14))


def _money(value) -> Decimal:
    return Decimal(str(value or 0))


def _value(value):
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

    if isinstance(value, str):
        value = ILLEGAL_CHARACTERS_RE.sub("", value)  # 夹了控制字符 openpyxl 就拒写，整包都出不来
    # 用户填的字不能变成 Excel 公式
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def note(row, payments) -> str:
    if any(item.role == contracts.TRANSFER and not item.voucher for item in payments):
        return MISSING
    if any(item.voucher for item in payments):
        return PARTLY_CASH if row.cash else ATTACHED
    return CASH_ONLY if row.cash else NOTHING  # 全部由减项 / 定金抵掉的，一分钱没收


def _state(row) -> str:
    """状态词同收款列表与 LINE 回执（`contracts.status_word`）。"""
    if row.status == contracts.DRAFT:
        return _("erp.collection.status.draft")
    return _(contracts.status_word(row.status, row.reason, withdrawing=row.get("withdraw_requested")))


def selected(params=None):
    """选中的收款（按收款日期、单号排）与各自的收款方式。"""
    filters, or_filters = records.query(params)
    # 下载就是要选中的全部（用户 12-23 不设上限）；在后台分段做，一万条实测内存约 270 MB
    rows = frappe.get_list(records.DOCTYPE,  # bounded: 见上一行
                           filters=filters, or_filters=or_filters, fields=list(records.FIELDS),
                           order_by="doc_date asc, docnum asc, creation asc", limit_page_length=0)
    payments = {row.name: [] for row in rows}
    for item in frappe.get_all("ERP Collection Payment",  # bounded: 只取上面这些收款的，每条几种方式
                               filters={"parent": ["in", list(payments) or [""]]},
                               fields=["parent", "prefix", "type_name", "role", "amount", "voucher"], order_by="parent, idx",
                               limit_page_length=0):
        payments[item.parent].append(item)
    return rows, payments


def _invoices(rows):
    """``(收款编号, 发票行)``，次序同清单；分批取。"""
    for start in range(0, len(rows), INVOICE_CHUNK):
        names = [row.name for row in rows[start:start + INVOICE_CHUNK]]
        found = {name: [] for name in names}
        for item in frappe.get_all("ERP Collection Invoice",  # loop-query: 一批一条查询，一批 INVOICE_CHUNK 条收款  # bounded: 只取这一批收款的
                                   filters={"parent": ["in", names]}, fields=["parent", *(key for key, _label, _width in INVOICES)],
                                   order_by="parent, idx", limit_page_length=0):
            found[item.parent].append(item)
        for name in names:
            for item in found[name]:
                yield name, item


def total(params=None, company=None) -> int:
    """选中几条。下载那一刻也用它再查一次权限与公司。"""
    with companies.acting(company):
        return records.total(params)


def collectors() -> list:
    """收款员下拉：当前公司里真有收款记录的人。"""
    filters, _or = records.query()
    found = frappe.get_list(records.DOCTYPE, filters=filters, fields=["collector"], distinct=True, order_by="collector",  # bounded: 去重后的收款员
                            limit_page_length=0)
    users = sorted({row.collector for row in found if row.collector})
    names = display_names(users)
    return sorted(({"value": user, "label": names.get(user) or user} for user in users), key=lambda row: row["label"])


def _safe(name) -> str:
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", str(name or "")).strip(" .") or "-"


def file_names(rows, payments, extension) -> dict:
    """每张凭证的文件名 ``{File: 名}``：Express 单号（没有就用收款编号），一条多张加 -1、-2；不同收款撞名的后一条加 _2。"""
    out, used = {}, set()
    for row in rows:
        files = [item.voucher for item in payments[row.name] if item.voucher]
        base, turn = _safe(row.docnum or row.name), 1
        while True:
            stem = base if turn == 1 else f"{base}_{turn}"
            names = [f"{stem}-{number}{extension(file)}" if len(files) > 1 else f"{stem}{extension(file)}"
                     for number, file in enumerate(files, 1)]
            if used.isdisjoint(name.lower() for name in names):  # Windows 上大小写不分
                break
            turn += 1
        used.update(name.lower() for name in names)
        out.update(zip(files, names))
    return out


def _span(start, end) -> str:
    if not start and not end:
        return _("All")
    return str(start) if start == end else f"{start or '…'} - {end or '…'}"  # 只选一天就写那一天


def _by_method(rows, payments) -> list:
    """各收款方式的 ``[名称, 几条, 几张凭证, 金额]``：现金在前、各种转账、折扣在后。"""
    totals = {}
    for row in rows:
        parts = [(("0", _("Cash")), 0, _money(row.cash))] if row.cash else []
        parts += [(("2" if item.role == contracts.DISCOUNT else "1", item.type_name or item.prefix), int(bool(item.voucher)), _money(item.amount))
                  for item in payments[row.name]]
        for key, slips, amount in parts:
            one = totals.setdefault(key, [0, 0, 0])
            one[0], one[1], one[2] = one[0] + 1, one[1] + slips, one[2] + amount
    return [[key[1], *values] for key, values in sorted(totals.items())]


def _filters(params) -> list:
    """跟着列表来的条件 ``[(名称, 写法)]``：搜索、状态、来源（下载弹窗里也写着，`collections.js` 的 ``listed_text``）；没有就不占行。"""
    status = lambda value: _(contracts.STATUS_WORDS.get(value, value))  # noqa: E731
    source = lambda value: _(f"erp.collection.source.{value}")  # noqa: E731
    known = {"status": (_("Status"), status), "source": (_("Source"), source), "collector": (_("Collector"), display_name)}
    out = [(_("Search"), str(params["q"]))] if params.get("q") else []
    picked = [[field, "=", params[field]] for field in ("status", "source") if params.get(field)]
    for field, operator, value in picked + list_filters.conditions(params.get("conditions"), {field: field for field in known}):
        label, word = known[field]
        if operator == "is":  # 有没有填：没填写作「-」
            operator, value = "!=" if value == "set" else "=", ""
        said = ", ".join(word(item) if item else "-" for item in (value if isinstance(value, list) else [value]))
        out.append((label, {"=": "", "in": "", "!=": "≠ ", "not in": "≠ "}.get(operator, f"{operator} ") + said))
    return out


def _top(sheet, params, rows, payments, notes, right_at):
    """最上面：左边是公司、条件、下载人与时间、四个数量；右边（从第 ``right_at`` 列起）是各收款方式的金额小计与合计。"""
    from openpyxl.styles import Alignment, Font

    bold, alert = Font(bold=True), Font(bold=True, color="B42318")
    slips = sum(1 for items in payments.values() for item in items if item.voucher)
    left = ((_("Collection Date"), _span(params.get("date_from"), params.get("date_to"))),
            (_("Entry Date"), _span(params.get("entry_from"), params.get("entry_to"))),
            (_("Collector"), display_name(params["collector"]) if params.get("collector") else _("All")),
            *_filters(params), (_("Downloaded By"), display_name(frappe.session.user)),
            (_("Download Time"), frappe.utils.format_datetime(frappe.utils.now_datetime(), "yyyy-MM-dd HH:mm")),
            (_("Collections"), len(rows)), (_("Transfer Slips"), slips),
            (_(CASH_ONLY), notes.count(CASH_ONLY)), (_(MISSING), notes.count(MISSING)))
    sheet.cell(1, 1, _("Collection List")).font = Font(bold=True, size=14)
    company = frappe.db.get_value("ERP Company", companies.active_company(), "company_name")
    sheet.cell(1, 3, _value(company)).font = Font(bold=True, size=14)
    for line, (label, value) in enumerate(left, 2):
        sheet.cell(line, 1, label).font = bold
        cell = sheet.cell(line, 3, _value(value))
        cell.alignment = Alignment(horizontal="left")
    if left[-1][1]:
        sheet.cell(line, 1).font = sheet.cell(line, 3).font = alert
    # 已取消的不算进合计，另写一行，明细加起来才对得上
    live = [row for row in rows if row.status != contracts.WITHDRAWN]
    gone = [row for row in rows if row.status == contracts.WITHDRAWN]
    count = lambda some: sum(1 for row in some for item in payments[row.name] if item.voucher)  # noqa: E731
    right = [[_("Collection Method"), _("Collections"), _("Transfer Slips"), _("Amount")], *_by_method(live, payments),
             [_("Total"), len(live), count(live), sum(_money(row.total) for row in live)]]
    if gone:
        right.append([_(contracts.STATUS_WORDS[contracts.WITHDRAWN]), len(gone), count(gone), sum(_money(row.total) for row in gone)])
    total = 1 + len(right) - (1 if gone else 0)
    for number, values in enumerate(right, 2):
        for column, value in enumerate(values, right_at):
            cell = sheet.cell(number, column, _value(value))
            cell.border = _border()
            if number in (2, total):
                cell.font = bold
            if number == 2:
                cell.fill = _grey()
            elif column == right_at + 3:
                cell.number_format = "#,##0.00"
            if column > right_at:
                cell.alignment = Alignment(horizontal="right")
    return max(line, 1 + len(right))


def _grey():
    from openpyxl.styles import PatternFill

    return PatternFill("solid", fgColor="F3F3F3")


def _border():
    from openpyxl.styles import Border, Side

    side = Side(style="thin", color="D9D9D9")
    return Border(left=side, right=side, top=side, bottom=side)


def workbook(params, rows, payments, names) -> bytes:
    """汇总表：最上面说清这次下载（`_top`），下面一条收款一行、缺凭证的整行标红。能直接打印（横向、一页宽、每页重复表头）。
    文字跟下载人的界面语言，一份表只用一种语言。"""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    alert, alert_font = PatternFill("solid", fgColor="FDE2E2"), Font(bold=True, color="B42318")
    head = (("docnum", "MR.ERP No." if records.mrerp_books() else "Express No.", 16), ("name", "ID", 18),
            ("doc_date", "Collection Date", 12), ("creation", "Entry Date", 12), ("collector_name", "Collector", 15),
            ("source", "Source", 9), ("customer", "Customer Code", 14), ("customer_name", "Customer Name", 32), ("invoice_summary", "Invoices", 34), ("cash", "Cash", 13),
            ("transfer", "Bank Transfer", 14), ("discount", "Discount", 11), ("method_summary", "Collection Method", 26), ("total", "Total", 13), ("slips", "Slip Count", 9),
            ("files", "File Name", 22), ("note", "Slips", 34), ("state", "Status", 11),
            ("reason", "Reason", 34), ("book_label", "Account Set", 22))
    # openpyxl 每设一次样式都要整份算一遍哈希，一万条要 20 秒：每列每种样子只设一次，其余格照抄
    styles = {}
    bold, edge, grey = Font(bold=True), _border(), _grey()
    plain, wrapped = Alignment(vertical="top"), Alignment(vertical="top", wrap_text=True)
    book = Workbook()
    sheet = book.active
    sheet.title = _("Collection List")[:31]
    kinds = {row.name: note(row, payments[row.name]) for row in rows}
    header = _top(sheet, params or {}, rows, payments, list(kinds.values()),
                  next(index for index, column in enumerate(head, 1) if column[0] == "customer_name")) + 2
    for index, (_key, label, width) in enumerate(head, 1):
        cell = sheet.cell(header, index, _(label))
        cell.font, cell.fill, cell.border = bold, grey, edge
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        sheet.column_dimensions[get_column_letter(index)].width = width
    collectors_named = display_names([row.collector for row in rows])
    for line, row in enumerate(rows, header + 1):
        files, kind = [names[item.voucher] for item in payments[row.name] if item.voucher], kinds[row.name]
        found = {**row, "collector_name": collectors_named.get(row.collector) or row.collector, "creation": row.creation.date(),
                 "note": _(kind).format(len(files)), "slips": len(files), "files": "\n".join(files), "state": _state(row),
                 "source": _(f"erp.collection.source.{row.source}") if row.source else "",
                 "reason": texts.reason(row.reason),  # 同收款页弹窗：按码给四语，不写电脑回的原文（12-03 NLT）
                 **{key: _money(row.get(key)) for key in ("cash", "transfer", "discount", "total")}}
        for index, (key, _label, _width) in enumerate(head, 1):
            cell = sheet.cell(line, index, _value(found.get(key)))
            ready = styles.get((key, kind == MISSING))
            if ready is not None:
                cell._style = copy(ready)
                continue
            cell.border = edge
            cell.alignment = wrapped if key in ("customer_name", "invoice_summary", "method_summary", "note", "files", "reason", "book_label") else plain
            if key in ("cash", "transfer", "discount", "total"):
                cell.number_format = MONEY
            elif key in ("doc_date", "creation"):
                cell.number_format = "yyyy-mm-dd"
            if kind == MISSING:
                cell.fill = alert
                if key == "note":
                    cell.font = alert_font
            styles[key, kind == MISSING] = cell._style
    sheet.auto_filter.ref = f"A{header}:{get_column_letter(len(head))}{header + len(rows)}"
    sheet.freeze_panes = f"B{header + 1}"
    _lines(book, _("Invoices"), INVOICES, _invoices(rows))
    _lines(book, _("Payments"), PAYMENTS, ((row.name, item) for row in rows for item in payments[row.name]))
    print_setup.fit(book)
    out = BytesIO()
    book.save(out)
    return out.getvalue()


def _lines(book, title, columns, found):
    """一张明细表：每行第一格是收款编号，对得回清单。"""
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    sheet = book.create_sheet(title[:31])
    for index, (label, width) in enumerate([("Collection", 18), *((label, width) for _key, label, width in columns)], 1):
        cell = sheet.cell(1, index, _(label))
        cell.font, cell.fill, cell.border = Font(bold=True), _grey(), _border()
        sheet.column_dimensions[get_column_letter(index)].width = width
    styles = {}  # 同上：每列的样子只设一次
    for line, (name, item) in enumerate(found, 2):
        sheet.cell(line, 1, name)
        for index, (key, _label, _width) in enumerate(columns, 2):
            money = key in ("remaining", "amount")
            cell = sheet.cell(line, index, _money(item.get(key)) if money else _value(item.get(key)))
            if index in styles:
                cell._style = copy(styles[index])
            elif money or key == "invoice_date":
                cell.number_format = "#,##0.00" if money else "yyyy-mm-dd"
                styles[index] = cell._style
    sheet.freeze_panes = "B2"
    sheet.auto_filter.ref = sheet.dimensions


def _label(params) -> str:
    params = params or {}
    pair = (params.get("date_from"), params.get("date_to"))
    if not any(pair):
        pair = (params.get("entry_from"), params.get("entry_to"))
    start, end = (str(day or "").replace("-", "") for day in pair)
    today = frappe.utils.nowdate().replace("-", "")
    days = [today] if not (start or end) else [start] if start == end else [f"{start}-{end or today}"]  # 只填开始写到今天
    return _safe(_("Collection Slips")) + "_" + days[0]


def step(args, state, path, more):
    """（后台，`pearnly_core.exports.stepped`）打包：一个文件夹，汇总表排最前，后面是全部凭证，边取边写进磁盘上的 ``path``。
    第一次写好汇总表、定下要放哪些凭证与各自的文件名；之后每次取到时间用完为止。上一段写到一半断了，从那段的开头重写。哪一张取不到就整次不成，不给少了图却不说的包。"""
    if not state:
        with companies.acting(args.get("company")):
            return _begin(args.get("params"), path), False
    _rewind(path, state)
    with zipfile.ZipFile(path, "a", zipfile.ZIP_STORED) as pack:
        while state["at"] < len(state["files"]) and more():
            chunk = _batch(state["files"], state["at"])
            for (_file, name, _number, _size), content in zip(chunk, _read(chunk)):  # loop-query: 每批一条查询，一批至多 BATCH_FILES 张
                pack.writestr(f"{state['folder']}/{name}", content)
                state["bytes"] = max(0, state["bytes"] - len(content))
            state["at"] += len(chunk)
        cut = _end(pack)
    return _remember(path, state, cut), state["at"] >= len(state["files"])


def _end(pack) -> int:
    """最后一张图写完的位置：目录从这里开始。"""
    return pack.start_dir


def _remember(path, state, cut) -> dict:
    """记下目录从哪里开始、目录本身：接着写的那一段会盖掉目录，写到一半进程没了就靠它退回这一段做完时的样子。"""
    with open(path, "rb") as handle:
        handle.seek(cut)
        state.update(cut=cut, tail=base64.b64encode(handle.read()).decode("ascii"))
    return state


def _rewind(path, state):
    with open(path, "r+b") as handle:
        handle.truncate(state["cut"])
        handle.seek(state["cut"])
        handle.write(base64.b64decode(state["tail"]))


def _batch(files, start) -> list:
    out, size = [], 0
    for item in files[start:start + BATCH_FILES]:
        if out and size + item[3] > BATCH_BYTES:
            break
        out.append(item)
        size += item[3]
    return out


def _begin(params, path) -> dict:
    from pearnly_core.originals import registered

    rows, payments = selected(params)
    owners = {item.voucher: row for row in rows for item in payments[row.name] if item.voucher}
    found = registered.entries(owners)
    for file, row in owners.items():
        # 能看哪几条收款已由列表同一个判定定下；凭证还得真挂在这一条上，才取它的原件
        if found.get(file, {}).get("attached_to") != (records.DOCTYPE, row.name):
            _unreadable(row.docnum or row.name)
    names = file_names(rows, payments, lambda file: os.path.splitext(found[file]["filename"])[1].lower() or ".jpg")
    folder = _label(params)
    with zipfile.ZipFile(path, "a", zipfile.ZIP_STORED) as pack:
        pack.writestr(f"{folder}/00_{_safe(_('Collection List'))}.xlsx", workbook(params, rows, payments, names))
        cut = _end(pack)
    return _remember(path, {"at": 0, "folder": folder, "filename": folder + ".zip",
                            "files": [[file, name, owners[file].docnum or owners[file].name, found[file]["byte_size"]]
                                      for file, name in names.items()],
                            "bytes": sum(item["byte_size"] for item in found.values())}, cut)


def _unreadable(number):
    frappe.throw(_("The slip of {0} could not be read. Please try again shortly.").format(number))


def _read(chunk) -> list:
    """一批凭证的内容，同时取几张。登记在主线程里读（要数据库），线程里只取原件；一时取不到的再试两次。"""
    from pearnly_core.originals import registered, store

    found = registered.entries([file for file, *_rest in chunk])
    refs = [(found.get(file) or {}).get("ref") for file, *_rest in chunk]

    def fetch(ref):
        started = time.monotonic()
        for wait in (1, 3, None):
            try:
                return store.read(ref)
            except Exception:
                if wait is None or time.monotonic() - started > GIVE_UP_SECONDS:
                    frappe.logger("pearnly.exports").warning("collection slip unreadable", exc_info=True)
                    return None
                time.sleep(wait)

    with ThreadPoolExecutor(READERS) as pool:
        # 每个线程带上当前站点的上下文（取图通道写日志要它）
        jobs = [pool.submit(contextvars.copy_context().run, fetch, ref) if ref else None for ref in refs]
        out = [job.result() if job else registered.content(item[0]) for job, item in zip(jobs, chunk)]  # loop-query: 只有存在本机的，一批至多 BATCH_FILES 张
    for content, item in zip(out, chunk):
        if content is None:
            _unreadable(item[2])
    return out
