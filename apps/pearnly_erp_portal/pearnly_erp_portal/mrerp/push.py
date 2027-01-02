"""ERP 采购 / 销售单导入直写进 MR.ERP（评估 §13 第 6 步）：公司账本是 MR.ERP 的，提交时排上（:func:`queue`），提交后在后台
准备规范载荷、经共用层导入 5 步 + 列表回读（`pearnly_core.mrerp.push.execute`，与 Cowork 同一份），结论记回单据上的通用账本栏
（``ledger_state`` / ``ledger_docnum`` / ``ledger_reason`` / ``ledger_needed``，``ledger_target = mrerp``）。

- 只在 :data:`pearnly_erp_portal.mrerp.MRERP_LEDGER_ENABLED` 开着时生效（:func:`handles` 关着时直接回假，不查库）；Express 那条
  （`express.push`）在入口处先问 :func:`handles`，关着时一字不变。
- 哪些单：采购单（真进货 / 费用）与销售单（同 Express 的种类），已提交、在公司选 MR.ERP 当账本之后开始的。已付的采购按现购写
  （共用层第 9 列现金供应商、第 10 列真实卖家，同 Cowork）。出入库、收银日汇总、盘点 MR.ERP 没有对应的导入，不排。
- 写进哪本：一家公司可挂多本年度账套，按单据日期选（`mrerp.catalog.pick`，与 Express `target.pick` 同一条规则、同一个「同期两本选
  一次」记忆）；选中的那本记在单据上（``ledger_book``），导入、选项、写后核对都用它。没有覆盖单据日期的停下（``NO_BOOK``），同期两本
  没选过停下让人选一次（``choice_needed:mrerp`` + 账套那一项）。
- 要人选的导入菜单 / 主档默认值：读到过、此刻要人选的，导入前就停在单据上（``choice_needed:mrerp`` + ``ledger_needed``）；没读到过的
  照导，MR.ERP 那边按读到的核对，要选就停下（读到的选项存回连接）。选一次（:func:`answer`）记在公司上后再排。
- 同账号互斥（ADR-026 第 8 条）：导入拿共用层的账号短锁（`session_lock.account_lock`，导入 5 步里拿）；被 CC 桌面版代录占着
  （`operator_holds`）时不导、照旧排队（``mrerp.account_busy``），每分钟（:func:`poll`）再看，不算失败。
- 没发出去的自动再试（12-26，两产品同一条规则 `pearnly_core.mrerp.push.again`）：连不上的共试 3 次、隔 1 分钟与 5 分钟，同账号的锁
  等不到的照旧排着、不计次数；都仍是「排队中」（``mrerp.retry:…``），到点由 :func:`poll` 再排，次数用完才失败。发出过的不在内。
- 幂等：只从「排队中」领（行锁里改成「正在导入」并提交）；导入发出之后出错、受理了却查不到 = 结果不明（停下、不自动重推）；
  进程死掉的「正在导入」超过 15 分钟转结果不明。同一张单的 MR.ERP 单号固定（`contracts.history_id`），重推遇「单号已存在」回读认领。
- 推送不查重、不拦（用户 10-08）。
"""
import json
from datetime import timedelta

import frappe
from frappe.utils import now_datetime

from pearnly_core import site_time
from pearnly_core.desk import text_search
from pearnly_core.express_rules.push import question_context
from pearnly_core.express_rules.push.choices import UNIT
from pearnly_core.mrerp import item_units, new_units
from pearnly_core.mrerp.push import again
from pearnly_core.transaction import conflicts

from pearnly_erp_portal import mrerp
from pearnly_erp_portal.express import contracts as express_contracts, pending, printed, stock_keep
from pearnly_erp_portal.mrerp import choices, connection as connections, contracts

SALES = "ERP Sales Document"
PURCHASE = "Purchase Document"
STOCK = "ERP Stock Entry"  # 库存单（出库 / 入库 / 调拨 / 调整，`mrerp.stock`，11-19）
INVOICES = {SALES: "sales", PURCHASE: "purchase"}  # 发票类（CC 预选卡、对话直写按发票的判法）
DIRECTIONS = {**INVOICES, STOCK: "stock"}
KINDS = {SALES: express_contracts.SALES_KINDS, PURCHASE: express_contracts.PURCHASE_KINDS}
JOB_TIMEOUT_SECONDS = 600


def handles(company) -> bool:
    """这家公司的账本是 MR.ERP（功能开着、公司选了 MR.ERP 账套）。关着时不查库。"""
    if not mrerp.enabled() or not company:
        return False
    row = frappe.db.get_value("ERP Company", company, ["mrerp_enabled", "express_enabled"], as_dict=True)
    return bool(row and row.mrerp_enabled and not row.express_enabled)


def _row(doctype, name, fields, for_update=False):
    """读单据的几栏；库存单没有 ``company`` / ``doc_date`` 两栏，按单头仓库的公司与过账日期补上（`mrerp.stock`）。"""
    own = list(dict.fromkeys(["name", *(field for field in fields
                                         if not (doctype == STOCK and field in ("company", "doc_date")))]))
    row = frappe.db.get_value(doctype, name, own, as_dict=True, for_update=for_update) if name else None
    if row and doctype == STOCK:
        from pearnly_erp_portal.mrerp import stock  # 库存那一侧在用到时导入（它经 `express.stock_entry` 用到 express 一侧）

        if "company" in fields:
            row["company"] = stock.company_of(name)
        if "doc_date" in fields:
            row["doc_date"] = stock.date_of(name)
    return row


def _eligible(doctype, doc) -> bool:
    if doctype == STOCK:
        from pearnly_erp_portal.mrerp import stock  # 同 :func:`_row`

        return stock.eligible(doc)
    if doctype not in DIRECTIONS or doc.get("status") != "submitted" or (doc.get("doc_kind") or "") not in KINDS[doctype]:
        return False
    since = frappe.db.get_value("ERP Company", doc.company, "mrerp_linked_at")
    created = frappe.db.get_value(doctype, doc.name, "creation")
    return bool(since and created and frappe.utils.get_datetime(created) >= frappe.utils.get_datetime(since))


def queue(doctype, doc):
    """（`express.push.queue` 交过来：提交事务里）该导入就标「排队中」、记账本 MR.ERP，排提交后的导入；不该什么都不做。"""
    if doc.ledger_state or not handles(doc.company) or not _eligible(doctype, doc):
        return
    values = {"ledger_state": express_contracts.QUEUED, "ledger_reason": "", "ledger_target": contracts.LEDGER_MRERP}
    with stock_keep.booked(doctype, doc.name, values, new=True):   # 日期在别的年度账套里的，不算进现用这本的结存（D-277）
        _set(doctype, doc.name, values)
    dispatch(doctype, doc.name)


def dispatch(doctype, name):
    # 任务入口在 `express.push.mrerp_run`：它把建单据的函数（`express.push.document`）交给 :func:`run`，本域不反向导入 express.push
    frappe.enqueue("pearnly_erp_portal.express.push.mrerp_run", queue="short", job_id=f"erp-mrerp-push::{doctype}::{name}",
                   deduplicate=True, enqueue_after_commit=True, timeout=JOB_TIMEOUT_SECONDS, doctype=doctype, name=name)


def _set(doctype, name, values):
    """写单据上的通用账本栏（不改修改时间）；改到状态或原因时单据进出「待处理」就推一次，LINE 上有人在等结果就叫醒（同
    `express.push._set`）。"""
    before = pending.ledger_of(doctype, name) if {"ledger_state", "ledger_reason"} & set(values) else None
    frappe.db.set_value(doctype, name, values, update_modified=False)
    if before is not None:
        pending.notify(doctype, name, before)
    pending.line_changed(doctype, name, values)


def _wanted(row):
    """交给 `catalog.pick` 的 ``wanted``（None 照单据日期选；账套键）。MR.ERP 的年度账套还没列进 CC 对话账套（公司接入第 3 批），
    MR.ERP 公司在对话里会回空串（「对话账套 0 本」= 未定）——列进去之前按 None：照单据日期选，不卡在「对话账套未定」。"""
    from pearnly_erp_portal.express import conversation  # 同 :func:`prepare`

    return conversation.wanted(row) or None


def prepare(doctype, name, document) -> dict:
    """准备一张：``{"payload", "company", "direction"}``，或 ``{"hold": 原因, "needed": [...]}`` / ``{"failed": 原因}``。不写单据。
    ``document``：建单据的函数（`express.push.document`，同 Express 交给写账规则的那个形状）。"""
    company = (_row(doctype, name, ["company"]) or {}).get("company")
    row = choices.company_row(company)
    if not row or not row.mrerp_enabled:
        return {"failed": contracts.NOT_CONFIGURED}
    if doctype == STOCK:
        from pearnly_erp_portal.mrerp import stock  # 同 :func:`_row`
    held = printed.hold(doctype, name) if doctype != STOCK else None  # 识别来的单票面合计没有 / 对不上：同 Express 直写停下
    if held:
        return {"hold": held}
    body = for_mrerp(document(doctype, name))
    # 选账套与「同期两本选一次」的记忆在 express / 公司接入一侧（它们经 `express.push` 反向用到本模块）：用到时再导入
    from pearnly_erp_portal.express import choices as express_choices
    from pearnly_erp_portal.mrerp import catalog

    picked = catalog.pick(row.name, body["date"], _wanted(row))
    if picked["reason"] == express_contracts.SEVERAL_BOOKS:
        return {"hold": contracts.CHOICE, "needed": [{
            "kind": express_choices.ACCOUNT_SET, "subject": picked["subject"], "label": row.company_name or row.name,
            "options": picked["options"], "current": ""}], "awaits_set": picked.get("asks") == express_contracts.BOOK_GONE}
    if picked["reason"]:
        return {"hold": picked["reason"]}
    book = picked["book"]
    if doctype == STOCK:
        return stock.prepare(name, body, row, book)
    menu_view, master_view = choices.views(row, book)
    party_field = "supplier" if body["direction"] == "purchase" else "customer"
    found = frappe.db.get_value(doctype, name, ["doc_kind", "payment_method", party_field, "ocr_review"], as_dict=True) or {}
    body, unsure = items_of(row, book, body, found.get("doc_kind"))
    settled, party = units_of(row, book, body, found.get("doc_kind"), unsure), party_of(row, body, book)
    needed = [*contracts.needed(menu_view, master_view, body["direction"]), *party["needed"], *unsure, *settled["needed"]]  # 一次问齐
    if needed:
        return {"hold": contracts.CHOICE, "needed": needed, "book": book}
    flat = contracts.history(body, company_name=row.company_name, doc_kind=found.get("doc_kind") or "",
                             payment_method=found.get("payment_method") or "", party_id=found.get(party_field) or "",
                             read=contracts.read_party(found.get("ocr_review")))
    menus, defaults = choices.chosen(row, book)
    return {"payload": contracts.payload(flat, own_tax_id=body["company"]["tax_id"], menus=menus,
                                         defaults=choices.with_department(defaults, body),
                                         products=contracts.products(body, _ledger_codes(row.name, body)),
                                         units=settled["units"], answers=settled["answers"], party=party["frozen"]),
            "company": row, "direction": body["direction"], "book": book, "body": body, "doc_kind": found.get("doc_kind")}


VAT_LINE_LANGUAGES = ("th", "zh", "en", "ja")


def for_mrerp(body) -> dict:
    """写账单据（`express.push.document` / `form_document`）→ 写 MR.ERP 用的样子：采购单上「不可抵扣的增值税」那一行标成记在通用费用物料
    上（`contracts.mark_expensed_vat`：不当新物料问单位、建档；12-25 D-114）。准备导入与卡上问单位（:func:`units_of`）都先过这里，
    问的和写的是同一份明细。标过的再过一次不变。"""
    if not body or body.get("direction") != "purchase" or not any(not item.get("stock") and not item.get("code") for item in body.get("items") or ()):
        return body  # 没有「非库存、没挂物料」的行：不会有这一行，不必取用词
    # 这一行的品名同识别补行时的站点用词（`purchasing.recognition._vat_line_name`）：四种语言都认，站点语言改过的旧单照认
    return contracts.mark_expensed_vat(body, {frappe._("Non-claimable VAT", lang=language) for language in VAT_LINE_LANGUAGES})


PARTY_CODE_KEYS = ("party_code", "party_code_tax", "party_picked")  # 单上挂的档那几栏（`express.contracts.pages`）


def party_of(row, body, book=None) -> dict:
    """这张单的对方在 MR.ERP 里是哪个档（D-104，判法与题同 Express、与 Cowork 同一份 `known_parties`）→ ``{"frozen": 冻结进载荷的, "needed": 要人选的}``。
    按这家公司从 MR.ERP 同步来的主档判；没同步过、散客与没有对方身份的不判（导入那一步现读，定不了就停下、回来再问）。"""
    from pearnly_core.express_rules.push import choices as rules
    from pearnly_core.mrerp.push import known_parties
    from pearnly_erp_portal.express import choices as express_choices  # 同 :func:`prepare`

    direction, party = body["direction"], body.get("party") or {}
    if party.get("walk_in") or not (party.get("tax_id") or str(party.get("name") or "").strip(" -")):
        return {"frozen": {}, "needed": []}
    fields, rows = express_contracts.pages(body)[0]["fields"], _synced_parties(row.name, direction)
    if fields.get("party_code") and not any(entry["code"] == fields["party_code"] for entry in rows):
        # 单上挂的档不是从 MR.ERP 同步来的（公司原来接 Express）：那是别的账本的编码，MR.ERP 里同码的可能是另一家，不交（同物料 `_ledger_codes`）
        fields = {key: value for key, value in fields.items() if key not in PARTY_CODE_KEYS}
    own = rules.party_document_subject(fields, direction)
    side = "buyer" if direction == "sales" else "seller"
    family = rules.party_subject(direction, fields.get(f"{side}_tax"), fields.get(f"{side}_branch"), fields.get(f"{side}_name"))
    remembered = {subject: value for subject, value in express_choices.chosen_many(row.name, "party", [own, family], choices.place(row, book)[1]).items() if value}
    question = known_parties.question(fields, direction, rows, remembered)
    code = rules.party_in_book(fields, direction, rows, remembered)[0] if rows and not question else ""
    # 这张票自己答过（同税号几个档）：同步来的主档可能还没跟上那几个档，不按它推的码直接挂，交导入那一步照现读的与这个答案再判
    entry = next((entry for entry in rows if entry["code"] == code), None) if code != rules.NEW and not remembered.get(own) else None
    return {"frozen": known_parties.frozen(fields, direction, remembered, entry["code"] if entry else "", entry["tax_id"] if entry else ""),
            "needed": question_context.with_context([question], fields, direction) if question else []}


def _synced_parties(company, direction) -> list:
    """这家公司从 MR.ERP 同步来的客户 / 供应商 ``[{code, name, tax_id, branch}]``（名称去掉称谓，同 MR.ERP 列表里的写法）。"""
    from pearnly_core.express_rules.push.choices import _strip_prename
    from pearnly_erp_portal.masters import access  # 主档归属口径唯一的家

    master, name = ("ERP Customer", "customer_name") if direction == "sales" else ("ERP Supplier", "supplier_name")
    return [{"code": r.express_code, "name": _strip_prename(r.name_text), "tax_id": r.tax_id or "", "branch": r.branch_no or ""}
            for r in frappe.get_all(master, filters={**access.ledger_filters(company), "ledger": contracts.LEDGER_MRERP, "is_active": 1},  # bounded: 一家公司的对方主档
                                    fields=["express_code", f"{name} as name_text", "tax_id", "branch_no"], limit_page_length=0)]


def items_of(row, book, body, doc_kind) -> tuple:
    """没认出的行是 MR.ERP 里的哪一件（`mrerp.items.settle`）→ ``(单据, 要问的题)``。费用采购不逐件对物料。"""
    from pearnly_erp_portal.mrerp import items

    body = for_mrerp(body)
    if body["direction"] == "purchase" and doc_kind in contracts.EXPENSE_KINDS:
        return body, []
    return items.settle(row.name, choices.place(row, book)[1], body, choices.observed(row, book))


def units_of(row, book, body, doc_kind, unsure=()) -> dict:
    """这张单各行在 MR.ERP 的单位：随单新建的用哪个（``units``），已有物料换不过去时人答过的（``answers``），要人选的（``needed``）。
    ``unsure``：还在问是哪一件的（:func:`items_of`），它们的单位等答了再问。"""
    body = for_mrerp(body)
    if body["direction"] == "purchase" and doc_kind in contracts.EXPENSE_KINDS:
        return {"units": {}, "answers": {}, "needed": []}
    units, asked = new_units_of(row, book, body)
    answers, more = _line_units_of(row, book, body, units)
    waiting = {str(question["label"]) for question in unsure}
    return {"units": units, "answers": answers, "needed": [question for question in (*asked, *more) if str(question.get("label") or "")[:50] not in waiting]}


def _line_units_of(row, book, body, units=None) -> tuple:
    """已有物料、票面单位与它在 MR.ERP 的单位换不过去的 → (答过的, 要人选的)（`pearnly_core.mrerp.item_units`，D-80，与 Cowork 同一份）。
    单位取这本账套推送时读过的，没读过的按同步来的物料；都没有的不在这里问，导入那一步现读，定不了就停下、记下，回来再问。"""
    from pearnly_core.mrerp.push.xlsx.lookups import _build_product_lookup, _resolve_product_code
    from pearnly_erp_portal.express import choices as express_choices  # 同 :func:`prepare`

    direction, observed = body["direction"], choices.observed(row, book) or {}
    lookup = _build_product_lookup({"products": contracts.products(body, _ledger_codes(row.name, body))})
    stored = {**_synced_units(row.name, body, observed.get("unit") or ()), **(observed.get(item_units.ITEM_UNITS) or {})}
    items = contracts.history(body, company_name="")["fields"]["items"]
    rows = item_units.rows_of(items, lambda name: _resolve_product_code(name, lookup), stored)
    rows += new_units.rows_of(items, units or {}, observed.get("unit") or ())   # 随单新建的：同名几行写着别的单位、或票面单位 MR.ERP 没有的，问换算
    subjects = [item_units.subject(code, item_units.printed(item)[0], units) for item, code, _label, units in rows]
    remembered = express_choices.chosen_many(row.name, UNIT, subjects, choices.place(row, book)[1]) if subjects else {}
    answers, needed = item_units.judge(rows, direction, remembered)
    return answers, question_context.with_context(needed, express_contracts.pages(body)[0]["fields"], direction)


def _synced_units(company, body, table) -> dict:
    """这张单的物料里从 MR.ERP 同步来的（按代码，没挂代码的按同名）→ ``{代码: 单位}``（形状同 `item_units.of_record`）。ERP 物料档不分
    进货 / 销售单位，这里只用来判「认不认得票面单位」，换多少由导入那一步现读的定。``table``：账套单位表，名称对不上代码的不给。"""
    from pearnly_erp_portal.masters import access  # 主档归属口径唯一的家

    names = sorted({str(item.get("name") or "").strip() for item in body.get("items") or ()} - {""})
    codes = sorted({str(item.get("code") or "").strip() for item in body.get("items") or ()} - {""})
    filters = {**access.ledger_filters(company), "ledger": contracts.LEDGER_MRERP, "is_active": 1}
    fields, found = ["name", "product_name", "express_code", "base_unit", "unit"], {}
    if codes:
        found.update({r.name: r for r in frappe.get_all("ERP Product", filters={**filters, "express_code": ["in", codes]}, fields=fields,
                                                       limit_page_length=len(codes) * 4)})
    if names:
        found.update({r.name: r for r in frappe.get_all("ERP Product", filters={**filters, "product_name": ["in", names]}, fields=fields,
                                                       limit_page_length=len(names) * 4)})
    wanted = {text_search.spelled(value) for value in (*names, *codes)}  # 库里「等于」不论泰文声调（D-118）
    found = {key: r for key, r in found.items() if wanted & {text_search.spelled(r.product_name), text_search.spelled(r.express_code)}}
    packs = {}
    for r in frappe.get_all("ERP Product Unit", filters={"parenttype": "ERP Product", "parent": ["in", list(found)]},  # bounded: 一张单的物料
                            fields=["parent", "unit_name", "factor_to_base"], order_by="idx asc", limit_page_length=0) if found else []:
        packs.setdefault(r.parent, []).append((r.unit_name, r.factor_to_base))
    code_of = {str(r.get("name") or "").strip()[:20]: r["code"] for r in table if r.get("code")}
    out = {}
    for r in found.values():
        sale, every = r.unit or r.base_unit, dict(packs.get(r.name) or ())
        buy = next((name for name in every if name != sale), sale)
        named = [r.base_unit, buy, sale]
        if any(name not in code_of for name in named):
            continue
        out[r.express_code] = {**item_units.of_product({
            "unit": code_of[r.base_unit], "purchase_unit": code_of[buy], "purchase_factor": every.get(buy) or 1,
            "sale_unit": code_of[sale], "sale_factor": every.get(sale) or 1, "names": {code_of[name]: name for name in named}}), "name": r.product_name}
    return out


def new_units_of(row, book, body) -> tuple:
    """这张单随单新建到 MR.ERP 的物料用哪个单位 → (``{自建代码: 单位}``, 要人选的)；判法在共用层（`pearnly_core.mrerp.new_units`，与 Cowork
    同一份）。选过的记在公司的选择里（同 Express 的 ``unit``）。"""
    from pearnly_erp_portal.express import choices as express_choices  # 同 :func:`prepare`

    direction = body["direction"]
    fields = express_contracts.pages(body)[0]["fields"]
    # 记在通用费用物料上的行（:func:`for_mrerp`）不问单位：页面明细与单据明细一行对一行，标记照带过去
    shown, lines = list(fields.get("items") or ()), list(body.get("items") or ())
    if len(shown) == len(lines):
        fields = {**fields, "items": [{**item, new_units.EXPENSE_LINE: True} if line.get(new_units.EXPENSE_LINE) else item
                                      for item, line in zip(shown, lines)]}
    known = {"observed": choices.observed(row, book), "mapped": contracts.products(body, _ledger_codes(row.name, body))}
    subjects = new_units.subjects(fields, direction)
    units, needed = new_units.judge(fields, direction, remembered=express_choices.chosen_many(row.name, new_units.UNIT, subjects, choices.place(row, book)[1])
                                    if subjects else {}, **known)
    return units, question_context.with_context(needed, fields, direction)


def _ledger_codes(company, body) -> set:
    """这张单明细里的代码中，属于这家公司账本是 MR.ERP 的物料（从 MR.ERP 读来的档）的那些；从 Express 同步来的旧档不算。"""
    codes = sorted({str(item.get("code") or "").strip() for item in body.get("items") or ()} - {""})
    if not codes:
        return set()
    from pearnly_erp_portal.masters import access  # 主档归属口径唯一的家

    filters = {**access.ledger_filters(company), "ledger": contracts.LEDGER_MRERP, "express_code": ["in", codes]}
    return set(frappe.get_all("ERP Product", filters=filters, pluck="express_code", limit_page_length=len(codes) * 4))


def picked(doctype, name) -> dict:
    """这张单写进哪本（CC 预选卡用，同 Express 预检 `_book_of` 的取法）：CC 对话 / 代录里是本对话账套；否则单据上记过的
    （``ledger_book``）；都没有按单据日期选。回 `mrerp.catalog.pick` 的结论（``{book, reason, options, subject}``）。"""
    row = _row(doctype, name, ["company", "doc_date", "ledger_book"]) if doctype in DIRECTIONS else None
    if not row:
        return {"book": None, "reason": contracts.NOT_CONFIGURED, "options": [], "subject": ""}
    return picked_for(row.company, str(row.doc_date or "")[:10], row.ledger_book)


def picked_for(company, day, ledger_book=None) -> dict:
    """同 :func:`picked`，给还没存成单据的（LINE 收单记录按票面日期，用户 11-19 出卡前问完）：本对话账套 → 记过的 → 按日期选。"""
    from pearnly_erp_portal.mrerp import catalog  # 同 :func:`prepare`

    # 都没有给 None（照单据日期选），不给空串（`catalog.pick` 把空串当「对话账套未定」）
    wanted = _wanted(choices.company_row(company)) or ledger_book or None
    return catalog.pick(company, day, wanted)


def send(doctype, name, manual=False):
    """（`express.push.send` 遇到账本是 MR.ERP 的单交过来，或「再写一次」）停下 / 失败的回到排队、排一次导入。回结论。

    ``manual``：人在明确的推送入口点的（ERP 的 CC 推送工具 `express.cc_tools`）：这个 MR.ERP 账号被踢过的标记先清掉、这次照常登录
    （:func:`release_kick`，11-09 风险 7）。其余（提交新单、每分钟巡检、选一次后再排、改票面合计放行）都不清，有标记时导入入口快速失败。

    加锁读现值再判再写（11-28 ④ code-review）：调用方这笔事务的读视图可能早于任务领取（:func:`_claim` 改成「正在导入」并提交）——
    连点两次「再写一次」、网页与 CC 同时点、选一次（:func:`answer`）之后再排；普通读看到「排队中 + 空原因」、把原因改回空，盖掉了
    「正在导入」，导入回来记结论时这张已不是本次领取，会转成结果不明。"""
    row = _row(doctype, name, ["name", "status", "company", "ledger_state", "ledger_reason"], for_update=True)
    if not row or row.status != "submitted" or not handles(row.company):
        return {"status": "not_ready"}
    if manual:
        release_kick(row.company)
    if row.ledger_state == express_contracts.QUEUED and row.ledger_reason == contracts.IMPORTING:
        return {"status": "already_queued"}
    if row.ledger_state == express_contracts.QUEUED and not manual and contracts.retry_of(row.ledger_reason)[0] > 1:
        return {"status": "already_queued"}  # 等着自动再试：不清次数，到点由每分钟那一轮排；人点的才立刻从头试
    if row.ledger_state in (express_contracts.WRITTEN, express_contracts.MISMATCH):
        return {"status": "already_queued"}
    if row.ledger_reason == express_contracts.WITHDRAWN and not manual:
        return {"status": "held", "reason": express_contracts.WITHDRAWN}  # 人撤回了的（:func:`take_back`）：人点【重试】、明确再推才写
    if str(row.ledger_reason or "").startswith(contracts.UNKNOWN):
        return {"status": "held", "reason": contracts.UNKNOWN}  # 结果不明：不自动重推
    _set(doctype, name, {"ledger_state": express_contracts.QUEUED, "ledger_reason": "", "ledger_needed": None,
                         "ledger_target": contracts.LEDGER_MRERP})
    frappe.db.commit()
    dispatch(doctype, name)
    return {"status": "sent"}


def can_take_back(row) -> bool:
    """这张能不能撤回：只有停在「没有账套」、等选过的那本回来的。排队中的一两分钟内就导入，正在导入、结果不明、写成了的可能已在 MR.ERP 里。"""
    return row.get("ledger_target") == contracts.LEDGER_MRERP and row.get("ledger_state") == express_contracts.HELD \
        and (row.get("ledger_reason") == express_contracts.NO_BOOK or awaits_chosen(row)) and row.get("status") == "submitted"


def awaits_chosen(row) -> bool:
    """停着等选过的那本账套回来的（同 Express 的 `contracts.BOOK_AWAY`）：记号之外再看停着的题是不是账套那一道——记号留着、之后又停在别的题上的不算。"""
    from pearnly_erp_portal.express import choices as express_choices  # 同 :func:`prepare`

    if row.get("ledger_reason") != contracts.CHOICE or not row.get("ledger_awaits_set"):
        return False
    return [item.get("kind") for item in json.loads(row.get("ledger_needed") or "[]")] == [express_choices.ACCOUNT_SET]


def take_back(doctype, name) -> bool:
    """撤回一张停在「没有账套」的（同 Express 的「撤回」，停在已取消、可【重试】）：人已在 MR.ERP 手工录过的，账套补上后不会再写一张
    （D-174）。锁里按现值判；再撤一次同一结果。撤不了回假。权限由调用方核，调用方提交。"""
    row = _row(doctype, name, ["status", "ledger_target", "ledger_state", "ledger_reason", "ledger_awaits_set", "ledger_needed"], for_update=True)
    if not row:
        return False
    if row.ledger_state == express_contracts.HELD and row.ledger_reason == express_contracts.WITHDRAWN:
        return True
    if not can_take_back(row):
        return False
    _set(doctype, name, {"ledger_reason": express_contracts.WITHDRAWN, "ledger_state": express_contracts.HELD, "ledger_needed": None})
    return True


def release_kick(company) -> bool:
    """清掉这家公司 MR.ERP 账号的「被踢」标记（`pearnly_core.mrerp.kick_mark`，与 Cowork 同一个标记）：只给人点的推送入口用。"""
    from pearnly_core.mrerp import kick_mark as account_kick
    from pearnly_core.mrerp.session import lock_key

    from pearnly_erp_portal.mrerp import catalog  # 同 :func:`prepare`

    row = choices.company_row(company)
    if not row:
        return False
    # 这家公司各年度账套所在的连接（一般是同一条）：哪本被选中都可能用到，各清一次
    names = dict.fromkeys([row.mrerp_connection] + [book["connection"] for book in catalog.books_of(company)])
    cleared = False
    for name in filter(None, names):
        lease = connections.lease(name)  # loop-query: 一家公司的 MR.ERP 连接，一般一条、至多几条
        if lease.get("username"):
            cleared = account_kick.clear(lock_key(lease["system_url"], lease["username"])) or cleared
    return cleared


def _due(row) -> bool:
    """等着自动再试的单到没到点（不是在等再试的一律到了）。"""
    attempt, _last = contracts.retry_of(row.ledger_reason)
    return attempt < 2 or again.due(attempt, frappe.utils.get_datetime(row.ledger_sent_at) if row.ledger_sent_at else None, now_datetime())


def _claim(doctype, name):
    """行锁里从「排队中」领成「正在导入」并提交；领不到、还没到再试的时候回 None。"""
    row = _row(doctype, name, ["name", "owner", "company", "status", "ledger_state", "ledger_reason", "ledger_sent_at"], for_update=True)
    if not row or row.status != "submitted" or row.ledger_state != express_contracts.QUEUED \
            or row.ledger_reason == contracts.IMPORTING or not handles(row.company) or not _due(row):
        frappe.db.rollback()
        return None
    return row


def _stopped(prepared) -> dict:
    """准备停下的结论 → 记在单据上的几栏。"""
    return {"ledger_state": express_contracts.FAILED if "failed" in prepared else express_contracts.HELD,
            "ledger_reason": prepared.get("failed") or prepared.get("hold"),
            "ledger_book": (prepared.get("book") or {}).get("key") or None,
            # 停在没有账套、或等选过的那本回来的（D-213）：从这版起记下，账套补上后巡检自己写（:func:`_account_set_found`）；以前停下的没有这个记号
            "ledger_awaits_set": int(bool(prepared.get("awaits_set") or prepared.get("hold") == express_contracts.NO_BOOK)),
            "ledger_needed": json.dumps(prepared.get("needed") or [], ensure_ascii=False) if "hold" in prepared else None}


def _asks_more(doctype, name, document) -> bool:
    """答完一轮当场再判一次（不连网）：答了才判得出的下一题（选完物料问单位、选完单位问换算）接着停在单据上，页面同一次接着弹，不等后台那一趟。
    回还有没有题；判不了的照旧交后台。"""
    try:
        prepared = prepare(doctype, name, document)
    except Exception:  # noqa: BLE001 — 答案已记下：后台导入那一趟会再判、照实记原因
        frappe.db.rollback()
        frappe.clear_messages()
        return False
    row = _row(doctype, name, ["ledger_state", "ledger_reason"], for_update=True) if prepared.get("needed") else None
    if not row or row.ledger_state != express_contracts.QUEUED or row.ledger_reason:
        frappe.db.commit()   # 没有题，或这会儿巡检已领走、人已撤回
        return False
    values = _stopped(prepared)
    with stock_keep.booked(doctype, name, values):
        _set(doctype, name, values)  # overwrite-ok: 上面已加锁重读，仍在排队、没人动过才停在下一题
    frappe.db.commit()
    return True


def run(doctype, name, document, link=None):
    """（后台任务，经 `express.push.mrerp_run`）领一张、准备、导入（不持行锁）、记结论。重复排队无副作用。``link``：写成后把 MR.ERP 里
    实际用的代码挂回单据上的物料与对方（`express.push.link_mrerp`，本域不反向导入 express.push）。"""
    if not mrerp.enabled():
        return
    # 连网的共用层（requests / openpyxl / Redis）只在导入任务里载入：本模块在只有标准库的离线检查里也要能导入（Express 入口导入它）
    from pearnly_core.mrerp.push import recheck
    from pearnly_core.mrerp.push.execute import execute
    from pearnly_core.mrerp.session import lock_key
    from pearnly_core.session_lock import operator_holds

    row = _claim(doctype, name)
    if row is None:
        return
    prepared = prepare(doctype, name, document)
    book = prepared.get("book") or {}
    if "failed" in prepared or "hold" in prepared:
        values = _stopped(prepared)
        with stock_keep.booked(doctype, name, values):
            _set(doctype, name, values)
        frappe.db.commit()
        return
    company = prepared["company"]
    lease = connections.lease(book["connection"])
    if not lease.get("username") or not lease.get("password"):
        _set(doctype, name, {"ledger_state": express_contracts.HELD, "ledger_reason": contracts.NO_LOGIN})
        frappe.db.commit()
        return
    if operator_holds(lock_key(lease["system_url"], lease["username"])):
        if contracts.retry_of(row.ledger_reason)[0] < 2:  # 试过的留着次数，不改原因
            _set(doctype, name, {"ledger_reason": contracts.ACCOUNT_BUSY})  # 等账号：照旧排队，每分钟再看
        frappe.db.commit()
        return
    if recheck.held(lock_key(lease["system_url"], lease["username"])):  # 前面有一张结果不明、MR.ERP 连列表都读不了：先排着，每分钟再看
        if row.ledger_reason and contracts.retry_of(row.ledger_reason)[0] < 2:
            _set(doctype, name, {"ledger_reason": ""})
        frappe.db.commit()
        return
    values = {"ledger_reason": contracts.IMPORTING, "ledger_sent_at": now_datetime(), "ledger_book": book["key"]}
    with stock_keep.booked(doctype, name, values):
        _set(doctype, name, values)
    frappe.db.commit()  # 领取落定、行锁释放，之后才对外请求

    today = site_time.today()
    secrets = {"username": lease["username"], "password": lease["password"]}
    remember = _remember(doctype, name, prepared, book)
    if prepared.get("stock"):
        from pearnly_core.mrerp.push import stock as stock_push  # 库存入库 / 出库导入（同上，只在任务里载入）

        outcome = stock_push.execute(prepared["payload"], {"account_set": book["key"]}, secrets, lease["system_url"], on_sent=remember)
    elif prepared.get("form"):
        from pearnly_core.mrerp.push import stock_form  # 调拨 / 调整：网页表单原生保存（同上）

        outcome = stock_form.execute(prepared["payload"], {"account_set": book["key"]}, secrets, lease["system_url"], today, on_sent=remember)
    else:
        outcome = execute(prepared["payload"], {"account_set": book["key"]}, secrets, lease["system_url"], today, on_sent=remember)
    try:
        # 只是给选择用的缓存：撞冲突整笔重来（只重来存选项这一段，不再导入），用尽 / 存不了都不影响导入结论
        conflicts.retried(_observe, book["connection"], book["key"], outcome.get("menus"), outcome.get("masters") or None)
    except Exception:  # noqa: BLE001 — 只是给选择用的缓存，存不了不影响导入结论
        frappe.db.rollback()
    # 记结论（④ A2 #16，11-28）：导入已经发出、结果在手里，这一段撞冲突（1213 / 保存前比对）只整笔重来这一段，不再导入。
    # 原来不在 `retried` 里：撞一次任务就失败，单据停在「正在导入」，15 分钟后被 :func:`poll` 转成结果不明，已写进 MR.ERP 的也要人工核。
    # 用尽照旧抛出（同修前：停在「正在导入」，由巡检转结果不明）。
    values = conflicts.retried(_conclude, doctype, name, contracts.settle(outcome, contracts.retry_of(row.ledger_reason)[0]), prepared, book, company.name)
    if values and str(values.get("ledger_reason") or "").startswith(contracts.UNKNOWN):
        if outcome.get("recheck"):
            remember(outcome["recheck"])  # 系统自己先去找几次（:func:`look_again`），找不到才等人；从此刻重新算几点去
            recheck.doubt(lock_key(lease["system_url"], lease["username"]))
        return
    _landed(doctype, name, values, outcome, prepared, book, company, link)


def _remember(doctype, name, prepared, book):
    """→ 导入发出之前存下「去哪里找这一张」的函数（`pearnly_core.mrerp.push.recheck.remember`）：连同找到以后挂代码要用的那几样
    （`express.push.link_mrerp`）——那时单子可能停着、主档也变了，不重新准备。"""
    from pearnly_core.mrerp import new_units
    from pearnly_core.mrerp.push import known_parties, recheck  # 同 :func:`run`，只在任务里载入

    mark, mappings = recheck.key(frappe.local.site, doctype, name), (prepared.get("payload") or {}).get("mappings") or {}
    kept = {"direction": prepared.get("direction"),
            "payload": {"mappings": {key: mappings[key] for key in (known_parties.MAPPING, new_units.MAPPING) if mappings.get(key)}}}
    return lambda sent: recheck.remember(mark, sent, book={"connection": book["connection"], "key": book["key"]}, prepared=kept)


def _landed(doctype, name, values, outcome, prepared, book, company, link):
    """记好结论以后、写进了 MR.ERP 的那几件：把用到的代码挂回单据、排一次主档整读。"""
    if values and values.get("ledger_state") in (express_contracts.WRITTEN, express_contracts.MISMATCH):
        if link is not None and (outcome.get("meta") or {}).get("codes"):
            try:
                # 先挂码再排主档整读：读回来按代码认这一件，不另建同名的（12-24 D-71）
                conflicts.retried(link, doctype, name, company.name, outcome["meta"]["codes"], prepared, book)
            except Exception:  # noqa: BLE001 — 单已写进 MR.ERP、结论已记：挂不上只记日志
                frappe.db.rollback()
                frappe.log_error(title="ERP MR.ERP codes not linked", message=frappe.get_traceback()[-1500:])
    if values and express_contracts.landed(values.get("ledger_state"), values.get("ledger_reason"), values.get("ledger_docnum")):
        # 写进了 MR.ERP（含写入核不上、迟到写成）：排一次主档整读（公司接入 `mrerp.masters.after_write`：去重、只排队、出错只记日志不抛）
        from pearnly_erp_portal.mrerp import masters  # 主档整读那一侧在写账之后才用到（同上，用到时导入）

        masters.after_write(company.name)


def look_again(doctype, name, link=None):
    """（后台任务，经 `express.push.mrerp_look_again`）结果不明的这一张到 MR.ERP 列表里按单号找一次（`pearnly_core.mrerp.push.recheck`）：
    找到就照写成的记；没有、对不上、这个单号已记在别的单上的不下结论，到点再看，看完几次照旧等人核。不自动重推。"""
    if not mrerp.enabled():
        return
    from pearnly_core.mrerp.push import recheck  # 同 :func:`run`

    mark = recheck.key(frappe.local.site, doctype, name)
    entry = recheck.due(mark)
    row = _row(doctype, name, ["company", "status", "ledger_state", "ledger_reason"]) if entry else None
    if not row or not _unknown(row) or not handles(row.company):
        return
    state = recheck.UNREADABLE  # 中途出错的也算看过一次：不每分钟再来
    try:
        state = _look_once(doctype, name, row, entry, link)
    finally:
        recheck.after(mark, entry, state)


def _look_once(doctype, name, row, entry, link) -> str:
    from pearnly_core.mrerp.push import recheck  # 同 :func:`run`
    from pearnly_core.mrerp.session import lock_key
    from pearnly_core.session_lock import operator_holds

    book = entry["book"]
    lease = connections.lease(book["connection"])
    frappe.db.commit()  # 对外请求期间不留着读视图
    busy = bool(lease.get("username")) and operator_holds(lock_key(lease["system_url"], lease["username"]))
    found = {"state": recheck.BUSY} if busy else recheck.look(lease, book["key"], entry)
    if found["state"] == recheck.FOUND and _taken(found["docnum"], book["key"], doctype, name):
        found = {"state": recheck.ABSENT}
    if found["state"] == recheck.FOUND:
        outcome = {"status": "success", "docnum": found["docnum"], "reason": "", "meta": recheck.meta_of(entry["sent"], found)}
        company = choices.company_row(row.company)
        # 人这会儿核过了的以人的为准：锁内再核一次仍是结果不明才记
        values = conflicts.retried(_conclude_found, doctype, name, contracts.settle(outcome), book, company.name)
        if values:
            _landed(doctype, name, values, outcome, {**(entry.get("prepared") or {}), "company": company}, book, company, link)
    return found["state"]


def _unknown(row) -> bool:
    return row.ledger_state == express_contracts.HELD and str(row.ledger_reason or "").startswith(contracts.UNKNOWN)


def _conclude_found(doctype, name, values, book, company):
    row = _row(doctype, name, ["ledger_state", "ledger_reason"], for_update=True)
    if not row or not _unknown(row):
        frappe.db.commit()
        return None
    return _conclude(doctype, name, values, {}, book, company)


def _taken(docnum, account_set, doctype, name) -> bool:
    """这个 MR.ERP 单号已经记在这本账套的另一张单上（采购票的单号是供应商的，可能同号）：不能再算成这一张的。"""
    return any(frappe.get_all(kind, filters={"ledger_docnum": docnum, "ledger_book": account_set, "ledger_target": contracts.LEDGER_MRERP,  # loop-query: 几种单据各一次
                                             **({"name": ["!=", name]} if kind == doctype else {})}, fields=["name"], limit_page_length=1)
               for kind in DIRECTIONS)


def _observe(connection, account_set, menus, masters):
    choices.observe(connection, account_set, menus, masters)
    frappe.db.commit()


def party_asked(row, book, body, stopped=False) -> list:
    """导入那一步因对方档停下后要人选的：同步来的主档判得出就用它的题；它还没跟上（刚在 MR.ERP 多出来的档），按停下时存回的候选出。
    ``stopped``：导入刚停下（:func:`_conclude`）——候选是这一刻现读的，比同步来的主档新，先按它出题。不然主档还认着一个已经删掉的编码时
    回空题：单停在「要人选」却没有可选的，重试又停。"""
    from pearnly_core.mrerp import masters as master_rules
    from pearnly_core.mrerp.push import known_parties

    found = party_of(row, body, book)
    if not found["frozen"] or not stopped and (found["needed"] or found["frozen"].get("code")):
        return found["needed"]  # 同步来的主档已定了码（同 :func:`prepare` 交给导入的）：不按存回的候选另问
    rows = ((choices.observed(row, book) or {}).get(master_rules.PARTIES) or {}).get(known_parties.SIDES[body["direction"]]) or []
    rows = known_parties.kept(rows, now_datetime()) if rows else []  # 与存回时（`choices.observe`）同一个钟
    fields = express_contracts.pages(body)[0]["fields"]
    # 单上的对方编码只认 `party_of` 留下的（别的账本的编码它已去掉）：从票面原样带回来，会被当成来源已给了编码、出不了题
    judged = {**{key: value for key, value in fields.items() if key not in PARTY_CODE_KEYS}, **found["frozen"]["fields"]}
    question = known_parties.question(judged, body["direction"], rows, found["frozen"]["answers"])
    return question_context.with_context([question], fields, body["direction"]) if question else found["needed"]


def held_party(doctype, name, company) -> list | None:
    """这张此刻停在「要人选」、停下时存在单上的题里有对方档：再判（LINE 出题、待处理与 CC 的卡、收答案）就问存着的那一题，同单据页弹窗；
    已照它的选项答过的不再问。同步来的主档可能还认着旧税号（D-149），存回的候选也可能是更早别的单留下的，都不拿来重出这一题。
    不是停在这一题上的回 None（调用方照旧按主档判，:func:`party_asked`）。"""
    from pearnly_erp_portal.express import choices as express_choices  # 同 :func:`prepare`

    row = _row(doctype, name, ["ledger_state", "ledger_reason", "ledger_needed", "ledger_book"]) or {}
    if row.get("ledger_state") != express_contracts.HELD or row.get("ledger_reason") != contracts.CHOICE:
        return None
    asked = [item for item in json.loads(row.get("ledger_needed") or "[]") if item.get("kind") == "party"]
    if not asked:
        return None
    key = lambda item: item.get("record_subject") or item["subject"]  # noqa: E731  答案记在哪个键上，同收答案那处
    told = express_choices.chosen_many(company, "party", [key(item) for item in asked], row.get("ledger_book") or "")
    return [item for item in asked if told.get(key(item)) not in {option["code"] for option in item.get("options") or ()}]


def _conclude(doctype, name, values, prepared, book, company):
    """把导入结论记回单据并提交，回写下的值（没写回 None）。由 :func:`run` 经 `conflicts.retried` 调：重来只重来这一段。

    先加锁读这张的状态与账本栏（导入那几十秒本事务提交过，普通读的读视图可能比别人刚提交的旧）：
    - 导入期间在 ERP 作废了（11-13）：导入成的不记成干净的「已写入」，转人工、单号如实留着（同 Express 已领走的）；没导入成的清账本栏；
      结果不明的照旧交人核。作废会清掉账本栏（`express.push.void`），所以先于「还是不是本次领取」判。
    - 仍是本次领取（排队中 + 正在导入）：按导入结果写。
    - 已被别的路径改过（主会话 11-28 定的口径）：现值是结果不明（巡检转的）、导入其实写进了的，照实记已写入与单号（导入结果是事实，
      「结果不明」只是猜测）；导入写进了或结果不明（可能写进了）、而现值是别的意外状态的，转人工：停在结果不明（同巡检转的那种，
      `send` / 再写一次 / 巡检 / 选一次都不再导入，防 MR.ERP 里再多一张），写进了的单号记在单据上，另记一条错误日志带原状态与单号；
      确定没写进去的以别人的结论为准。"""
    row = _row(doctype, name, ["status", "ledger_state", "ledger_reason", "ledger_docnum"], for_update=True)
    if not row:
        return None
    values = dict(values)
    if values["ledger_reason"] == contracts.CHOICE:
        fresh = choices.company_row(company)
        if prepared.get("stock") or prepared.get("form"):
            from pearnly_erp_portal.mrerp import stock  # 同 :func:`_row`

            needed = stock.needed(fresh, book, prepared["menu_kind"])
        else:
            menu_view, master_view = choices.views(fresh, book)
            needed = [*contracts.needed(menu_view, master_view, prepared["direction"]),
                      *party_asked(fresh, book, prepared["body"], stopped=True), *units_of(fresh, book, prepared["body"], prepared["doc_kind"])["needed"]]
        values["ledger_needed"] = json.dumps(needed, ensure_ascii=False)
    else:
        values["ledger_needed"] = None
    written = values["ledger_state"] in (express_contracts.WRITTEN, express_contracts.MISMATCH)
    landed = written or values["ledger_reason"].startswith(contracts.UNKNOWN)  # 写进了，或可能写进了
    unknown_now = str(row.ledger_reason or "").startswith(contracts.UNKNOWN)
    if row.status == "void":
        # 写进了的（含写入核不上 mismatch：导入成了、只是合计核不上，原因是空的）一并按「写进去后作废」转人工、单号留着
        # （11-28 ④ code-review：原来只认 written，mismatch 落进下一支被清空账本栏、MR.ERP 单号丢了）
        if written:
            values.update(ledger_state=express_contracts.HELD, ledger_reason=contracts.VOIDED_AFTER_WRITE,
                          ledger_needed=None)
        elif not values["ledger_reason"].startswith(contracts.UNKNOWN):
            values = {"ledger_state": None, "ledger_reason": "", "ledger_needed": None}
    elif row.ledger_state == express_contracts.QUEUED and row.ledger_reason == contracts.IMPORTING:
        pass  # 仍是本次领取：照导入结果写
    elif written and unknown_now:
        pass  # 巡检转成结果不明、其实写进了：照实记已写入
    elif not landed or unknown_now:
        frappe.db.commit()  # 确定没写进去、或已经停在结果不明：别人的结论为准；这笔只加锁读过，提交只是放掉行锁
        return None
    else:
        frappe.log_error(title="ERP MR.ERP import landed after the document moved on",
                         message=f"{doctype} {name}: {row.ledger_state} {row.ledger_reason}; "
                                 f"MR.ERP {values.get('ledger_docnum') or values['ledger_reason']}")
        values = {"ledger_state": express_contracts.HELD, "ledger_reason": f"{contracts.UNKNOWN}: {contracts.MOVED_DURING_IMPORT}",
                  "ledger_needed": None, "ledger_docnum": (values.get("ledger_docnum") if written else row.ledger_docnum) or ""}
    _set(doctype, name, values)
    if written:
        from pearnly_erp_portal.express import own_book, target

        target.wrote(company, book["key"], frappe.db.get_value(doctype, name, own_book.DATES[doctype]), book)  # 这一年写的是哪本（D-309）
    frappe.db.commit()
    return values


def resolve_unknown(doctype, name, entered, docnum=None) -> bool:
    """结果不明的单由人在 MR.ERP 核对后记下（ERP 单据弹窗「已在 MR.ERP 核对」、CC `erp_resolve_push_result`）：已入账记已写入 + 单号、
    排一次主档整读（同写成）；没有入账回到可再推（「重试」）。只收停在 MR.ERP 结果不明的单，别的回假；公司此刻接没接 MR.ERP 不论（后来改接
    Express、断开了，核对结果照样要有地方记，D-182）。谁何时判了什么记在
    单据的评论里。权限由调用方核（同 :func:`answer`）。"""
    row = _row(doctype, name, ["company", "ledger_state", "ledger_reason"], for_update=True)
    if not row or row.ledger_state != express_contracts.HELD \
            or not str(row.ledger_reason or "").startswith(contracts.UNKNOWN):
        return False
    values = contracts.checked(entered, docnum)
    with stock_keep.kept(doctype, name):
        _set(doctype, name, {**values, "ledger_needed": None})
    _audit(doctype, name, row.ledger_reason, values)
    frappe.db.commit()
    from pearnly_core.mrerp.push import recheck

    recheck.settled(recheck.key(frappe.local.site, doctype, name))
    if entered:
        from pearnly_erp_portal.mrerp import masters  # 同 :func:`run`

        masters.after_write(row.company)
    return True


def _audit(doctype, name, before, values):
    """核对记录（谁、何时、判了什么、原来的原因）：单据评论，内部记录不经翻译。"""
    frappe.get_doc({"doctype": "Comment", "comment_type": "Info", "reference_doctype": doctype, "reference_name": name,
                    "content": f"MR.ERP check by {frappe.session.user}: "
                               + (f"entered {values.get('ledger_docnum') or ''}".strip() if values["ledger_state"] == "written"
                                  else "not entered") + f" (was {before})"}).insert(ignore_permissions=True)


def answer(doctype, name, answers, document=None) -> bool | None:
    """单据上选要人选的 MR.ERP 项（``[{kind, subject, value}]``，只认停在单据上的那几项、这一项能选的值）：记在公司上后再排。
    权限由调用方核（同 `express.api.answer`）。全部认得回真，有认不得的回假；已经不用答了（别人先答掉、换了别的题、撤回了）回 None（D-186）。"""
    from pearnly_core.transaction import conflicts

    frappe.db.commit()  # 只读过。记答案这一步撞上死锁、等锁整笔重来（D-184）
    kept = conflicts.attempt(_record, doctype, name, answers, busy=True)
    if kept and not (document and _asks_more(doctype, name, document)):
        send_answered(doctype, name)
    return kept


def requeue_answered(doctype, name) -> bool:
    """题答完了、仍停在要人选的这张放回排队中（同 `express.push.requeue_answered`，调用方提交）：之后排导入撞锁、出错，每分钟巡检接着排。
    加锁按现值判：别人先答完、撤回了的不动，回假。"""
    row = _row(doctype, name, ["ledger_state", "ledger_reason"], for_update=True)
    if not row or row.ledger_state != express_contracts.HELD or row.ledger_reason != contracts.CHOICE:
        return False
    _set(doctype, name, {"ledger_state": express_contracts.QUEUED, "ledger_reason": "", "ledger_needed": None, "ledger_target": contracts.LEDGER_MRERP})
    return True


def send_answered(doctype, name) -> dict:
    """:func:`requeue_answered` 提交之后排导入：撞锁自己重来，用尽就留在排队中由每分钟巡检接着排，不报错（同 `express.push.send_answered`）。"""
    from pearnly_core.transaction import conflicts

    try:
        return conflicts.retried(send, doctype, name, busy=True) or {}
    except (conflicts.Exhausted, conflicts.RollbackFailed):
        frappe.db.rollback()
        return {"status": express_contracts.QUEUED}


def _record(doctype, name, answers):
    """:func:`answer` 记下答案、放回排队那一步，做完提交。回真 = 接着排导入；假 = 不认得，一个都没记；None = 这一题已经不用答了。"""
    row = _row(doctype, name, ["company", "ledger_state", "ledger_needed", "ledger_book"])
    if not row:
        return False
    if row.ledger_state != express_contracts.HELD or not handles(row.company):
        return None
    try:
        needed = {(item["kind"], item["subject"]): item for item in _as_of_now(doctype, name, row.company, json.loads(row.ledger_needed or "[]"))}
    except (ValueError, KeyError, TypeError):
        return False
    from pearnly_erp_portal.express import choices as express_choices  # 同 :func:`prepare`
    from pearnly_erp_portal.mrerp import catalog

    if not any(isinstance(given, dict) and (given.get("kind"), given.get("subject")) in needed for given in answers or []):
        return None  # 答的那几题一道都不在问了：别人答完、重新准备后停在别的题或别的原因上
    # 菜单 / 默认值记在停下时选中的那本名下（单据上的 ``ledger_book``）；那本已不在这家名单里就不收
    book = catalog.pick(row.company, None, row.ledger_book)["book"] if row.ledger_book else None
    where = str(row.ledger_book or "")
    for given in answers or []:
        item = needed.get((given.get("kind"), given.get("subject"))) if isinstance(given, dict) else None
        value = str(given.get("value") or "").strip() if item else ""
        if item and item["kind"] == UNIT:
            told = item_units.accepted(item, value)  # 选一个单位，或填换算（已有物料，D-80）
            if told is None:
                return False
            express_choices.remember(row.company, UNIT, item["subject"], *told, book=where)  # loop-query: 一张单几件单位要人定的物料
            continue
        options = {option["code"]: option.get("name") or "" for option in (item or {}).get("options") or []}
        if not item or value not in options:
            return False
        if item["kind"] == "item":
            express_choices.remember(row.company, "item", item["subject"], value, options[value] or item.get("label") or "", book=where)  # loop-query: 一张单没认出的几行
            continue
        if item["kind"] == "party":
            # 同税号几个档只记在这张单自己的键上（``record_subject``），其余按这一家记（同写 Express）
            express_choices.remember(row.company, "party", item.get("record_subject") or item["subject"], value,  # loop-query: 一张单一个对方
                                     options[value] or item.get("label") or "", book=where)
            continue
        if item["kind"] == express_choices.ACCOUNT_SET:
            # 同期两本选哪本：与 Express 同一个记忆（这家公司 × 这个会计年度），`catalog.pick` 下次照它选
            express_choices.remember(row.company, express_choices.ACCOUNT_SET, item["subject"], value,  # loop-query: 停在单据上的几项
                                     options[value] or item.get("label") or "")   # 用哪本：值就是账套，不带 ``book``
            continue
        if (row.ledger_book and book is None) or choices.choose(row.company, item["kind"], item["subject"], value, book) is None:
            return False
    if not requeue_answered(doctype, name):
        frappe.db.rollback()  # 巡检刚把它排上（选过的那本账套回来了，D-213）或别人先答完：这次的答案不记
        return None
    frappe.db.commit()
    return True


def _as_of_now(doctype, name, company, needed) -> list:
    """停下时存的「账套」那一题按此刻的名单出（页面显示的也是它，`express.book_choice.as_of_now`）。"""
    from pearnly_erp_portal.express import choices as express_choices  # 同 :func:`prepare`

    from pearnly_erp_portal.mrerp import items

    needed = items.with_options(company, needed)   # 「选择物料」的选项几千件，不存在单据上
    if not any(item["kind"] == express_choices.ACCOUNT_SET for item in needed):
        return needed
    from pearnly_erp_portal.express import book_choice

    day = str((_row(doctype, name, ["doc_date"]) or {}).get("doc_date") or "")[:10] if doctype in DIRECTIONS else ""
    if not day:
        return needed
    return [book_choice.as_of_now(company, day, item) if item["kind"] == express_choices.ACCOUNT_SET else item for item in needed]  # loop-query: 一张单至多一道账套题


def poll():
    """（每分钟，`express.push.poll` 末尾调）等账号的、到点自动再试的再排；「正在导入」超过 15 分钟的（进程死了）转结果不明。"""
    if not mrerp.enabled():
        return
    stale = now_datetime() - timedelta(minutes=contracts.IMPORTING_MINUTES)
    for doctype in DIRECTIONS:
        # 全部看（12-22：原来只看最旧的 100 张，等账号的排在前面不动，后面的轮不到）；逐张只是排任务，按单去重
        rows = frappe.get_all(doctype, filters={"ledger_target": contracts.LEDGER_MRERP,  # bounded: 排队中还没写进 MR.ERP 的单
                                                "ledger_state": express_contracts.QUEUED, "status": "submitted"},
                              fields=["name", "ledger_reason", "ledger_sent_at"], order_by="modified asc",
                              limit_page_length=0)
        gone = _leave_behind(doctype, rows)  # loop-query: 几种单据各一次
        for row in rows:
            if row.name in gone:
                continue
            if row.ledger_reason == contracts.IMPORTING:
                if row.ledger_sent_at and frappe.utils.get_datetime(row.ledger_sent_at) < stale:
                    _interrupted(doctype, row.name, stale)
            elif _due(row):
                # 列出时的旧值只决定排不排：任务领取时在行锁里按现值再核一次（:func:`_claim`：仍排队中、不在导入、已提交），
                # 列出之后被转走的这一件领不到、什么都不改
                dispatch(doctype, row.name)
        _account_set_found(doctype)  # loop-query: 几种单据各一次
        _look_again_later(doctype)  # loop-query: 同上
        frappe.db.commit()


LEFT_REASONS = (contracts.CHOICE, *express_contracts.AUTO_RETRY_REASONS)


def _leave_behind(doctype, rows) -> set:
    """（每分钟，:func:`poll`）公司已改接 Express 的 MR.ERP 单标「已断开」（:func:`left_behind`），回标了哪几张。站点里没有接过 MR.ERP、现在接着
    Express 的公司就不看。撞锁、出错的这一张下一分钟再来，不挡后面的。"""
    if not frappe.get_all("ERP Company", filters={"express_enabled": 1, "mrerp_connection": ["is", "set"]}, fields=["name"], limit_page_length=1):
        return set()
    held = frappe.get_all(doctype, filters={"ledger_target": contracts.LEDGER_MRERP, "ledger_state": express_contracts.HELD,  # bounded: 停着等人的 MR.ERP 单
                                            "ledger_reason": ["in", list(LEFT_REASONS)], "status": "submitted"}, fields=["name"], limit_page_length=0)
    gone = set()
    for name in [row.name for row in [*held, *rows] if row.get("ledger_reason") != contracts.IMPORTING]:
        try:
            if left_behind(doctype, name):  # loop-query: 只在有公司从 MR.ERP 改接 Express 的站点
                gone.add(name)
            frappe.db.commit()
        except Exception:  # noqa: BLE001 — 撞锁等：下一分钟再标
            frappe.db.rollback()
            frappe.clear_messages()
    return gone


def left_behind(doctype, name) -> bool:
    """单据的账本是 MR.ERP、公司已改接 Express，还排着、停在要人选或会自己再试的原因（没有账套……）上的：两种账本的巡检都不会再写它，标「已断开」（同断开 Express 时
    `express.push.detach`，D-171），回标了没有。只是断开、还没接别的不标：重新接上同一本会接着写。正在导入的、结果不明的、写进去了的不动。"""
    row = _row(doctype, name, ["company"])
    if not row or not row.company or not frappe.db.get_value("ERP Company", row.company, "express_enabled"):
        return False
    row = _row(doctype, name, ["ledger_target", "ledger_state", "ledger_reason"], for_update=True)
    waiting = row and row.ledger_target == contracts.LEDGER_MRERP and (
        row.ledger_state == express_contracts.QUEUED and row.ledger_reason != contracts.IMPORTING
        or row.ledger_state == express_contracts.HELD and row.ledger_reason in LEFT_REASONS)
    if waiting:
        _set(doctype, name, {"ledger_state": express_contracts.DETACHED, "ledger_reason": contracts.DISCONNECTED, "ledger_needed": None})
    return bool(waiting)


def let_go(doctype, name) -> bool:
    """公司断开 Express 时（`express.push.detach`），名下账本是 MR.ERP、确定没写进去的这张也标「已断开」，回标了没有。结果不明的等人核对，
    正在导入的等结果，已经写进去的（作废以后才写成）不说没写。加锁按现值判：导入的结论可能刚落下。"""
    row = _row(doctype, name, ["ledger_target", "ledger_state", "ledger_reason"], for_update=True)
    reason = str(row and row.ledger_reason or "")
    if not row or row.ledger_target != contracts.LEDGER_MRERP or row.ledger_state not in express_contracts.OPEN_STATES \
            or reason.startswith(contracts.UNKNOWN) or reason in (contracts.IMPORTING, *contracts.VOIDED):
        return False
    _set(doctype, name, {"ledger_state": express_contracts.DETACHED, "ledger_reason": contracts.DISCONNECTED, "ledger_needed": None})
    return True


def _account_set_found(doctype):
    """停在「没有账套」、等选过的那本回来的（列表照 `express.contracts.AUTO_RETRY_REASONS` 显示「录入中」）：账套补上了就放回排队、排一次导入，同 Express 每分钟
    那一轮；还没有的不动（D-174：原来没有人再看，补上了也一直停着）。有没有按单据日期只读看一眼（`catalog.pick`），加锁按现值再改；逐张提交，
    一张撞锁只放过这一张、下一分钟再看，不中断这一轮（同 `express.push._retry`）。

    **只管带着记号 ``ledger_awaits_set`` 的**（这版起停下时才记，:func:`run`）。上线前就停着的一张都不自动写：可能早有人在 MR.ERP 手工录过，
    写进去就是第二张，而且撤不回（主会话 12-28 定）；人点【重试】照旧能写。"""
    from pearnly_core.transaction import conflicts
    from pearnly_erp_portal.express import choices as express_choices  # 同 :func:`prepare`
    from pearnly_erp_portal.mrerp import catalog

    waiting = {"ledger_target": contracts.LEDGER_MRERP, "ledger_state": express_contracts.HELD, "status": "submitted", "ledger_awaits_set": 1}
    reasons = (express_contracts.NO_BOOK, contracts.CHOICE)  # 后者只有等选过的那本回来的（:func:`awaits_chosen`）
    seen = {}
    frappe.db.commit()  # 前面排上的、改过的先落库：下面撞锁回滚时不连带丢掉
    for found in frappe.get_all(doctype, filters={**waiting, "ledger_reason": ["in", list(reasons)]}, fields=["name", "ledger_reason", "ledger_awaits_set", "ledger_needed"], order_by="modified asc", limit_page_length=0):  # bounded: 停在没有账套的 MR.ERP 单
        away = found.ledger_reason != express_contracts.NO_BOOK
        if away and not awaits_chosen(found):
            continue
        row = _row(doctype, found.name, ["company", "doc_date"])  # loop-query: 上面那几张；账套按公司与日期只看一次
        key = (row.company, str(row.doc_date or "")[:10]) if row else None
        if key and key not in seen:
            seen[key] = catalog.pick(row.company, key[1]) if handles(row.company) else None  # loop-query: 同公司同日期只看一次
        now_set = seen.get(key) if key else None
        # 等选过的那本的：只在那本（或人刚改选的那本）在了才写，绝不写剩下的那本（D-213）
        if not now_set or (express_choices.returned(now_set, found.ledger_needed) is not True if away else now_set["reason"] == express_contracts.NO_BOOK):  # loop-query: 只有等选过的那本的
            continue
        try:
            now = _row(doctype, found.name, [*waiting, "ledger_reason", "ledger_needed"], for_update=True)  # loop-query: 账套刚补上的那几张
            if now and all(now[field] == value for field, value in waiting.items()) and (awaits_chosen(now) if away else now.ledger_reason == express_contracts.NO_BOOK):
                _set(doctype, found.name, {"ledger_state": express_contracts.QUEUED, "ledger_reason": "", "ledger_needed": None})  # loop-query: 同上，账套刚补上的那几张
                dispatch(doctype, found.name)
            frappe.db.commit()
        except Exception as error:
            if not (conflicts.is_busy(error) or conflicts.is_conflict(error)):
                raise
            frappe.db.rollback()
            frappe.clear_messages()


def _look_again_later(doctype):
    """结果不明、到点该自己去找一次的排上（:func:`look_again`）；只看刚不明的那一小时。"""
    from pearnly_core.mrerp.push import recheck
    from pearnly_core.transaction import queue

    for row in frappe.get_all(doctype, filters={"ledger_target": contracts.LEDGER_MRERP, "ledger_state": express_contracts.HELD,  # bounded: 一小时内导入过的不明单
                                                 "ledger_reason": ["like", contracts.UNKNOWN + "%"],
                                                 "ledger_sent_at": [">", now_datetime() - timedelta(seconds=recheck.WINDOW + JOB_TIMEOUT_SECONDS)]},
                              fields=["name"], limit_page_length=0):
        if recheck.due(recheck.key(frappe.local.site, doctype, row.name)):
            queue.enqueue_once("pearnly_erp_portal.express.push.mrerp_look_again", queue="short", job_id=f"erp-mrerp-look::{doctype}::{row.name}",
                               enqueue_after_commit=True, timeout=JOB_TIMEOUT_SECONDS, doctype=doctype, name=row.name)


def _interrupted(doctype, name, stale):
    """巡检把进程死掉的「正在导入」转成结果不明：加锁按现值再核一次仍是超时的那次领取才改（④，11-28）。普通读列出之后导入刚
    记成「已写入」、或这张已被重新领走的，按旧值改会把真结论盖成「结果不明」。"""
    row = _row(doctype, name, ["status", "ledger_target", "ledger_state", "ledger_reason", "ledger_sent_at"], for_update=True)
    if not row or row.status != "submitted" or row.ledger_target != contracts.LEDGER_MRERP \
            or row.ledger_state != express_contracts.QUEUED or row.ledger_reason != contracts.IMPORTING \
            or not row.ledger_sent_at or frappe.utils.get_datetime(row.ledger_sent_at) >= stale:
        return False
    _set(doctype, name, {"ledger_state": express_contracts.HELD, "ledger_reason": f"{contracts.UNKNOWN}: ERR_IMPORT_INTERRUPTED"})
    from pearnly_core.mrerp.push import recheck

    recheck.restart(recheck.key(frappe.local.site, doctype, name))
    return True


__all__ = ["DIRECTIONS", "INVOICES", "STOCK", "answer", "can_take_back", "dispatch", "handles", "left_behind", "let_go", "new_units_of", "picked", "picked_for", "poll", "prepare", "queue", "release_kick", "requeue_answered", "run", "send", "send_answered", "take_back", "units_of"]
