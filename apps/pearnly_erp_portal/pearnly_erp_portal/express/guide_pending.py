"""ERP 待处理的引导式（总表 ERP-D-PD）：声明 `express.cc_guide_pending.GUIDES` 点名的产品函数。

清单只转调 `express.pending.listed`（侧栏「待处理」与 CC 工具 ``erp_pending`` 同一个），按本对话公司，五种写账本的单都列（12-22 用户定
待处理都在对话里答；原来只列采购 / 销售），本人没有开单权的不列（交过去也办不了）。码是写账判定的单号（``P:`` / ``S:`` / ``D:`` / ``T:`` /
``C:``）；确定后 `assistant.guide.run.start(业务, doc_ids=[那张], at="asking")` 交给单据引导（业务按 `express.pending.guide_of`）。
单据源核不过（不是本人能写的、不是这家公司的）退回选单那一步、带原因。
"""
from __future__ import annotations

import contextlib
import hashlib
import json

import frappe
from frappe import _

from pearnly_core.assistant.guide import export_files, reasons
from pearnly_core.assistant.guide import writes

LIMIT = 200
DOCUMENTS = "documents"   # 单据维护那份声明的业务 id（同一组函数，清单来源不同）


def _items(ctx, search=None) -> list:
    from pearnly_erp_portal.express import pending

    company, mine = str(ctx.get("company") or ""), pending.writable()
    return [{"code": pending.precheck_id(item["doctype"], item["document"]),
             "name": " · ".join(part for part in (item.get("invoice_no"), item.get("counterparty")) if part) or item["document"],
             "note": " · ".join(part for part in (item.get("reason_label"), item.get("amount"), item.get("date")) if part)}
            for item in pending.listed([company] if company else None, search or None) if item.get("doctype") in mine]


def item_options(ctx, txt="", start=0, page_length=20, codes=None):
    """待处理的单（服务端按待处理页同一口径搜索，清单是全部待处理、内存分页）；``codes`` 给了按原样核。"""
    if codes is not None:
        wanted = {str(code) for code in codes}
        return {"options": [row for row in _items(ctx) if row["code"] in wanted], "more": False}
    rows = _items(ctx, str(txt or "").strip())
    start, size = max(0, int(start or 0)), max(1, int(page_length or 20))
    return {"options": rows[start:start + size], "more": len(rows) > start + size}


def _pending_draft(ctx, values) -> dict:
    return {"draft": str(values["item"])}


def _pending_review(ctx, draft) -> dict:
    rows = {row["code"]: row for row in item_options(ctx, codes=[draft])["options"]}
    row = rows.get(draft) or {"name": draft, "note": ""}
    return {"version": draft, "ready": bool(rows), "problem": "" if rows else "not offered", "problem_text": "", "lines": [],
            "tables": [{"key": "item", "label_key": "guide.step.pending.item", "step": "item",
                        "rows": [{"code": draft, "name": row["name"], "note": row.get("note") or "", "amount": ""}]}], "total": ""}


def _pending_confirm(ctx, values, draft, consent) -> dict:
    """交给单据引导（本段对话里开一次采购 / 销售 / 待处理的单的引导，从判定卡接着走）。"""
    from pearnly_core.assistant.guide import run

    from pearnly_erp_portal.express import pending

    document = str(values["item"])
    # 结果卡写「单号 · 对方」（交出前清单里那一行的名字；交出后多半已不在待处理里），不写内部编号（主会话 11-25）
    shown = next(iter(item_options(ctx, codes=[document])["options"]), None)
    business = pending.guide_of(document)
    if not business:
        return {"returned": {"item": {"reason": "not offered"}}}
    try:
        started = run.start(str(ctx.get("session") or ""), business, doc_ids=[document], at="asking")
    except (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError) as error:
        frappe.db.rollback()
        frappe.clear_messages()
        return {"returned": {"item": {"reason": "pending_refused", "text": _(reasons.said(error))}}}
    return {"status": "entered", "docnum": (shown or {}).get("name") or "", "next": {"run": started.get("run"), "business": business}}


# ── 单据（总表第 14 行单据维护，评估 docs/work/2026-11-24-cc-guided-documents-评估.md，主会话 11-24 审定）──────────────────
# 同一组「交给单据引导」的做法，清单换成对话选择器选的公司与月份里某个方向的全部单据（采购 / 销售列表同一个查询、同一道权限，
# 服务端搜索与翻页：`purchasing.records.rows` / `sales.records.rows`，在本对话公司下执行 `masters.company.acting`，网页查询不改）。
# 操作：处理（交采购 / 销售引导，从判定卡接着走）、导出（网页导出同一个工作簿函数，这家公司这个月这个方向整张列表，文件放进对话）、
# 删除（允许卡；网页同一个删草稿函数，已提交的跳过、结果卡说跳过几张与原因）。ERP 改票面进 CC 是第二批（主会话 11-24），本批没有。

HANDLE, EXPORT, DELETE, VOID, PRINT, NEW, AMEND = "handle", "export", "delete", "void", "print", "new", "amend"
ACTIONS = ((HANDLE, "guide.option.pending.handle"), (NEW, "New"), (AMEND, "Amend"), (EXPORT, "trade.export.action"), (DELETE, "Delete"),
           (VOID, "trade.void"), (PRINT, "Print"))
# 新建、修改（评估 2026-11-30-cc-erp-parity-docs P3，主会话 11-30）：都交采购 / 销售引导先在复核卡上填票面（``at=fill``），再出判定卡、
# 复核、写入（网页同一个 `intake.submit_chat` → `entry.post`）。新建 = 一张没有文件的空白票（`intake.receive_blank`）；修改只有采购
# （网页销售没有「修改」），照网页「修改」= 原单的网页表单等价载荷只覆盖复核卡改过的格、`post(amended_from)`（`intake.receive_amend`），
# 只对还没写进账本的单开放（同作废一个判据：:func:`amendable`）。
# 作废、打印（评估 docs/work/2026-11-30-cc-erp-parity-docs.md P2；主会话 11-30 定：CC 里作废只给还没写进账本的单）。
# 作废：只列已提交、账本状态是空（没接账本）或「录入中」的单（`express.contracts.ledger_word`，同列表「Express 状态」那一格）：
# ERP 作废时排队中的写账件一并撤掉（网页同一个 `entry.cancel` → `express.push.void`），业务闭环；已写进 / 失败 / 结果不明的不列，
# 要作废去单据页。确定时按同一判据再核一次。打印：已提交或已作废的单，网页同一个打印格式（框架原生 `printview.get_html_and_style`，权限走
# 同一个 `printing.context.before_print`，样式内联出 PDF），采购的代收据 / 预扣税凭证走网页同一个 `purchasing.output.voucher`；文件放进对话。
SUBMITTED, VOIDED = "submitted", "void"
PRINT_FORMATS = {"receipt": ("Purchase Document", "Pearnly Purchase Goods Receipt"),
                 "document": ("ERP Sales Document", "Pearnly Sales Document")}
PRINT_WORDS = {"receipt": "Print", "document": "Print", "substitute_receipt": "Substitute Receipt",
               "wht_cert": "Withholding Tax Certificate"}
PDF = "application/pdf"
PURCHASE, SALES = "purchase", "sales"
DIRECTIONS = ((PURCHASE, "guide.option.direction.purchase"), (SALES, "guide.option.direction.sales"))
PAGE_MAX = 50
DRAFT = "draft"   # 采购 / 销售草稿状态（`purchasing.contracts` / `sales.contracts` 的 DRAFT 同值）
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@contextlib.contextmanager
def _acting(ctx):
    from pearnly_erp_portal.masters import company as companies

    with companies.acting(str(ctx.get("company") or "")):
        yield


@contextlib.contextmanager
def _conversation(ctx):
    before = getattr(frappe.local, "pearnly_assistant", None)
    frappe.local.pearnly_assistant = {**(before or {}), "session_id": str(ctx.get("session") or "")}
    try:
        yield
    finally:
        frappe.local.pearnly_assistant = before


def _answer(ctx, key, default=""):
    return (ctx.get("answers") or {}).get(key) or default


def _only(rows, codes):
    wanted = {str(code) for code in codes}
    return {"options": [row for row in rows if row["code"] in wanted], "more": False}


def action_options(ctx, txt="", start=0, page_length=20, codes=None):
    rows = [{"code": code, "name": _(label)} for code, label in ACTIONS]
    return _only(rows, codes) if codes is not None else {"options": rows, "more": False}


def direction_options(ctx, txt="", start=0, page_length=20, codes=None):
    # 修改只有采购（网页销售单没有「修改」）
    rows = [{"code": code, "name": _(label)} for code, label in DIRECTIONS if _answer(ctx, "action") != AMEND or code == PURCHASE]
    return _only(rows, codes) if codes is not None else {"options": rows, "more": False}


def _period(ctx) -> str:
    """对话选择器选的月份（YYYY-MM）；不像月份回空串。"""
    period = str(ctx.get("period") or "")[:7]
    return period if len(period) == 7 and period[4] == "-" and period.replace("-", "").isdigit() else ""


def _records(direction):
    if direction == SALES:
        from pearnly_erp_portal.sales import records
    else:
        from pearnly_erp_portal.purchasing import records
    return records


def _params(ctx, direction, search="") -> dict:
    """列表那一页的筛选：这个月（按单据日期，同网页按月）；销售只列销售记录（收银小票不是 ``S:`` 单，不在这里处理 / 删除）。"""
    params = {"month": _period(ctx)}
    if direction == SALES:
        from pearnly_erp_portal.sales import contracts

        # 网页筛选同一写法（`list_filters.conditions`）：来源不是收银；收银侧按同一条件判出不取（`records._pos_applies`），
        # 销售记录的其余来源（识别、手工、CC / LINE 收单）都留着
        params["conditions"] = [["source", "!=", contracts.SOURCE_POS]]
    if search:
        params["q"] = search
    return params


def _row(direction, row) -> dict:
    party = row.get("buyer_name") if direction == SALES else row.get("supplier_name")
    number = row.get("doc_no") or row.get("system_no") or row.get("name")
    return {"code": f"{'S' if direction == SALES else 'P'}:{row['name']}",
            "name": " · ".join(str(part) for part in (number, party) if part) or row["name"],
            "note": " · ".join(str(part) for part in (row.get("grand_total"), str(row.get("doc_date") or "")[:10]) if part)}


def _named(records, ctx, direction, codes) -> list:
    """选过的那几张：列表同一份条件（本人范围、本公司、这个月）再加按名，一次查回。"""
    prefix = "S" if direction == SALES else "P"
    names = [code.partition(":")[2] for code in codes if code.partition(":")[0] == prefix and code.partition(":")[2]]
    if not names:
        return []
    guard_read = "sales.read" if direction == SALES else "purchase.read"
    from pearnly_erp_portal.access import guard

    guard.require(guard_read)
    filters, _or, _datefield = _query(records, ctx, direction)
    return frappe.get_list(_doctype(records, direction), filters=_both(filters, ["name", "in", names]),
                           fields=list(records.FIELDS), distinct=True, limit_page_length=len(names))


def _doctype(records, direction) -> str:
    return records.DOCTYPE if direction == SALES else "Purchase Document"


def _both(filters, condition):
    """``filters``（原生条件表，或已是嵌套条件）且上 ``condition``。"""
    from pearnly_erp_portal.express import contracts

    if len(filters) > 1 and isinstance(filters[1], str):
        return [filters, "and", condition]
    return contracts.with_ledger_words(filters, condition)


def _query(records, ctx, direction, search=""):
    """列表同一个查询（:func:`_params`），再且上这一操作办得了的条件（:func:`_doable`），然后才按打的字找：条件都在服务端查询里，
    一页就是能办的那几张，翻页的起点 = 已列出的张数（D-108：原来先取一页再剔，最新 20 张都办不了时列表空、「显示更多」不翻页）。"""
    from pearnly_erp_portal.masters import document_search

    filters, _or, datefield = records.query(_params(ctx, direction))
    doable = _doable(_answer(ctx, "action"))
    if doable:
        filters = _both(filters, doable)
    return *document_search.documents(_doctype(records, direction), filters, search or None), datefield


def _doable(action):
    """这一操作办得了的单（原生条件，同 :func:`_fits` 一个判据）：作废、修改 = 已提交、没接账本或账本状态词还是「录入中」、没有账本
    单号；打印 = 已提交或已作废；其余操作不筛（``None``）。"""
    from pearnly_erp_portal.express import contracts

    if action in (VOID, AMEND):
        words = contracts.ledger_word_filter([contracts.ENTERING, ""])[0]
        return contracts.with_ledger_words([["status", "=", SUBMITTED], ["ledger_docnum", "is", "not set"]], words)
    if action == PRINT:
        return ["status", "in", [SUBMITTED, VOIDED]]
    return None


def document_options(ctx, txt="", start=0, page_length=20, codes=None):
    """这家公司这个月这个方向的单据（列表同一个查询：本人范围、本公司、按单据日期），服务端搜索、翻页；``codes`` 给了按原样核
    （同一个查询里按名取回，不在这家这个月里的不回）。"""
    direction = _answer(ctx, "direction")
    if direction not in dict(DIRECTIONS) or not _period(ctx):
        return {"options": [], "more": False}
    records = _records(direction)
    with _acting(ctx):
        if codes is not None:
            wanted = [str(code) for code in codes][:LIMIT]
            by = {item["code"]: item for item in (_row(direction, row) for row in _named(records, ctx, direction, wanted)
                                                   if _fits(_answer(ctx, "action"), row))}
            return {"options": [by[code] for code in wanted if code in by], "more": False}
        start, size = max(0, int(start or 0)), max(1, min(int(page_length or 20), PAGE_MAX))
        from pearnly_erp_portal.access import guard

        guard.require("sales.read" if direction == SALES else "purchase.read")
        filters, or_filters, datefield = _query(records, ctx, direction, str(txt or "").strip())
        rows = frappe.get_list(_doctype(records, direction), filters=filters, or_filters=or_filters, fields=list(records.FIELDS),
                               distinct=True, order_by=f"{datefield} desc, creation desc",  # 同列表默认顺序（`records.rows`）
                               limit_start=start, limit_page_length=size + 1)
    return {"options": [_row(direction, row) for row in rows[:size]], "more": len(rows) > size}


def _fits(action, row) -> bool:
    """这张单能不能做这个操作：作废、修改 = 已提交、没接账本或账本状态还是「录入中」；打印 = 已提交或已作废；其余操作都列。"""
    from pearnly_erp_portal.express import contracts

    status = str(row.get("status") or "")
    if action == AMEND:
        return _fits(VOID, row)   # 修改 = 作废重开：同作废一个判据（方向只有采购，`direction_options`）
    if action == VOID:
        return status == SUBMITTED and not row.get("ledger_docnum") and \
            contracts.ledger_word(row.get("ledger_state"), row.get("ledger_reason")) in ("", contracts.ENTERING)
    if action == PRINT:
        return status in (SUBMITTED, VOIDED)
    return True


def amendable(name) -> bool:
    """这张采购单能不能在 CC 里修改（作废重开）：同 CC 作废一个判据——已提交、还没写进账本（:func:`_fits` 作废那条），写账件也没被
    电脑领走在写（:func:`_being_written`）。提交那一刻（`intake.submit_chat`）再核一次：这期间写进了账本的不改。"""
    row = frappe.db.get_value("Purchase Document", name, ["status", "ledger_docnum", "ledger_state", "ledger_reason"], as_dict=True)
    return bool(row) and _fits(VOID, row) and not _being_written(PURCHASE, name)


def _documents(ctx) -> bool:
    return str(ctx.get("business") or "") == DOCUMENTS


def draft(ctx, values) -> dict:
    if not _documents(ctx):
        return _pending_draft(ctx, values)
    digest = hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()[:16]
    return {"draft": "@".join((str(values.get("action") or ""), digest))}


def _chosen(ctx) -> list:
    action = _answer(ctx, "action")
    if action in (HANDLE, VOID, PRINT, AMEND):
        return [_answer(ctx, "item")]
    return list(_answer(ctx, "items", [])) if action == DELETE else []


def review(ctx, draft) -> dict:
    """复核卡：做什么、哪个方向 + 那一张 / 那几张（导出是这个月这个方向的整张列表，不列单）。"""
    if not _documents(ctx):
        return _pending_review(ctx, draft)
    action, direction = _answer(ctx, "action"), _answer(ctx, "direction")
    chosen = _chosen(ctx)
    rows = {row["code"]: row for row in document_options(ctx, codes=chosen)["options"]} if chosen else {}
    tables = []
    if action not in (EXPORT, NEW):
        key = "items" if action == DELETE else "item"
        tables.append({"key": key, "label_key": "guide.step.pending.items", "step": key,
                       "rows": [{"code": code, "name": rows[code]["name"], "note": rows[code].get("note") or "", "amount": ""}
                                for code in chosen if code in rows]})
    lines = [{"key": "action", "label_key": "guide.step.pending.action", "value": _(dict(ACTIONS).get(action, "")),
              "step": "action"},
             {"key": "direction", "label_key": "guide.q.direction", "value": _(dict(DIRECTIONS).get(direction, "")),
              "step": "direction"}]
    if action == VOID:
        lines.append({"key": "reason", "label_key": "trade.voidReason", "value": " ".join(str(_answer(ctx, "reason")).split()),
                      "step": "reason"})
    if action == PRINT:
        lines.append({"key": "kind", "label_key": "guide.step.documents.kind", "value": _(PRINT_WORDS.get(_answer(ctx, "kind"), "")),
                      "step": "kind"})
    return {"version": draft, "ready": True, "problem": "", "problem_text": "", "lines": lines, "tables": tables, "total": ""}


def _export(ctx, direction) -> dict:
    """网页导出同一个工作簿（`purchasing.output.workbook` / `sales.output.workbook`，同一份筛选与权限）：这家公司这个月这个方向整张列表；行数多的同网页
    转后台（12-22）。"""
    from pearnly_erp_portal.masters import company_export

    output = f"pearnly_erp_portal.{'sales' if direction == SALES else 'purchasing'}.output."
    filename = f"{'sales' if direction == SALES else 'purchase'}-{_period(ctx)}.xlsx"
    with _acting(ctx), _conversation(ctx):
        try:
            return company_export.deliver(ctx.get("company"), count=output + "export_size", build=output + "workbook",
                                          args={"params": {"month": _period(ctx)}}, filename=filename, content_type=XLSX)
        except (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError) as error:
            frappe.clear_messages()
            return {"returned": {"direction": {"reason": "pending_refused", "text": _(reasons.said(error))}}}


def _delete(ctx, direction, codes) -> dict:
    """网页同一个删草稿函数（`purchasing.entry.delete_drafts` / `sales.entry.delete_drafts`：本人范围、整批行锁、全是草稿才删）。网页那个
    函数一批里有非草稿就整批拒；这里先按同一份列表查询筛出草稿交给它，其余跳过：不是草稿的用网页原句，已查不到的（不在这家这个月、
    已被删掉）用「未找到」，结果卡分开说。"""
    if direction == SALES:
        from pearnly_erp_portal.sales import entry
    else:
        from pearnly_erp_portal.purchasing import entry
    with _acting(ctx):
        rows = _named(_records(direction), ctx, direction, codes)
        drafts = [row["name"] for row in rows if str(row.get("status") or "") == DRAFT]
        locked, missing = len(rows) - len(drafts), len(codes) - len(rows)
        why = " · ".join(text for text, count in ((_("Only Draft documents can be deleted"), locked),
                                                   (_("Not found"), missing)) if count)
        if not drafts:
            return {"status": "entered", "deleted": 0, "skipped": locked + missing, "skip_reason_text": why}
        try:
            done = writes.write(entry.delete_drafts, drafts)
        except (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError) as error:
            writes.busy(error)
            frappe.db.rollback()
            frappe.clear_messages()
            return {"returned": {"items": {"reason": "pending_refused", "text": _(reasons.said(error))}}}
    return {"status": "entered", "deleted": int(done.get("deleted") or 0), "skipped": locked + missing, "skip_reason_text": why}


def _one(ctx, direction, code) -> dict | None:
    """选的那一张（列表同一份条件按名查回，且这一操作办得了）；不在了回 None。"""
    rows = _named(_records(direction), ctx, direction, [code])
    row = rows[0] if rows else None
    return row if row and _fits(_answer(ctx, "action"), row) else None


def _void(ctx, direction, code, reason) -> dict:
    """网页同一个作废（`purchasing.entry.cancel` / `sales.entry.cancel`：锁单、库存回冲、排队中的写账件撤掉）。确定前按同一判据再核：
    这期间写进了账本 / 不再是已提交的，退回选单那一步。"""
    if direction == SALES:
        from pearnly_erp_portal.sales import entry
    else:
        from pearnly_erp_portal.purchasing import entry
    with _acting(ctx):
        row = _one(ctx, direction, code)
        if not row or _being_written(direction, row["name"]):
            return {"returned": {"item": {"reason": "not offered"}}}
        try:
            writes.write(entry.cancel, row["name"], " ".join(reason.split()))
        except (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError) as error:
            writes.busy(error)
            frappe.db.rollback()
            frappe.clear_messages()
            return {"returned": {"item": {"reason": "pending_refused", "text": _(reasons.said(error))}}}
    return {"status": "entered", "voided": 1, "label": _row(direction, row)["name"]}


def _being_written(direction, name) -> bool:
    """这张单已在账本里、可能在、或正在写：作废撤不回它，写成后就成了「ERP 作废、账本还在」。这种不在 CC 里作废 / 修改（主会话
    11-30 ①）；判据同网页（`express.written.hold`，12-24：排着但结果不明的也算，原来漏了，修改会写出第二张）。"""
    from pearnly_erp_portal.express import written

    return written.hold("ERP Sales Document" if direction == SALES else "Purchase Document", name) is not None


def _fill(ctx, direction, code) -> dict:
    """新建 / 修改：建好待提交的那条记录，交采购 / 销售引导先填票面（``at=fill``）；结果卡同「处理」（接着那次引导）。修改先按作废
    同一判据再核那一张（这期间写进了账本 / 不再是已提交的，退回选单那一步）。"""
    from pearnly_core.assistant.guide import run

    from pearnly_erp_portal.integrations import intake as chat_intake

    label = ""
    try:
        with _acting(ctx), _conversation(ctx):
            if code:
                row = _one(ctx, direction, code)
                if not row or not amendable(row["name"]):
                    return {"returned": {"item": {"reason": "not offered"}}}
                label = _row(direction, row)["name"]
                made = chat_intake.receive_amend(name=row["name"], session_id=str(ctx.get("session") or ""))
            else:
                made = chat_intake.receive_blank(company=str(ctx.get("company") or ""), direction=direction,
                                                 session_id=str(ctx.get("session") or ""))
        started = run.start(str(ctx.get("session") or ""), direction, doc_ids=[f"I:{made['name']}"], at="fill")
    except (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError) as error:
        frappe.db.rollback()
        frappe.clear_messages()
        return {"returned": {"item" if code else "direction": {"reason": "pending_refused", "text": _(reasons.said(error))}}}
    return {"status": "entered", "label": label or _(dict(ACTIONS)[NEW]), "next": {"run": started.get("run"), "business": direction}}


def kind_options(ctx, txt="", start=0, page_length=20, codes=None):
    """打什么：销售 = 销售单（网页「打印」）；采购 = 收货单（入过库的才有，同网页菜单）、代收据、预扣税凭证（已提交的；预扣税有金额才有）。"""
    direction, code = _answer(ctx, "direction"), _answer(ctx, "item")
    kinds = []
    if direction in dict(DIRECTIONS) and code:
        with _acting(ctx):
            row = _one(ctx, direction, code)
        if row and direction == SALES:
            kinds = ["document"]
        elif row:
            submitted = str(row.get("status") or "") == SUBMITTED
            kinds = [kind for kind, ok in (("receipt", bool(row.get("stock_posted_at"))), ("substitute_receipt", submitted),
                                           ("wht_cert", submitted and float(row.get("wht_amount") or 0) > 0)) if ok]
    rows = [{"code": kind, "name": _(PRINT_WORDS[kind])} for kind in kinds]
    return _only(rows, codes) if codes is not None else {"options": rows, "more": False}


def _print(ctx, direction, code, kind) -> dict:
    """打出来放进对话：打印格式走公用 `printing.pdf.format_pdf`（网页打印同一个格式与权限钩子，库存单卡同一个），凭证走网页同一个 `output.voucher`
    （同网页：凭证挂到单据上，之后再点拿同一份）。"""
    from pearnly_core.assistant import files as chat_files

    with _acting(ctx), _conversation(ctx):
        row = _one(ctx, direction, code)
        if not row or kind not in [item["code"] for item in kind_options(ctx)["options"]]:
            return {"returned": {"kind": {"reason": "not offered"}}}
        number = str(row.get("doc_no") or row.get("system_no") or row["name"]).replace("/", "-")
        filename = f"{number}-{kind}.pdf"
        try:
            if kind in PRINT_FORMATS:
                doctype, print_format = PRINT_FORMATS[kind]
                from pearnly_erp_portal.printing import pdf

                content = pdf.format_pdf(doctype, row["name"], print_format)
            else:
                from pearnly_erp_portal.purchasing import output

                made = output.voucher(row["name"], kind)
                content = frappe.get_doc("File", made["file"]).get_content(encodings=())
            path = chat_files.add_to_conversation(filename, content, PDF)
            filename = str(path).rsplit("/", 1)[-1] or filename   # 对话里存下的名字（放进对话时会把空格等换成 _）
        except (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError) as error:
            frappe.db.rollback()
            frappe.clear_messages()
            return {"returned": {"kind": {"reason": "pending_refused", "text": _(reasons.said(error))}}}
        return {"status": "entered", "label": _row(direction, row)["name"], "files": [{"file": chat_files.resolve(path), "name": filename}]}


def confirm(ctx, values, draft, consent) -> dict:
    if not _documents(ctx):
        return _pending_confirm(ctx, values, draft, consent)
    action, direction = values["action"], values["direction"]
    if action == EXPORT:
        return _export(ctx, direction)
    if action == DELETE:
        return _delete(ctx, direction, [str(code) for code in values["items"]][:LIMIT])
    if action == VOID:
        return _void(ctx, direction, str(values["item"]), str(values.get("reason") or ""))
    if action == PRINT:
        return _print(ctx, direction, str(values["item"]), str(values.get("kind") or ""))
    if action in (NEW, AMEND):
        return _fill(ctx, direction, str(values.get("item") or "") if action == AMEND else "")
    document = str(values["item"])
    shown = next(iter(document_options(ctx, codes=[document])["options"]), None)
    if not shown:
        return {"returned": {"item": {"reason": "not offered"}}}
    handed = _pending_confirm(ctx, {"item": document}, draft, consent)
    return {**handed, "label": shown["name"]} if handed.get("next") else handed


def result(ctx, draft):
    """结果卡（现算，确定回包在 ``ctx["done"]``）：交给单据引导的写那张单（单号 · 对方）；导出的放文件；删除的说删了几张，
    有跳过的（不是草稿）带网页同一句原因；一张没删标「已跳过」。"""
    done = ctx.get("done") or {}
    if not isinstance(done, dict):
        return None
    if done.get(export_files.JOB):  # 导出转了后台的：还在做就等，没做成写原因，做好了照下面放文件
        done = export_files.settled(ctx, done)
        if done.get("files") is None:
            return done
    if done.get("next"):
        return {**done, "status": "ready", "docnum": str(done.get("label") or "")}
    if done.get("files") is not None:
        return {**done, "status": "ready"}
    if done.get("voided"):
        return {**done, "status": "ready", "docnum": str(done.get("label") or ""), "reason_text": _("trade.state.void")}
    if "deleted" in done:
        deleted, skipped = int(done.get("deleted") or 0), int(done.get("skipped") or 0)
        why = str(done.get("skip_reason_text") or "")
        if not deleted:
            return {**done, "status": "held", "reason_text": why}
        text = _("intake.delete.done").format(deleted)
        return {**done, "status": "ready", "reason_text": f"{text} · {why}" if skipped and why else text}
    return None
