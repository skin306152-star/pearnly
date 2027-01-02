"""Cowork 采购 / 销售的引导式（CC 对话里点「采购」「销售」交票，documents 出题源）：声明 `assistant.guides.GUIDES` 点名的产品函数。

与 ERP（`pearnly_erp_portal.express.guide_documents`）同一组签名、同一条路（`pearnly_core.assistant.guide.documents`）；
每个函数只转调已有的服务函数，不另写规则：

- 交文件 / 识别：代录资料区同一个入口（`operator_source.intake` / `uploads`：存成来源文件、按这家公司现用的连接与账套交识别，
  同录入工作台上传）。方向由识别判（票上卖方是本公司 = 销售），选了采购交了销售票由题卡的「业务对不上」一题问；判不出的按这次选的业务
  写到票上（:func:`_declare_business`）。
- 复核：票面形状与标记照共用契约 `pearnly_core.write_precheck.review`；改一格写回单据主页（`history.storage.update_pages`，带
  版本号、别人刚改过不覆盖），改动记进改动记录（`document_checks.record`，依据 = 复核卡上本人改的），同复核页与 CC 改单据。
- 确定（直写）：CC 推送工具同一个服务函数（`tools.push_documents`：只推写入计划已开始的单、本对话账套）。
- 结果：单据上的推送状态（同推送结果）。

``ctx`` 同引擎：``{session, user, business, company, ledger, period, answers, run, draft}``。
"""
from __future__ import annotations

import contextlib
import json

import frappe
from frappe import _

from pearnly_core.assistant.guide import reasons as guide_reasons
from pearnly_core.express_rules.push import doc_sanity
from pearnly_core.write_precheck import review as card

HISTORY = "Cowork OCR History"
# 票面格 ↔ 单据主页字段（对方按方向取：采购是卖方，销售是买方）
PARTY = {"purchase": ("seller_name", "seller_tax", "seller_branch"), "sales": ("buyer_name", "buyer_tax", "buyer_branch")}
FACE_FIELDS = {"doc_no": "invoice_number", "date": "date", "due_date": "due_date", "subtotal": "subtotal", "vat": "vat", "total": "total_amount"}
LINE_FIELDS = {"description": "name", "qty": "qty", "unit": "unit", "unit_price": "price", "amount": "subtotal"}
BASIS = "CC review card"        # 改动记录的依据（复核卡上本人改的，同 CC 改单据要写依据）
NOT_AVAILABLE = "not_available"
ENTERED, QUEUED, HELD, FAILED = "entered", "queued", "held", "failed"
UNCONFIRMED = "unconfirmed"   # 推送结果不明：账本里可能有、还没核对（页面显示「结果不明」，不算失败也不算跳过）


@contextlib.contextmanager
def _conversation(ctx):
    """调服务时带上这段对话（本对话账套、对话附件、写入计划都按它认），出来还原。"""
    before = getattr(frappe.local, "pearnly_assistant", None)
    frappe.local.pearnly_assistant = {**(before or {}), "session_id": str(ctx.get("session") or "")}
    try:
        yield
    finally:
        frappe.local.pearnly_assistant = before


def _ids(doc_ids) -> list:
    return list(dict.fromkeys(str(doc_id) for doc_id in doc_ids or () if doc_id))


# ── 交文件 / 识别 ────────────────────────────────────────────────────────────


def intake(ctx, file_ids) -> dict:
    """卡上交的文件交识别（代录资料区同一个入口）：回识别批次。请求键 = 对话文件编号（同一份再交回原来那件，不重复收费）。"""
    from pearnly_core.assistant import files
    from pearnly_cowork.assistant import operator_source

    batches, refused = [], {}
    task = _operator_task(ctx)
    with _conversation(ctx):
        for file_id in list(dict.fromkeys(str(item) for item in file_ids or () if item)):
            filename, content = files.attachment(file_id)  # loop-query: 卡上一次交的文件，逐份交
            try:
                # 每份存成来源文件交识别（同代录资料区）
                found = operator_source.intake(str(ctx.get("company") or ""), filename, content, file_id)  # loop-query: 逐份交
            except (frappe.ValidationError, frappe.PermissionError) as error:
                frappe.clear_messages()
                refused[file_id] = guide_reasons.said(error)
                continue
            batch = str(found.get("name") or found.get("batch") or "")
            if found.get("accepted") and batch:
                batches.append(batch)
                if task:
                    # 代录对话里交的：同资料区上传一样记进这次代录任务（`express_operator.api.intake`），别月的票才算本人放进任务的、
                    # 代录开始时交得进去（P4 11-24：原来不记，别月票确定时整批「请求无效」）
                    from pearnly_core.express_operator import uploads as operator_uploads

                    try:
                        operator_uploads.record(task, file_id, filename, len(content), found)  # loop-query: 逐份交
                    except (frappe.ValidationError, frappe.PermissionError):
                        # 识别已交（已扣费）：记不进任务（任务被删等）不让这份交文件失败，只记日志；这张确定时照旧按清单判
                        frappe.clear_messages()
                        frappe.log_error(title="Guide upload not recorded on the operator task")
            else:
                refused[file_id] = str(found.get("reason") or "not_accepted")
    return {"batches": batches, "refused": refused}


def _operator_task(ctx) -> str:
    """这段对话挂着的代录任务号（代录对话），直写对话回空。"""
    from pearnly_core.assistant import sessions

    session = str(ctx.get("session") or "")
    return str((sessions.owned(session) or {}).get("operator_task") or "") if session else ""


def uploads(ctx, batches) -> dict:
    """这几份识别到哪了（同代录资料区）；识别完带出识别出的单（判不出方向的按这次的业务写上，:func:`_declare_business`），还有在读的回 ``wait``。"""
    from pearnly_cowork.assistant import operator_source

    names = [str(batch) for batch in batches or () if batch]
    found = operator_source.uploads(str(ctx.get("company") or ""), "", names) if names else {}
    files, doc_ids, unknown, wait = [], [], [], False
    for batch in names:
        state = found.get(batch)
        if state is None:
            files.append({"batch": batch, "state": FAILED, "reason": NOT_AVAILABLE})
            continue
        said = failure_text(state.get("code")) if state["state"] == FAILED else ""
        files.append({"batch": batch, "state": state["state"], **({"reason": state["code"]} if state.get("code") else {}),
                      **({"reason_text": said} if said else {}), **progress(state)})
        wait = wait or state["state"] in ("queued", "reading")
        doc_ids.extend(document["doc_id"] for document in state.get("documents") or ())
        unknown.extend(document["doc_id"] for document in state.get("documents") or () if document.get("undirected"))
    _declare_business(ctx, list(dict.fromkeys(unknown)))
    return {"files": files, "doc_ids": list(dict.fromkeys(doc_ids)), "wait": wait}


def _declare_business(ctx, unknown) -> None:
    """识别出的票按税号判不出进 / 销项的（买卖双方都不是本公司、本公司没填税号或填错）：这次引导选的业务（采购 / 销售）写到票上当声明
    的方向（`storage.declare_direction`：只写还没方向的草稿票）。判得出的不写：方向照票面，选错业务的由题卡「业务对不上」一题问。
    原来只有复核卡按业务显示，写账判定与推送都不知道（12-25 D-113：推 MR.ERP 的票抵不抵、付款一题不出，写入停在「请选择进项或销项」）。
    ``unknown``：`operator_source.uploads` 一次查出的判不出方向的那几张——识别进度每几秒取一次、每次作答也取，一次交几百份时不能逐张再读一遍。
    当场提交（同 `operator_source._settle`：接着判卡片的预检「只是看」要回滚）；卡片「只看」那一次不写。"""
    from pearnly_core.write_precheck import peek

    business = str(ctx.get("business") or "")
    if business not in PARTY or not unknown or peek.active():
        return
    from pearnly_cowork.history import storage

    try:
        if storage.declare_direction(unknown, business):
            frappe.db.commit()
    except (frappe.ValidationError, frappe.PermissionError):
        frappe.db.rollback()  # 写不上（票正被人改着等）：卡片照旧按业务显示，推送时停在要选方向
        frappe.clear_messages()


def failure_text(code) -> str:
    """没识别成的那份：录入工作台同一句（`intake-upload.js` 的 ``code_text``：``intake.error.<码>``，再按码本身的词条，例如
    ``ocr.invalid_pdf``「无法读取该 PDF 文件」）；没有词条的说「识别失败，请重试。」（共用 `execution.reasons`，不把码给人看）。引导卡原来只写「失败」（12-14 补验）。"""
    from pearnly_core.execution import reasons

    return reasons.text(code)


def progress(state) -> dict:
    """引导卡识别那一行的真数（同代录上传卡片、录入工作台等候页的页数）：读到第几页 / 共几页（多页文件才有），识别出几张票。"""
    from pearnly_core.express_operator import shapes

    return shapes.guide_progress(state)


def direction_of(doc_id) -> str | None:
    """这张单是采购还是销售（别的引导交单给 documents 源时定业务用，公开）：按单据主页的方向；读不到回 None。"""
    doc = _read(str(doc_id or ""))
    if not doc or not doc.get("pages"):
        return None
    index, pages = _primary(doc)
    return _direction(doc, pages[index].get("fields") or {})


# ── 复核 ─────────────────────────────────────────────────────────────────────


def _read(name):
    from pearnly_cowork.history import storage

    try:
        return storage.project(storage.read(name))
    except (frappe.DoesNotExistError, frappe.PermissionError):
        frappe.clear_messages()
        return None


def _primary(doc):
    from pearnly_cowork.assistant import tools

    pages = doc.get("pages") or []
    return (tools._primary(pages), pages) if pages else (None, pages)


def _direction(doc, fields, business: str = "", anchors=None) -> str:
    """这张票是采购还是销售：同列表、资料区、写账判定一个判据（`tools.judged_direction`：票上声明的优先，再按本公司税号 / 账套税号
    比买卖双方）；判不出按这次引导的业务，再不出当采购。12-03 测试机 C2：交识别时 ``direction`` 空，销售票一律当采购，
    复核卡「对方」显示成本公司（卖方）。"""
    from pearnly_cowork.assistant import tools

    found = tools.judged_direction(fields, doc.get("workspace"), doc.get("push_connection"), doc.get("push_account_set"),
                                   anchors or tools.direction_anchors())
    if found in PARTY:
        return found
    return "sales" if business == "sales" else "purchase"


def _face(fields, direction: str) -> dict:
    party = PARTY[direction]
    out = {face: fields.get(key) for face, key in FACE_FIELDS.items()}
    out.update(party_name=fields.get(party[0]), party_tax=fields.get(party[1]), party_branch=fields.get(party[2]))
    if not out["date"]:
        out["date"] = fields.get("date_raw")
    out["lines"] = [{face: row.get(key) if key != "subtotal" else row.get("subtotal", row.get("amount"))
                     for face, key in LINE_FIELDS.items()} for row in fields.get("items") or () if isinstance(row, dict)]
    return out


def _row(doc_id, doc, business: str = "", anchors=None, expensed=None) -> dict:
    index, pages = _primary(doc)
    fields = (pages[index].get("fields") or {}) if index is not None else {}
    direction = _direction(doc, fields, business, anchors)
    face = card.face(_face(fields, direction))
    marks = card.check(face, card.unsettled_face(fields.get("unsettled"), PARTY[direction][1].split("_")[0], fields))
    # 推送一定停在缺对方上的（`service.face_stop`，与推送、LINE 出卡同一判据）：这一格标着、这一张先不写，补上才放行（12-28 A10，同 ERP；
    # 单号、日期 `card.check` 已标）。原来没标，点了写入才失败
    from pearnly_cowork.history import storage
    from pearnly_cowork.push.application import service

    # 判据要整张单据（去向连接、推送状态按属性取），``doc`` 是投影出来的
    if "party_name" in card.lacking_cells(service.face_stop(storage.read(doc_id))):
        marks["blocking"].append("party_name")
    editable = [*card.EDITABLE, *(f"lines.{index}.{column}" for index in range(len(face["lines"])) for column in card.LINE_FIELDS),
                card.ADD_LINE, *(f"lines.{index}.{card.REMOVE}" for index in range(len(face["lines"])))]
    if (expensed or _expensed())(doc, fields, direction):
        # 税额并进成本的（选了记费用、小票不抵……）：卡上显示要写的数，同 ERP（12-23：卡上 7.00、写进去 0）；标记照票面算
        face = {**face, "subtotal": face["total"], "vat": "0.00"}
        editable = [field for field in editable if field not in ("subtotal", "vat")]
    row = {"doc_id": doc_id, "direction": direction, "version": str(doc.get("record_version") or ""), "face": face,
           "marks": marks["marks"], "cells": marks["cells"], "blocking": marks["blocking"], "editable": sorted(editable)}
    return card.with_type(row, doc_sanity.shown_type(fields), doc_sanity.note_kind(fields), _,
                          chosen=bool(fields.get(doc_sanity.TYPE_MANUAL)))


def _expensed():
    from pearnly_cowork.push.application import service

    return service.expensed_vat_reader()


def review(ctx, doc_ids) -> dict:
    """复核卡：每张一行票面与标记（标记不拦；``blocking`` 那几格写不进账本、这一张这次不写）。读不到的不列。"""
    from pearnly_cowork.assistant import tools

    expensed = _expensed()  # 一批内同一份账套只取一次
    rows, anchors = [], tools.direction_anchors()   # 判方向的本方税号一批内按工作空间 / 账套缓存
    for doc_id in _ids(doc_ids):
        doc = _read(doc_id)  # loop-query: 单据带各页字段，按存储同一个读法逐张读（同复核页），一次引导最多一张卡（引擎 DOCS_MAX）
        if doc and doc.get("pages"):
            rows.append(_row(doc_id, doc, str(ctx.get("business") or ""), anchors, expensed))  # loop-query: 最多一张卡（引擎 DOCS_MAX），税号一批内缓存
    return {"rows": rows}


def edit(ctx, doc_id, field, value) -> dict:
    """就地改一格（含明细加一行 / 删一行），写回单据主页（版本号对上才存，别人刚改过不覆盖），记一条改动。回改后的这一行。"""
    from pearnly_cowork.assistant import document_checks
    from pearnly_cowork.history import storage

    doc = _read(str(doc_id))
    if not doc:
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    index, pages = _primary(doc)
    if index is None:
        return {"refused": NOT_AVAILABLE}
    before = dict(pages[index].get("fields") or {})
    field = str(field or "")
    direction = _direction(doc, before, str(ctx.get("business") or ""))
    fields = dict(before)
    if field == card.DOC_TYPE:
        # 人定的单据类型（同编辑页，`doc_sanity.note_kind`）：判成借项 / 贷项的改掉就接着判、该问的题照出
        picked = card.picked_type(value)
        fields.update({"document_type": picked, doc_sanity.TYPE_MANUAL: picked})
        face = {}
    else:
        face, _marks = card.edit(card.face(_face(before, direction)), field, value)   # 改不了的格这里就拒（契约）
    party = PARTY[direction]
    keys = []
    if field in ("party_name", "party_tax", "party_branch"):
        target = party[("party_name", "party_tax", "party_branch").index(field)]
        fields[target] = face[field]
        keys.append(target)
    elif field in FACE_FIELDS:
        target = FACE_FIELDS[field]
        fields[target] = face[field]
        keys.append(target)
    elif field == card.DOC_TYPE:
        keys.append("document_type")
    items_changed = False
    op, at = card.line_op(field)
    if op:
        # 加一行（空行）/ 删一行：明细跟着改，记进改动记录（同改明细的格）
        items = [dict(row) for row in before.get("items") or ()]
        if op == "add":
            items.append({key: "" for key in LINE_FIELDS.values() if key != "unit"})
        else:
            del items[at]
        fields["items"] = items
        items_changed = True
    elif field.startswith("lines."):
        _head, index_text, column = field.split(".")
        items = [dict(row) for row in before.get("items") or ()]
        item, text = items[int(index_text)], face["lines"][int(index_text)][column]
        item[LINE_FIELDS[column]] = text
        if column == "unit" and not text:
            item.pop("unit")   # 清空 = 票面没写单位，记录里不留这一键（同复核页）
        fields["items"] = items
        items_changed = True
    pages[index] = {**pages[index], "fields": fields}
    try:
        saved = storage.update_pages(str(doc_id), pages, str(doc.get("record_version") or ""))
        seen = [{**side, "document_type": doc_sanity.shown_type(side) or None} for side in (before, fields)]  # 记人看到的那个类型
        document_checks.record(str(doc_id), *seen, keys, items_changed=items_changed, basis=BASIS)
        frappe.db.commit()
    except (frappe.ValidationError, frappe.PermissionError):
        frappe.db.rollback()
        frappe.clear_messages()
        return {"refused": "changed"}
    return _row(str(doc_id), storage.project(saved) if not isinstance(saved, dict) else saved, str(ctx.get("business") or ""))


# ── 确定（直写）与结果 ────────────────────────────────────────────────────────


# ── 拒绝与撤回 ──────────────────────────────────────────────────────────────


def _mark(doc_ids, rejected: bool) -> dict:
    """单据上的「已拒绝」标记（`history.rejection`，单据页撤回同一个函数）：回真的改了的。"""
    from pearnly_cowork.history import rejection

    return {"doc_ids": rejection.mark(_ids(doc_ids), rejected)}


def reject(ctx, doc_ids) -> dict:
    """卡上点「拒绝」：这几张这次不入账（等着录入、待处理、自动推都不再捞），单据页照样看得到。"""
    return _mark(doc_ids, True)


def restore(ctx, doc_ids) -> dict:
    """撤回拒绝：清掉标记，回到原来的组，不重识别、不扣费。"""
    return _mark(doc_ids, False)


def confirm(ctx, doc_ids, consent) -> dict:
    """直写：CC 推送工具同一个服务函数（只推写入计划已开始的单）。``consent`` 由引擎存档（计划上也记了）。
    推送工具一次只推 ``PUSH_MAX`` 张，这里按它分批推完同意写的全部（12-14：一次确定 25 张只推了前 20 张，后 5 张悄悄留下）。"""
    from pearnly_core.assistant import direct_push
    from pearnly_cowork.assistant import tools

    results = []
    with _conversation(ctx):
        for batch in direct_push.batches(_ids(doc_ids)):
            results += json.loads(tools.push_documents({"documents": batch})).get("results") or []  # loop-query: 按批推，一次引导最多一张卡（引擎 DOCS_MAX）
    docs = [{"doc_id": str(item.get("document") or ""), "status": QUEUED if item.get("status") in ("queued", "success", "entered")
             else HELD, **({"reason_text": str(item["reason"])} if item.get("reason") else {})}
            for item in results if item.get("document")]
    return {"status": "done", "docs": docs}


def _needs_choice(reason) -> bool:
    """没写成的原因是不是要人选一次：Express 的 ``choice_needed:…``、电脑停在单位要选，或 MR.ERP 推送时才读到的导入菜单 / 默认值
    （12-24 D-70：后两种原来不认，卡上只剩失败，要去别处选）。"""
    from pearnly_core.cc_desktop.wire import ack_rules
    from pearnly_core.mrerp.push import known_parties
    from pearnly_cowork.assistant import tools

    reason = str(reason or "")
    if known_parties.is_stop(reason):
        return True  # 推 MR.ERP 停在「对方是哪个档」（D-104）
    return reason.startswith(tools.CHOICE_PREFIX) or ack_rules.error_code(reason) == ack_rules.UNIT_CHOICE \
        or any(code in reason for code in tools.MRERP_SETUP_CODES)


def result(ctx, doc_ids) -> dict:
    """每张一行：已入账（账本单号）/ 在写 / 留下（原因）/ 没成；还有在写的回 ``wait``。推送状态与单号各一次取回。"""
    from pearnly_cowork.assistant import tools

    names = _ids(doc_ids)
    found = {row.name: row for row in frappe.get_all(
        HISTORY, filters={"name": ["in", names or [""]]},
        fields=["name", "invoice_no", "last_push_status", "last_push_reason", "last_push_record"],
        limit_page_length=len(names) or 1)}
    pushed = [row.last_push_record for row in found.values() if row.last_push_status == "success" and row.last_push_record]
    numbers = {row.name: row.external_docnum for row in frappe.get_all(
        "Cowork Push Record", filters={"name": ["in", pushed]}, fields=["name", "external_docnum"],
        limit_page_length=len(pushed))} if pushed else {}
    rows, wait = [], False
    for doc_id in names:
        row = found.get(doc_id)
        if not row:
            rows.append({"doc_id": doc_id, "status": FAILED, "reason": NOT_AVAILABLE})
            continue
        status = {"success": ENTERED, "pending": QUEUED}.get(str(row.last_push_status or ""),
                                                              FAILED if row.last_push_status == "failed" else HELD)
        from pearnly_cowork.push import lifecycle

        if lifecycle.result_unknown(row.last_push_status, row.last_push_reason):
            status = UNCONFIRMED
        out = {"doc_id": doc_id, "status": status, **({"doc_no": str(row.invoice_no)} if row.get("invoice_no") else {})}
        stopped = ""
        if row.last_push_status == "manual" and str(row.last_push_reason or "").startswith("[OPERATOR_"):
            from pearnly_core.express_operator import feed as operator_feed

            stopped = operator_feed.reason_line(row.last_push_reason, _)
        if stopped and status == HELD:
            out["status"] = status = FAILED  # 代录停下的：没写成，不是「已跳过」（同 ERP，12-22）
        if status == ENTERED and numbers.get(row.last_push_record):
            out["docnum"] = str(numbers[row.last_push_record])
        reason = stopped or (tools._reason(row.last_push_reason) if row.last_push_reason and status != ENTERED else "")
        if status == QUEUED and not reason:
            from pearnly_cowork.push.application import card_save

            # 在等电脑写、能写的电脑都关着：说「电脑离线」、这一行不转圈、页面不为它重取（12-04 真机 6，同 LINE 保存）
            reason = card_save._idle_reason(doc_id)  # loop-query: 只看在写的几张，一次引导最多一张卡（引擎 DOCS_MAX）
            if reason:
                out["wait"] = False
        wait = wait or (status == QUEUED and out.get("wait") is not False)
        if reason:
            out["reason_text"] = str(reason)
        if status in (HELD, FAILED) and _needs_choice(row.last_push_reason):
            # 推送时停在要人选（`tools._push_one` 的 needs_choice）：结果行标出，引导卡转回出题问这几张（车 2，12-18；原来只记「留下」）
            out["choose"] = True
        rows.append(out)
    return {"rows": rows, "wait": wait}


__all__ = ["direction_of", "ENTERED", "FAILED", "HELD", "QUEUED", "confirm", "edit", "intake", "result", "review", "uploads"]
