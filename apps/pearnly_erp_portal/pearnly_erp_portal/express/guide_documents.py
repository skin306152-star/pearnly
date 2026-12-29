"""ERP 采购 / 销售的引导式（CC 对话里点「采购」「销售」交票，documents 出题源）：声明 `express.cc_guides.GUIDES` 点名的产品函数。

一次引导：交文件 → 识别 → 题卡（出题与记答全走写账前置判定，`express.precheck` 认 ``I:<收单记录>``，不在这里）→ 复核 → 确定 → 结果。
直写、代录同一条路，只在确定之后分叉（直写 = 这里的 :func:`confirm` 提交成 ERP 单、提交即排直写；代录 = 引擎交 `hand_in`）。
每个函数只转调已有的服务函数，不另写规则：

- 交文件 / 识别：ERP 对话收单 `integrations.intake.receive_chat` / `run_chat`（同 LINE 收单、同代录放文件；方向按菜单上点的业务，不猜），
  识别状态同代录资料区（`operator.uploads`）。
- 复核：票面形状与标记照共用契约 `pearnly_core.write_precheck.review`；改一格写回收单记录的识别结果（提交时 `build_payload` 照它拼，
  直写与代录都带上）。合计与税额按网页同一个算法算（`intake.totals`），不能直接改。
- 确定：网页同一个入账函数（`intake.submit_chat`，请求号按记录固定、一张只入一次）。在对话里提交，排直写带上这段对话
  （`conversation.for_session`），写进本对话账套、过写入计划的门。
- 结果：单据上的写账状态（`cc_tools._outcome`，同对话推送结果）。

``ctx`` 同引擎：``{session, user, business, company, ledger, period, answers, run, draft}``。
"""
from __future__ import annotations

import contextlib
import json
from decimal import Decimal

import frappe
from frappe import _

from pearnly_core.write_precheck import review as card

INTAKE = "I"
# 票面格 ↔ 收单记录识别结果的键（两个方向各一份；合计、税额是算出来的，不在这里）
FACE_KEYS = {
    "purchase": {"doc_no": "doc_no", "party_name": "supplier_name", "party_tax": "supplier_tax_id",
                 "party_branch": "supplier_branch_no", "date": "doc_date", "due_date": "printed_due"},
    "sales": {"doc_no": "doc_no", "party_name": "buyer_name", "party_tax": "buyer_tax_id",
              "party_branch": "buyer_branch_no", "date": "doc_date", "due_date": "printed_due"},
}
PRINTED = "printed_total"      # 票面合计：只在识别读到的合计与明细对不上时给（`_row`）
DEPARTMENT = "department"      # 从清单里选的那一格（12-22）：没有部门的公司不出；空 = 不记
LINE_KEYS = ("description", "qty", "unit_price")   # 明细里能改的列（金额 = 数量 × 单价，网页同算；单位只看，网页这一栏也是收起来的）
# 改不了的格（原因码给页面，页面按码出四语）
COMPUTED = "computed"
AMOUNT_INVALID = "amount_invalid"   # 数量 / 单价 / 票面合计填的不是能用的数（词条 guide.reason.amount_invalid）
NOT_AVAILABLE = "not_available"
# 结果行状态（引擎约定 entered / queued / held / failed）
ENTERED, QUEUED, HELD, FAILED = "entered", "queued", "held", "failed"
UNCONFIRMED = "unconfirmed"   # 写账结果不明：账本里可能有、还没核对（页面显示「结果不明」，不算失败也不算跳过）


@contextlib.contextmanager
def _conversation(ctx):
    """调服务时带上这段对话（本对话账套、对话附件、写入计划都按它认），出来还原。"""
    before = getattr(frappe.local, "pearnly_assistant", None)
    frappe.local.pearnly_assistant = {**(before or {}), "session_id": str(ctx.get("session") or "")}
    try:
        yield
    finally:
        frappe.local.pearnly_assistant = before


def _company(ctx) -> str:
    return str(ctx.get("company") or "")


def _direction(ctx) -> str:
    business = str(ctx.get("business") or "")
    if business not in FACE_KEYS:
        frappe.throw(_("Invalid request"))
    return business


def _record(ctx, doc_id):
    """``I:<记录>`` → 本人、对话来的、这家公司的收单记录行（`operator._intake`）；别的回 None。"""
    from pearnly_erp_portal.express import operator

    if str(doc_id or "").partition(":")[0] != INTAKE:
        return None
    return operator._intake(_company(ctx), str(doc_id))


def _ids(doc_ids) -> list:
    return list(dict.fromkeys(str(doc_id) for doc_id in doc_ids or () if doc_id))


# 一次取回的列：判据 + 复核票面与合计（`intake.build_payload` 读的那几列）+ 提交前的付款 / 行
RECORD_FIELDS = ["name", "source", "sent_by", "company", "direction", "status", "purchase", "sales_document", "modified",
                 "result", "line_choices", "is_paid", "payment_method", "warehouse", "item_kind", "party", "source_file_name",
                 "file_hash", "amends", "creation"]


def _records(ctx, doc_ids) -> dict:
    """这批 ``I:<记录>`` 一次取回（同 `operator._intake` 的判据：本人、对话来的、这家公司的、有这类单据的开单权）：
    ``{doc_id: 记录}``；别的不在里面。"""
    from pearnly_erp_portal.access import guard
    from pearnly_erp_portal.integrations import intake as chat_intake

    names = {str(doc_id).partition(":")[2]: str(doc_id) for doc_id in _ids(doc_ids)
             if str(doc_id).partition(":")[0] == INTAKE and str(doc_id).partition(":")[2]}
    if not names:
        return {}
    allowed = {direction for direction, capability in chat_intake.DIRECTION_CAPABILITY.items() if guard.has(capability)}
    rows = frappe.get_all(chat_intake.DOCTYPE, filters={"name": ["in", list(names)], "source": chat_intake.SOURCE_CC,
                                                        "sent_by": frappe.session.user, "company": _company(ctx)},
                          fields=RECORD_FIELDS, limit_page_length=len(names))
    return {names[row.name]: row for row in rows if row.direction in allowed}


DOCUMENT_PREFIXES = {"P": "purchase", "S": "sales"}   # 已经是 ERP 单据的（待处理、代录待录清单里的 P: / S:）


def _prefix_of(direction) -> str:
    """方向 → ERP 单据编号的前缀（``P`` / ``S``）。"""
    return next(prefix for prefix, value in DOCUMENT_PREFIXES.items() if value == direction)


def direction_of(doc_id) -> str | None:
    """这张单是采购还是销售（别的引导交单给 documents 源时定业务用，公开）：``P:`` / ``S:`` 按前缀，``I:`` 按收单记录；
    读不到回 None。"""
    prefix, _sep, name = str(doc_id or "").partition(":")
    if prefix in DOCUMENT_PREFIXES and name:
        return DOCUMENT_PREFIXES[prefix]
    if prefix == INTAKE and name:
        from pearnly_erp_portal.integrations import intake as chat_intake

        found = frappe.db.get_value(chat_intake.DOCTYPE, name, ["direction", "sent_by"], as_dict=True)
        return str(found.direction) if found and found.sent_by == frappe.session.user else None
    return None


def _document_row(doc_id):
    """``P:`` / ``S:`` → (种类, 单据)：单据页同一判据（`cc_tools._row`：查看权 / 公司可见 / 岗位勾了只看自己的才只看本人录入的）；看不到回 None。"""
    from pearnly_erp_portal.express import cc_tools

    kind, name = cc_tools._parse(doc_id)
    if kind is None or kind.code not in DOCUMENT_PREFIXES.values():
        return None
    row = cc_tools._row(kind, name)
    return (kind, frappe.get_doc(kind.doctype, name)) if row not in (None, cc_tools.NOT_PERMITTED, cc_tools.POS_OFF) else None


def _document_review(doc_id, kind, doc) -> dict:
    """已经是 ERP 单据的一行复核票面（改要回单据页走网页的修改，这里只看：``editable`` 为空）。"""
    from pearnly_erp_portal.express import push

    party = ("supplier_name", "supplier_tax_id", "supplier_branch_no") if kind.code == "purchase" else \
        ("buyer_name", "buyer_tax_id", "buyer_branch_no")
    fields = {"doc_no": doc.get("doc_no") or doc.get("system_no"), "party_name": doc.get(party[0]), "party_tax": doc.get(party[1]),
              "party_branch": doc.get(party[2]), "date": doc.get("doc_date"), "due_date": push.due_of(kind.doctype, doc), "subtotal": doc.get("subtotal"),
              "vat": doc.get("vat_amount"), "total": doc.get("grand_total"),
              "lines": [{"description": row.get("description"), "qty": row.get("qty"), "unit": row.get("unit"), "unit_price": row.get("unit_price"),
                         "amount": row.get("amount")} for row in doc.get("lines") or ()]}
    face = card.face(fields)
    marks = card.check(face)
    if doc.get(DEPARTMENT):
        face[DEPARTMENT] = doc.get(DEPARTMENT)
    return {"doc_id": doc_id, "direction": kind.code, "version": str(doc.get("modified") or ""), "face": face,
            "marks": marks["marks"], "cells": marks["cells"], "blocking": marks["blocking"], "editable": []}


# ── 交文件 / 识别 ────────────────────────────────────────────────────────────


def intake(ctx, file_ids) -> dict:
    """卡上交的文件交识别：每份一条收单记录（方向按业务），回识别批次（= 收单记录名）。同一份文件再交回原来那条
    （请求键 = 对话文件编号：不重复识别、不重复收费；上次失败的才重来）。交不进去的回 ``refused``（文件 → 原因码）。"""
    from pearnly_core.assistant import files
    from pearnly_erp_portal.integrations import intake as chat_intake

    # 输入框交票没点业务（``guessed``，引擎先按采购开卡）：不定方向，同代录放文件——先按采购读、票上卖方是本公司改读销售
    # （`intake.receive_chat`），卡片再按读出的方向改投
    direction = "" if ctx.get("guessed") else _direction(ctx)
    batches, refused = [], {}
    with _conversation(ctx):
        for file_id in list(dict.fromkeys(str(item) for item in file_ids or () if item)):
            filename, content = files.attachment(file_id)  # loop-query: 卡上一次交的文件，逐份交
            # 每份文件一条收单记录交识别（同代录放文件）
            try:
                found = chat_intake.receive_chat(company=_company(ctx), direction=direction, filename=filename,  # loop-query: 逐份交
                                                 content=content, request_key=file_id, session_id=str(ctx.get("session") or ""))
            except frappe.ValidationError as error:
                # 这一份交不进（读不了的文件等）：同 Cowork 记下原因、接着交下一份（原来整次交文件 500）；没有权限照旧整次拒绝
                frappe.clear_messages()
                refused[file_id] = str(error)[:200]
                continue
            if found.get("status") == chat_intake.FAILED:
                refused[file_id] = str(found.get("reason") or "failed")
            else:
                batches.append(found["name"])
    return {"batches": batches, "refused": refused}


def uploads(ctx, batches) -> dict:
    """这几份识别到哪了（只读，同代录资料区）：每份的状态与识别出的票（``I:<记录>``，一个文件几张票各一条）；
    还有在读的回 ``wait``。识别出的票只列还等着提交的（已提交的另由结果读）。"""
    from pearnly_core.express_operator import shapes
    from pearnly_erp_portal.express import operator

    names = [str(batch) for batch in batches or () if batch]
    found = operator.uploads(_company(ctx), "", names) if names else {}
    files, doc_ids, wait = [], [], False
    for batch in names:
        state = found.get(batch)
        if state is None:
            files.append({"batch": batch, "state": FAILED, "reason": NOT_AVAILABLE})
            continue
        files.append({"batch": batch, "state": state["state"], **({"reason": state["code"]} if state.get("code") else {}),
                      **({"reason_text": state["message"]} if state.get("message") else {}),
                      **shapes.guide_progress(state)})   # 读到第几页、识别出几张
        if state["state"] in ("queued", "reading"):
            wait = True
        for document in state.get("documents") or ():
            doc_ids.append(document["doc_id"])
    return {"files": files, "doc_ids": list(dict.fromkeys(doc_ids)), "wait": wait}


# ── 复核 ─────────────────────────────────────────────────────────────────────


def _fields(doc, result) -> dict:
    """收单记录 → 共用复核卡的票面（金额按网页同一算法算）。"""
    from pearnly_erp_portal.integrations import intake as chat_intake
    from pearnly_erp_portal.purchasing import amendment

    keys = FACE_KEYS[doc.direction]
    totals = chat_intake.totals(doc, result)
    fields = {face: result.get(key) for face, key in keys.items()}
    fields.update(subtotal=totals.get("subtotal"), vat=totals.get("vat_amount"), total=totals.get("grand_total"),
                  grand_total=totals.get("grand_total"), net_payable=totals.get("net_payable"))
    lines = []
    for row in result.get("lines") or ():
        qty, price = card.amount(row.get("qty")), card.amount(row.get("unit_price"))
        line_amount = qty * price if isinstance(qty, Decimal) and isinstance(price, Decimal) else row.get("amount")
        lines.append({"description": row.get("description"), "qty": row.get("qty"), "unit": row.get("unit") or row.get(amendment.UNIT_SHOWN), "unit_price": row.get("unit_price"),
                      "amount": line_amount})
    fields["lines"] = lines
    return fields


def _stopped(doc, result, found) -> str | None:
    """这张照此刻的数写账会不会停在票面合计上（写账前同一个判据 `contracts.printed_hold`，``found`` 是 `intake.totals`）。
    手工新建的、修改手工单的不核。"""
    from pearnly_erp_portal.express import contracts
    from pearnly_erp_portal.integrations import intake as chat_intake
    from pearnly_erp_portal.purchasing import amendment
    from pearnly_erp_portal.recognition import checks

    marks = checks.marks(result)
    return contracts.printed_hold(bool(chat_intake.recognized(doc) or result.get(amendment.RECOGNIZED)), marks["printed_total"],
                                  found.get("grand_total"), found.get("net_payable") if doc.direction == "purchase" else None,
                                  result.get(checks.CONFIRMED_TOTAL))


def _confirm_total(doc, result, agreed) -> None:
    """改了数量 / 单价 / 加删行之后：改之前合计对得上票面的（``agreed``），差额就是人改出来的，记下改后的合计，
    写账按它（用户 11-09「可就地改、确定才录入」，D-23）。改之前就对不上的（读错、缺页）不记，照旧核票面合计。"""
    from pearnly_erp_portal.integrations import intake as chat_intake
    from pearnly_erp_portal.recognition import checks

    if agreed:
        result[checks.CONFIRMED_TOTAL] = chat_intake.totals(doc, result).get("grand_total") or 0


def _keep_read(result, agreed) -> None:
    """第一次改数之前把识别读到的明细留一份：小票「抵不抵」重算时按它判（`purchasing.recognition.with_vat_choice`）。"""
    from pearnly_erp_portal.recognition import checks

    if agreed and checks.READ_LINES not in result:
        result[checks.READ_LINES] = [dict(row) for row in result.get("lines") or ()]


def _department_choices(company, shown=()) -> dict:
    """复核卡「部门」一格的下拉：不记部门 + 这家公司启用的；``shown``：单上已经挂着、不在清单里的也列（只看得到名称）。没有部门回空。"""
    from pearnly_erp_portal.masters import document_department

    rows = document_department.options(company)
    missing = document_department.labels(set(filter(None, shown)) - {row["code"] for row in rows})
    rows += [{"code": code, "name": name} for code, name in missing.items()]
    return {DEPARTMENT: {"label": _("Department"), "options": [{"code": "", "name": _("guide.option.department.__none__")}, *rows]}} \
        if rows else {}


def _department(doc, result) -> str:
    """这张票此刻记哪个部门（档名，空 = 不记）：卡上改过的，没改过是提交时会取的那个（`intake.department_of`）。"""
    from pearnly_erp_portal.integrations import intake as chat_intake

    return chat_intake.department_of(doc, result) or ""


def _version(doc) -> str:
    return str(doc.modified or "")


def _row(doc_id, doc, departments=None) -> dict:
    """``departments``：这家公司有没有部门（一批只查一次）；不给就现查。"""
    from pearnly_erp_portal.integrations import intake as chat_intake
    from pearnly_erp_portal.masters import document_department

    result = json.loads(doc.result or "{}")
    fields = _fields(doc, result)
    face = card.face(fields)
    if document_department.used(doc.company) if departments is None else departments:
        face[DEPARTMENT] = _department(doc, result)
    marks = card.check(face, card.unsettled_face(result.get("unsettled"), "seller" if doc.direction == "purchase" else "buyer",
                                                    {"invoice_number": result.get("doc_no"), "buyer_tax": result.get("buyer_tax_id"),
                                                     "seller_tax": result.get("supplier_tax_id") or result.get("seller_tax_id")}))
    if chat_intake.supplier_missing(doc, result) or (
            doc.direction == "purchase" and not chat_intake.recognized(doc) and not face["party_name"]):
        # 缺供应商的采购提交不了：这一张不往下走，说「缺少供应商」，填好才放行（识别的同 LINE 出卡，D-134；手工新建、修改的看票面这一格）
        marks["blocking"].append("party_name")
    if not chat_intake.recognized(doc):
        # 手工新建 / 修改（没有文件）：票面还没填出一行有名称的明细时，网页同一个入账函数提交不了（明细必填），
        # 也判不出写账要定的项——这一张不往下走（同写不进账本的格），填好才放行
        if not any(line["description"] for line in face["lines"]):
            marks["blocking"].append("lines")
    from pearnly_erp_portal.recognition import checks

    held = _stopped(doc, result, fields) if fields.get("total") is not None else None
    if held or (chat_intake.recognized(doc) and result.get(checks.PRINTED_BY_USER) is not None):
        # 识别读到的合计与明细对不上：写账前会停下的，这里就标出来、给「票面合计」一格改（同网页单据页那一栏），这一张先不写（D-23）
        printed = checks.marks(result)["printed_total"]
        face[PRINTED] = "" if printed is None else f"{printed:.2f}"
    if held:
        from pearnly_erp_portal.express import pending

        marks["cells"][PRINTED] = card.AMOUNT
        marks["blocking"].append(PRINTED)
        marks["marks"] = [code for code in card.MARKS if code in marks["marks"] or code == card.AMOUNT]
    editable = [*FACE_KEYS[doc.direction], *((PRINTED,) if PRINTED in face else ()), *((DEPARTMENT,) if DEPARTMENT in face else ()),
                *(f"lines.{index}.{column}" for index in range(len(face["lines"])) for column in LINE_KEYS), card.ADD_LINE,
                *(f"lines.{index}.{card.REMOVE}" for index in range(len(face["lines"])))]
    return {"doc_id": doc_id, "direction": doc.direction, "version": _version(doc), "face": face, "marks": marks["marks"],
            "cells": marks["cells"], "blocking": marks["blocking"], "editable": editable,
            **({"blocking_text": {PRINTED: pending.known_label(held)}} if held else {})}


def review(ctx, doc_ids) -> dict:
    """复核卡：每张一行票面与标记（标记不拦，``blocking`` 那几格写不进账本、这一张这次不写）。不是本人的 / 识别没成的不列；
    已提交成 ERP 单的（写入时停在要人选、答完回到复核，12-24 D-70）按那张单的票面列，不能在卡上改。"""
    from pearnly_erp_portal.integrations import intake as chat_intake

    from pearnly_erp_portal.masters import document_department

    found = _records(ctx, doc_ids)
    used = document_department.used(_company(ctx))
    rows = []
    for doc_id in _ids(doc_ids):
        if doc_id.partition(":")[0] in DOCUMENT_PREFIXES:
            got = _document_row(doc_id)  # loop-query: 已经是 ERP 单据的按单据页同一判据逐张读，一次引导最多一张卡（引擎 DOCS_MAX）
            if got:
                rows.append(_document_review(doc_id, *got))
            continue
        row = found.get(doc_id)
        document = (row.purchase if row.direction == "purchase" else row.sales_document) if row and row.status == chat_intake.CONFIRMED else None
        if document:
            got = _document_row(f"{_prefix_of(row.direction)}:{document}")  # loop-query: 同上，按单据逐张读
            if got:
                rows.append(_document_review(doc_id, *got))
            continue
        if row is None or row.status != chat_intake.READY:
            continue
        rows.append(_row(doc_id, row, used))  # loop-query: 合计按网页同一个算法逐张算（intake.totals），一次引导最多一张卡（引擎 DOCS_MAX）
    shown = [row["face"].get(DEPARTMENT) for row in rows]
    choices = _department_choices(_company(ctx), shown) if used or any(shown) else {}
    return {"rows": rows, **({"choices": choices} if choices else {})}


def edit(ctx, doc_id, field, value) -> dict:
    """就地改一格，写回收单记录的识别结果（锁住这一行、只认本人、只认还没提交的）。能改：单号、对方名、税号、分店、日期、
    部门（从清单选），明细的说明 / 数量 / 单价，明细加一行 / 删一行（每行的选择跟着对齐，:func:`_relined`）；合计、税额、明细金额由网页同一算法算，
    改了回 ``refused: computed``。回改后的这一行。"""
    from pearnly_erp_portal.integrations import intake as chat_intake

    row = _record(ctx, doc_id)
    if row is None:
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    doc = chat_intake._owned(row.name, lock=True)
    if doc.status != chat_intake.READY:
        return {"refused": NOT_AVAILABLE}
    field = str(field or "")
    if field in card.MONEY_FIELDS:
        return {"refused": COMPUTED}
    keys = FACE_KEYS[doc.direction]
    result = json.loads(doc.result or "{}")
    op, at = card.line_op(field)
    from pearnly_erp_portal.recognition import checks

    before = chat_intake.totals(doc, result)
    # 改之前合计对不对得上（票面的，或人先前确认过的）；明细删光时合计是 0 / 算不出，记的也是 0，接着算人改的
    agreed = bool(before) and not _stopped(doc, result, before) or (
        checks.CONFIRMED_TOTAL in result
        and checks.money(result[checks.CONFIRMED_TOTAL]) == checks.money(before.get("grand_total") or 0))
    if field == PRINTED:
        value = card.amount(value)
        if not isinstance(value, Decimal) or value <= 0:
            return {"refused": AMOUNT_INVALID}
        result[checks.PRINTED_BY_USER] = str(value)
    elif field in keys:
        face, _marks = card.edit(card.face(_fields(doc, result)), field, value)
        if face[field] != str(result.get(keys[field]) or ""):
            _named_after_all(doc, field, face[field])
        result[keys[field]] = face[field]
    elif field == DEPARTMENT:
        from pearnly_erp_portal.masters import document_department

        # 选的要是这家公司启用的部门（原来挂着的停用部门照旧留），空 = 不记
        result[chat_intake.DEPARTMENT] = document_department.choose(doc.company, value, keep=_department(doc, result)) or ""
    elif op:
        _keep_read(result, agreed)
        # 加一行 / 删一行（手工新建的空白票、改识别结果）：明细与每行的选择一起改，判定卡的行题按新的行问
        lines = result.setdefault("lines", [])
        if op == "add":
            # 「不可抵扣的增值税」那一行始终在最后（`purchasing.recognition._finish`），新行加在它前面，每行的选择才不错位
            from pearnly_erp_portal.products import line_rules

            at = len(lines) - int(bool(lines) and bool(lines[-1].get(line_rules.NON_CLAIMABLE_VAT)))
            lines.insert(at, {"description": "", "qty": "1", "unit_price": "0"})   # 网页新明细同样默认数量 1、单价 0
        elif op == card.REMOVE and at < len(lines):
            del lines[at]
        else:
            frappe.throw(_("Invalid request"))
        _relined(doc, result, op, at)
        _confirm_total(doc, result, agreed)
    else:
        head, _sep, rest = field.partition(".")
        index, _sep, column = rest.partition(".")
        lines = result.get("lines") or []
        if head != "lines" or column not in card.LINE_FIELDS or not index.isdigit() or int(index) >= len(lines):
            frappe.throw(_("Invalid request"))
        if column not in LINE_KEYS:
            return {"refused": COMPUTED}
        if column != "description" and card.amount(value) is card.NOT_A_NUMBER:
            # 数量 / 单价不是数字：不存（收单记录按网页同一算法算合计，存进去取卡、确定都会出错；12-04 真机 E9 填 abc）
            return {"refused": AMOUNT_INVALID}
        if column != "description":
            _keep_read(result, agreed)
        lines[int(index)][column] = card._text(value)
        if before and column != "description" and not chat_intake.totals(doc, result):
            # 网页同一算法算不出（数量 0 / 负数等）：不存（12-14 拼车补验 P1：数量改成 0 存进去，之后取卡、确定、改都「值无效」，
            # 卡刷新后整张消失、改不回）
            return {"refused": AMOUNT_INVALID}
        if column == "description":
            _relined(doc, result, "named", int(index))
        else:
            _confirm_total(doc, result, agreed)
    doc.result = json.dumps(result, ensure_ascii=False, default=str)
    doc.save(ignore_permissions=True)
    return _row(str(doc_id), doc)


def _named_after_all(doc, field, value) -> None:
    """先答了「散客」/ 现金客户（采购：一般供应商），再在卡上写了对方名称或税号：以写的为准，按票面的对方认。原来入账时照旧换成散客，改的不起作用
    （12-29）。选的是具体一家的不动。"""
    from pearnly_erp_portal.express import walk_in
    from pearnly_erp_portal.integrations import line_flow

    if field in ("party_name", "party_tax") and str(value or "").strip() and doc.party \
            and (doc.party == line_flow.FALLBACK or doc.direction == "sales" and walk_in.cash_customer(doc.party)):
        doc.party = line_flow.FROM_DOCUMENT


def _relined(doc, result, op, index=-1) -> None:
    """复核卡改了明细：这张票上存的每行选择（`integrations.line_items` 存的 ``line_choices``）跟着对齐，判定卡的行题按新的行问。
    ``op``：``add`` 在第 ``index`` 行加一行（还没写名称，同识别时没名称的行：不选不问）、``remove`` 删第 ``index`` 行、``named`` 第 ``index`` 行
    写了名称（原来没选过的按识别时同一个预选补上：`line_memory.suggest`，对方按 `line_items._party`，有入库行补预填仓
    `line_items._place`）。改版前识别的票（没存选择）不动；改完写回 ``doc.line_choices``（调用方保存）。"""
    from pearnly_erp_portal.integrations import line_items
    from pearnly_erp_portal.products import line_memory

    value = line_items.choices_of(doc)
    if value is None:
        return
    lines = value["lines"]
    if op == "add":
        lines.insert(index, None)
    elif op == card.REMOVE and 0 <= index < len(lines):
        del lines[index]
    elif op == "named" and 0 <= index < len(lines) and lines[index] is None:
        rows = result.get("lines") or []
        row = rows[index] if index < len(rows) else None
        if isinstance(row, dict) and str(row.get("description") or "").strip():
            tax, name = line_items._party(doc, result)
            found = line_memory.suggest(row, company=doc.company, direction=doc.direction, party_tax=tax, party_name=name,
                                        expense=doc.direction == "purchase" and result.get("doc_kind") == "expense")
            lines[index] = {"item_type": found["item_type"], "product": found.get("product"), "decided": bool(found["decided"]),
                            "new": False}
            line_items._place(doc, value, {})
    doc.line_choices = json.dumps(value, ensure_ascii=False)


# ── 拒绝与撤回 ──────────────────────────────────────────────────────────────


def _flip(ctx, doc_ids, before, after) -> dict:
    """本人、这家公司、对话来的、还没提交的收单记录从 ``before`` 改成 ``after``（锁住逐行改）；回真的改了的。别的单据不动。"""
    from pearnly_erp_portal.express import operator
    from pearnly_erp_portal.integrations import intake as chat_intake

    done = []
    for doc_id in _ids(doc_ids):
        row = _record(ctx, doc_id)  # loop-query: 一张卡上的票，最多一张卡（引擎 DOCS_MAX）
        if row is None or row.status != before or operator._submitted(row):
            continue
        doc = chat_intake._owned(row.name, lock=True)  # loop-query: 逐张加锁改状态，最多一张卡（引擎 DOCS_MAX）
        if doc.status != before:
            continue
        doc.status = after
        doc.save(ignore_permissions=True)
        done.append(doc_id)
    return {"doc_ids": done}


def reject(ctx, doc_ids) -> dict:
    """卡上点「拒绝」：卡上还等着提交的收单记录标「已拒绝」（不删源文件），代录待录、资料区都不再列（只列 ready）。"""
    from pearnly_erp_portal.integrations import intake as chat_intake

    return _flip(ctx, doc_ids, chat_intake.READY, chat_intake.REJECTED)


def restore(ctx, doc_ids) -> dict:
    """撤回拒绝：回到 ready，识别结果都在，不重识别、不扣费。"""
    from pearnly_erp_portal.integrations import intake as chat_intake

    return _flip(ctx, doc_ids, chat_intake.REJECTED, chat_intake.READY)


# ── 确定（直写）与结果 ────────────────────────────────────────────────────────


def confirm(ctx, doc_ids, consent) -> dict:
    """直写：逐张用网页同一个入账函数提交（提交即排直写，带上这段对话：写进本对话账套、过写入计划的门）。代录不经这里。
    一张提交不了（还有没定的行、付款没定、规则不过、出错）这一张留下、原因原样，其余照常。``consent`` 由引擎存档。"""
    from pearnly_core.assistant.guide import reasons
    from pearnly_core.transaction import conflicts
    from pearnly_erp_portal.express import conversation
    from pearnly_erp_portal.integrations import intake as chat_intake

    docs = []
    found = _records(ctx, doc_ids)
    with _conversation(ctx), conversation.for_session(str(ctx.get("session") or "")):
        for doc_id in _ids(doc_ids):
            if doc_id.partition(":")[0] in DOCUMENT_PREFIXES:
                docs.append(push_document(ctx, doc_id))  # loop-query: 已经是 ERP 单据的逐张推（对话推送同一条），最多一张卡（引擎 DOCS_MAX）
                continue
            row = found.get(doc_id)
            if row is None:
                docs.append({"doc_id": doc_id, "status": HELD, "reason": "not_permitted"})
                continue
            problem = _not_ready(row)  # loop-query: 付款按对方记住的要查记忆（每张一次），一次引导最多一张卡（引擎 DOCS_MAX）
            if problem:
                frappe.db.commit()  # 记住的付款写回了记录也留着
                docs.append({"doc_id": doc_id, "status": HELD, "reason": problem,
                             "reason_text": _held_text(row)})  # loop-query: 留下的那张查一次这家的仓数，最多一张卡（引擎 DOCS_MAX）
                continue
            frappe.db.commit()  # 核的时候记住的付款写回了记录：先落下，下面这一张整笔重来时不带走
            try:
                # 逐张用网页同一个入账函数提交、一张一事务（同代录开录 `operator._submit_intake`）；撞数据库冲突整笔重来，同网页提交
                # （`purchasing.api._fresh`）：固定请求号，重来只有一张
                created = conflicts.attempt(chat_intake.submit_chat, row.name, busy=True)  # loop-query: 一张一事务提交，最多一张卡（引擎 DOCS_MAX）
            except Exception as error:  # noqa: BLE001 — 只说这一张：前面几张已经入账，不能整张卡写成失败（12-23）
                frappe.db.rollback()
                frappe.clear_messages()
                if conflicts.is_busy(error) and not any(item["status"] == QUEUED for item in docs):
                    raise  # 一张都没入账：留在确定那一步，用原按钮再交（`guide.run._busy_back`）
                if not isinstance(error, (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError)):
                    frappe.log_error(title="ERP guide submit failed", reference_doctype=chat_intake.DOCTYPE, reference_name=row.name)
                # 网页同一个入账函数拒了（单位未定义、主档停用……）：这一张没办成、原因原样（结果卡状态「失败」，同代录块）
                docs.append({"doc_id": doc_id, "status": FAILED, "reason_text": reasons.failure(error)[1][:300]})
                continue
            frappe.db.commit()  # 一张一提交：后面一张出错回滚不带走前面已入账的
            if created.get("duplicate"):
                # 早已提交成 ERP 单（写入时停在要人选、答完再确定，D-70）：不再建单，照对话推送把那一张重新交去写
                docs.append({**push_document(ctx, doc_id, f"{_prefix_of(row.direction)}:{created['name']}"), "document": created["name"]})  # loop-query: 同上，逐张
                continue
            docs.append({"doc_id": doc_id, "status": QUEUED, "document": created.get("name")})
    return {"status": "done", "docs": docs}


def push_document(ctx, doc_id, document="") -> dict:
    """已经是 ERP 单据的（待处理里停下的、代录待录里的）：对话推送同一条（`cc_tools._push_one`：写入计划的门、本对话账套、
    结果不明不再推、交给代录的不接）。``document``：推送工具认的编号，与 ``doc_id`` 不同时给（`guide_posted`）。"""
    from pearnly_erp_portal.express import cc_tools

    found = cc_tools._push_one(document or doc_id, {"company": str(ctx.get("company") or "")})
    status = str(found.get("status") or "")
    if status in ("sent", "already_success", "already_pending", "queued", "entered", "waiting_for_cc"):
        return {"doc_id": doc_id, "status": QUEUED}
    return {"doc_id": doc_id, "status": HELD, **({"reason_text": str(found["reason"])} if found.get("reason") else {}),
            **({"reason": str(found["reason_code"])} if found.get("reason_code") else {})}


UNDECIDED_LINES = "undecided_lines"
PAYMENT_UNDECIDED = "payment_undecided"
WAREHOUSE_UNDECIDED = "warehouse_undecided"
UNIT_UNDECIDED = "unit_undecided"


def _choices(row) -> dict:
    return json.loads(row.line_choices or "null") or {}


def _lines_open(row) -> bool:
    return any(line and not line.get("decided") for line in _choices(row).get("lines") or [])


def _not_ready(row) -> str:
    """提交前还差人定的（同代录开录前 `operator._submit_intake` 的两条底线）：有没定的行、付款没定（`operator.settle_payment`：
    卡上点过的，或对这个对方点过一次记住了的才算；只是预选、没点过的这一张留下）。"""
    from pearnly_erp_portal.express import operator

    if _lines_open(row):
        return UNDECIDED_LINES
    if operator._warehouse_missing(row.company, _choices(row)):
        return WAREHOUSE_UNDECIDED  # 多仓、有入库行、没定仓：不交，免得按主仓悄悄写（12-05 真机 HP691205-009）
    if operator.unit_left(row.company, row):
        return UNIT_UNDECIDED  # 单位和那件物料对不上（同一批前一张刚建出来的也是）：结果行标「要选」，卡片转回出题
    return "" if operator.settle_payment(row.company, row.name, row) else PAYMENT_UNDECIDED


def _held_text(row) -> str:
    """没提交的这一张为什么留下（结果行那一句，沿用代录开录同一组词条）。"""
    from pearnly_erp_portal.express import operator

    if _lines_open(row):
        return _(operator.UNDECIDED_LINES_TEXT)
    if operator._warehouse_missing(row.company, _choices(row)):
        return _(operator.NO_WAREHOUSE_TEXT)
    # 记住的付款算已定（同 :func:`_not_ready` 的 `operator.settle_payment`；原来只认这一张点过的，提交被拒回滚后误报「未选付款方式」）
    if _choices(row).get("payment_decided") or operator.remembered_payment(row.company, row):  # loop-query: 留下的那张读一次这个对方记住的付款，最多一张卡（引擎 DOCS_MAX）
        return ""
    return _(operator.NO_PAYMENT_TEXT)


def result(ctx, doc_ids) -> dict:
    """每张一行：已入账（账本单号）/ 在写 / 留下（原因）/ 没成。还有在写的回 ``wait``（页面过一会儿再取）。"""
    from pearnly_erp_portal.express import cc_tools, operator
    from pearnly_erp_portal.integrations import intake as chat_intake

    found = _records(ctx, doc_ids)
    rows, wait, ledgerless = [], False, {}
    for doc_id in _ids(doc_ids):
        prefix, _sep, plain = doc_id.partition(":")
        record = found.get(doc_id)
        if prefix in DOCUMENT_PREFIXES:
            record = frappe._dict(status=chat_intake.CONFIRMED, direction=DOCUMENT_PREFIXES[prefix],
                                  purchase=plain if prefix == "P" else None, sales_document=plain if prefix == "S" else None)
        if record is None:
            rows.append({"doc_id": doc_id, "status": FAILED, "reason": "not_permitted"})
            continue
        document = record.purchase if record.direction == "purchase" else record.sales_document
        if record.status != chat_intake.CONFIRMED or not document:
            text = _held_text(record) if record.status == chat_intake.READY else ""  # loop-query: 留下的那张查一次这家的仓数，最多一张卡（引擎 DOCS_MAX）
            # 还没提交成单据：票面单号从识别结果来（原来只写「单据」，看不出是哪张，D-24）
            number = str((json.loads(record.result or "{}")).get("doc_no") or "") if prefix == INTAKE else ""
            # 只差单位没定的：标「要选」，这张卡转回出题只问它（同写入时停在要人选的，:func:`outcome_row`）
            choose = record.status == chat_intake.READY and not text and operator.unit_left(record.company, record)  # loop-query: 留下的那几张各看一次单位
            rows.append({"doc_id": doc_id, "status": HELD, **({"choose": True} if choose else {}), **({"doc_no": number} if number else {}),
                         **({"reason_text": text} if text else {})})
            continue
        bare = prefix not in DOCUMENT_PREFIXES and _ledgerless(record.company, ledgerless)  # loop-query: 按公司只判一次
        if bare:
            # 这家公司没接任何账本：提交进 ERP 就办完了（同 LINE，主会话 11-24 定），不排写账；原来按写账状态判成「未完成」
            row = frappe.db.get_value(NUMBERED[record.direction][0], document, ["ledger_state", "system_no"],  # loop-query: 逐张读单号，最多一张卡（引擎 DOCS_MAX）
                                      as_dict=True) or {}
            if not row.get("ledger_state"):
                rows.append({"doc_id": doc_id, "status": ENTERED, "document": document, "doctype": NUMBERED[record.direction][0],
                             **({"docnum": row["system_no"]} if row.get("system_no") else {})})
                continue
        row, waits = outcome_row(doc_id, cc_tools.KINDS[record.direction], document)  # loop-query: 逐张判写账状态，最多一张卡（引擎 DOCS_MAX）
        wait = wait or waits
        rows.append({**row, "document": document, "doctype": NUMBERED[record.direction][0]})
    _numbers(rows)
    return {"rows": rows, "wait": wait}


def outcome_row(doc_id, kind, name) -> tuple:
    """一张单的结果行与要不要接着等：写账状态同对话推送结果逐张判（`cc_tools._outcome`）。``kind`` 是 `cc_tools.KINDS` 的一种
    （`guide_posted` 同用）。"""
    from pearnly_erp_portal.express import cc_tools

    outcome = cc_tools._outcome(kind, name)
    status = {"entered": ENTERED, "queued": QUEUED, "unconfirmed": UNCONFIRMED}.get(
        outcome.get("status"), FAILED if outcome.get("status") == "failed" else HELD)
    # 排队中而要人处理才会写（能写的电脑都关着…，`cc_tools._outcome` 的 ``person``）：这一行说原因、不转圈，页面不为它重取
    # （12-04 真机 6，同复核卡等待的「会自己好 / 要人处理」）
    person = status == QUEUED and bool(outcome.get("person"))
    text = outcome.get("reason") or (outcome.get("note") if person else "")
    if outcome.get("status") == cc_tools.WITH_OPERATOR:
        # 代录停下的（还归代录、等人处理或重试）：没写成，说停下的原因；原来写成「单据在代录中 · 已跳过」（12-20 真机）
        from pearnly_core.express_operator import feed as operator_feed

        said = operator_feed.reason_line(frappe.db.get_value(kind.doctype, name, "ledger_reason"), _)
        if said:
            status, text = FAILED, said
    # 写入时（后台准备）停在要人选：结果行标出，引导卡转回出题问这几张（车 2，12-18；原来对话里没有卡、只有网页弹窗事件）
    choose = outcome.get("status") == "needs_choice"
    return {"doc_id": doc_id, "status": status, **({"choose": True} if choose else {}),
            **({"docnum": outcome["docnum"]} if outcome.get("docnum") else {}),
            **({"reason_text": text} if text else {}), **({"wait": False} if person else {})}, status == QUEUED and not person


def _ledgerless(company, seen) -> bool:
    """这家公司没接任何账本（没接 Express、账本也不是 MR.ERP）；``seen`` 是本次结果里按公司记的结论（一次引导一家公司）。"""
    if company not in seen:
        from pearnly_erp_portal.express import push
        from pearnly_erp_portal.mrerp import push as mrerp_push

        seen[company] = not push.enabled(company) and not mrerp_push.handles(company)
    return seen[company]


# 结果行的单号取哪几列：采购有票面号 doc_no（没有用系统号），销售用系统号
NUMBERED = {"purchase": ("Purchase Document", ("doc_no",)), "sales": ("ERP Sales Document", ())}


def _numbers(rows) -> None:
    """结果行写用户认得的单号（票面号，没有用网页上的系统号），按单据类型一次取回；内部编号（I: / P: / S:）不上卡（主会话 11-25）。"""
    by_type: dict = {}
    for row in rows:
        if row.get("document") and row.get("doctype"):
            by_type.setdefault(row["doctype"], []).append(row["document"])
    shown = {}
    for doctype, names in by_type.items():
        fields = ["name", "system_no", *dict(NUMBERED.values())[doctype]]
        for found in frappe.get_all(doctype, filters={"name": ["in", names]}, fields=fields,  # loop-query: 最多两类（采购、销售），每类一次按名单取
                                    limit_page_length=len(names)):
            shown[(doctype, found.name)] = found.get("doc_no") or found.get("system_no") or ""
    for row in rows:
        number = shown.get((row.pop("doctype", ""), row.get("document")))
        if number:
            row["doc_no"] = number


__all__ = ["DOCUMENT_PREFIXES", "direction_of", "COMPUTED", "ENTERED", "FAILED", "HELD", "NOT_AVAILABLE", "PAYMENT_UNDECIDED", "QUEUED", "UNDECIDED_LINES",
           "confirm", "edit", "intake", "outcome_row", "push_document", "result", "review", "uploads"]
