"""ERP 单据写进账本时要人拿主意的项，每家公司每本账套选一次、记住复用（用户 10-23：要人拿主意的单在 ERP 里处理）。

**每条答案都属于某一本账套**（用户 12-29）：在哪本里答的只在那本里用，换一本重新问，同 Cowork 的「连接 + 账套」。读、写都必须说是哪一本
（``book``，账套键；没接账本、还没定写哪本的是空串），漏了直接报错。只有「这一年用哪本」（:data:`ACCOUNT_SET`）不带：它的值就是账套。
以前没记账套的，从头到尾只连过一本的补成那一本（补丁 v1_43），分不清的不再沿用。

哪几类、怎么判要不要问，是共用的写账规则（`pearnly_core.express_rules.push.choices.resolve`，与 Cowork 同一套）；这里只存选过的值：
``ERP Express Choice`` 按「公司 + 账套 + 哪一类 + 对象」一行（对象就是写账规则给的 ``subject``）。另加两类 ERP 自己的：

- ``account_set``：这家公司同期有两份账套时用哪一份（按公司 + 会计年度记，用户 10-17「两份同期账套按公司按年度问一次」）；
- ``stock_group``：要新建库存品时挂哪个存货科目组（账套一个库存品都没有，或已有库存品、证明不了挂得最多的组合格、合格的组两个以上，
  写账规则回 ``stock_acc_group_required``，`stock_acc_group.new_item_group`，11-19 起后一种也问）；
- ``operator_form``：代录停在定制菜单的子菜单、里面几个命令时这份账套这种单走哪一个（对象 = 「账套 | 单据种类」，值 = 菜单文字，
  `pearnly_core.express_operator.menu_choice`，评估 2026-11-05 修法 D）。它不是写账规则：不进 :func:`remembered`（写账准备的输入照旧），
  交代录时经 :func:`operator_form` 读、带进载荷 ``operator.form_choice``。

选过的值在账套里已经没有了（被删 / 改了），写账规则当没选过、重新问，不静默换别的。

写账前置判定（`express.precheck`，开始前确认卡片）要一次收齐所有要人定的项：判定时把预选值或人刚答的值临时当作选过
（:func:`assuming`，只在这次判定的调用里、不写库），写账准备才走得到后面几道。真正写入时不在这个范围里，读的只有记住的值。
"""
import contextlib
import contextvars
import hashlib
import json

import frappe

from pearnly_core.express_operator.menu_choice import KIND as OPERATOR_FORM
from pearnly_core.express_rules.push import choices as choice_rules
from pearnly_core.transaction import keyed

CHOICE = "ERP Express Choice"
# 代录中途配方外的业务选择框（CC 桌面版 1.12.23）：对象 = 框指纹（16 位十六进制），值 = 人选的按钮原文；同一本账套同一个框
# 答一次，交代录时经 :func:`operator_dialogs` 带进载荷 ``operator.dialog_answers``。同 ``operator_form`` 不是写账规则，不进 :func:`remembered`。
OPERATOR_DIALOG = "operator_dialog"
OPERATOR_DIALOGS_MAX = 50
ACCOUNT_SET = "account_set"
# 这家这个会计年度最近一次写成的是哪本（D-309，01-02）：不是人选的，只在没选过时用来认出「剩下的那本」（`target.remembered`）。
# 每家每年一行，写进别的那本就改这一行；由 `target.wrote` 记
WRITTEN_BOOK = "written_book"
PARTY = "party"
STOCK_GROUP = "stock_group"


_ASSUMED = contextvars.ContextVar("erp_express_assumed", default=None)


@contextlib.contextmanager
def assuming(company, values):
    """这个范围里把 ``values``（``{kind: {subject: value}}``）当作这家公司选过的（判定专用，不写库）。"""
    token = _ASSUMED.set((company, values or {}))
    try:
        yield
    finally:
        _ASSUMED.reset(token)


def judging() -> bool:
    """此刻在写账前置判定里（:func:`assuming`）：判定才出「有人在场才问」的题，真正写入不因它们停下（12-22）。"""
    return _ASSUMED.get() is not None


def assumed(company, kind, subject) -> str:
    """判定范围里临时当作选过的值；不在范围里、不是这家公司回空。"""
    found = _ASSUMED.get()
    if not found or found[0] != company:
        return ""
    return str((found[1].get(kind) or {}).get(subject) or "")


def _name(company, kind, subject, book=""):
    return "EXC-" + hashlib.sha256("\0".join([company, kind, subject, *([book] if book else ())]).encode("utf-8")).hexdigest()[:24]


def scope(kind, book) -> str:
    """这一类的答案记在哪一本名下：``book`` 是账套键，没接账本、还没定写哪本的是空串；「用哪本」本身不分。没说是哪一本的不认（12-29）。"""
    if kind in (ACCOUNT_SET, WRITTEN_BOOK):
        return ""
    if book is None:
        raise TypeError(f"an answer ({kind}) belongs to one account set: pass its key")
    return str(book)[:140]


def _of(company, kind, book) -> dict:
    """只取这一本名下的（库里没有账套的可能是 NULL）。"""
    where = scope(kind, book)
    return {"company": company, "kind": kind, "book": where or ["is", "not set"]}


def remembered(company, book) -> dict:
    """``{kind: {subject: value}}``：这家公司在这一本里选过的（代录子菜单 ``operator_form`` 不在内：不是写账规则）。"""
    found, elsewhere = {}, None
    for row in frappe.get_all(CHOICE, filters={**_of(company, "", book), "kind": ["not in", [OPERATOR_FORM, OPERATOR_DIALOG, ACCOUNT_SET, WRITTEN_BOOK]]},
                              fields=["kind", "subject", "value", "ledger", "modified"], limit_page_length=0):
        if row.kind == PARTY and not book:
            elsewhere = elsewhere or _other_ledger(company)  # loop-query: 有对方档答案时读一次公司行
            if elsewhere(row):
                continue
        found.setdefault(row.kind, {})[row.subject or ""] = row.value or ""
    current = _ASSUMED.get()
    if current and current[0] == company:
        for kind, values in current[1].items():
            found.setdefault(kind, {}).update({subject: value for subject, value in values.items() if value})
    return found


def labels_of(company, kind, subjects, book) -> dict:
    """存着的这几项记下时的名称 ``{(kind, subject): 名称}``；判定范围里临时当作选过的不在里面。"""
    wanted = sorted({str(subject) for subject in subjects or () if subject and not assumed(company, kind, subject)})
    rows = frappe.get_all(CHOICE, filters={**_of(company, kind, book), "subject": ["in", wanted]}, fields=["subject", "label"],
                          limit_page_length=len(wanted)) if wanted else []
    return {(kind, row.subject): row.label or "" for row in rows}


def ledger_kind(row) -> str:
    """公司此刻接的账本：``express`` / ``mrerp``，都没接（断开着）回空串。一家公司每种账本只会是它自己那一家：MR.ERP 只能选自己的账套
    （`mrerp.catalog._own_sets`，D-143），Express 按税号认、同步过就不能改到别家（`locks._guard_identity`，D-152），所以种类就够分清。"""
    return "express" if row and row.get("express_enabled") else "mrerp" if row and row.get("mrerp_enabled") else ""


def company_ledger(company):
    """公司接账本的那几栏（:func:`ledger_kind` 读的）。"""
    return frappe.db.get_value("ERP Company", company, ["express_enabled", "express_linked_at", "mrerp_enabled", "mrerp_linked_at",
                                                        "mrerp_connection"], as_dict=True) if company else None


def _other_ledger(company):
    """没记账套的那几条（选账套本身、没定哪本时答的）用。回判断函数：这一条答案是不是换账本以前答的——答的是另一本账的编码，或「那本账里没有这一家」，换账本之后不算（12-27 D-139：选过的
    按公司记、不分账本）。按答的时候接的是哪种账本（``ledger``）比，断开再连同一本账的照旧算数（12-28 D-147，原来按接上的时刻比）。
    没记下账本的（断开着时答的、迁移时分不出的）仍按时刻：接过 MR.ERP 的公司，早于这次接上的不算。"""
    row = company_ledger(company)
    now = ledger_kind(row)
    since = (row.get("express_linked_at") if now == "express" else row.get("mrerp_linked_at")) if now and row.get("mrerp_connection") else None

    def elsewhere(answer) -> bool:
        if not now:
            return False
        if answer.get("ledger"):
            return answer["ledger"] != now
        return bool(since) and str(answer.get("modified") or "") < str(since)

    return elsewhere


def chosen(company, kind, subject, book=None) -> str:
    if kind == PARTY:
        return chosen_many(company, kind, [subject], book).get(str(subject or "")) or ""
    name = _name(company, kind, subject, scope(kind, book))
    return assumed(company, kind, subject) or frappe.db.get_value(CHOICE, name, "value") or ""


def chosen_each(company, kind, subjects, book) -> dict:
    """``{subject: value}``：同 :func:`chosen`，几个归类键一次取回（按档名取，不随这家公司记过多少条变慢）；没选过的不在里面。"""
    names = {_name(company, kind, str(subject), scope(kind, book)): str(subject) for subject in subjects or () if subject}
    rows = frappe.get_all(CHOICE, filters={"name": ["in", list(names)]}, fields=["name", "value"], order_by=None, limit_page_length=len(names)) if names else []
    found = {names[row.name]: row.value or "" for row in rows if row.name in names}
    found.update({subject: value for subject in names.values() if (value := assumed(company, kind, subject))})
    return {subject: value for subject, value in found.items() if value}


def given_anywhere(company, kind, subject) -> list:
    """这家公司在各本账套里对这一项答过的值，新答的在前。只给与写进哪本无关的取数用（`products.ticket_units.factor_of`）；要人定的题、写进账本的
    编码与科目一律只认那一本的（:func:`chosen`）。"""
    return given_anywhere_many(company, kind, [subject]).get(str(subject), [])


def given_anywhere_many(company, kind, subjects) -> dict:
    """``{subject: [值, …]}``：同 :func:`given_anywhere`，几个归类键一次取回。归类键里有品名，按原字比：库里「等于」不论泰文声调，
    会把「ตราเสื้อ」答过的换算给了「ตราเสือ」。"""
    found = {str(subject): [] for subject in subjects or () if subject}
    rows = frappe.get_all(CHOICE, filters={"company": company, "kind": kind, "subject": ["in", list(found)]}, fields=["name", "subject", "value", "modified"],  # bounded: 给定的几个键，每个键一本账套至多一条
                          order_by=None, limit_page_length=0) if found else []
    for row in sorted(rows, key=lambda one: (str(one.modified or ""), str(one.name)), reverse=True):
        if row.subject in found:
            found[row.subject].append(row.value or "")
    return found


def chosen_many(company, kind, subjects, book) -> dict:
    """``{subject: value}``：这家公司这一类、几个归类键选过的（一次取回，同 :func:`chosen`：判定范围里临时当作选过的优先）。"""
    wanted = sorted({str(subject) for subject in subjects or () if subject})
    if not wanted:
        return {}
    rows = frappe.get_all(CHOICE, filters={**_of(company, kind, book), "subject": ["in", wanted]},
                          fields=["subject", "value", "ledger", "modified"], limit_page_length=len(wanted))
    if kind == PARTY and rows and not book:
        elsewhere = _other_ledger(company)
        rows = [row for row in rows if not elsewhere(row)]
    found = {row.subject: row.value or "" for row in rows}
    for subject in wanted:
        found[subject] = assumed(company, kind, subject) or found.get(subject) or ""
    return found


def years_chosen(company) -> list:
    """这家公司各会计年度选过的账套 ``[(年度起始日, 账套键)]``（``year:`` 开头的记法，`target.year_subject`）；换过账本的，以前那种账本的不算。"""
    return _years(company, ACCOUNT_SET)


def years_written(company) -> list:
    """同 :func:`years_chosen` 的样子：这家公司各会计年度最近一次写成的是哪本（:data:`WRITTEN_BOOK`）。"""
    return _years(company, WRITTEN_BOOK)


def _years(company, kind) -> list:
    rows = frappe.get_all(CHOICE, filters={"company": company, "kind": kind, "subject": ["like", "year:%"]},  # bounded: 一家公司每个年度一行
                          fields=["subject", "value", "ledger", "modified"], limit_page_length=0)
    elsewhere = _other_ledger(company) if rows else None
    found = {row.subject: row.value for row in rows if row.value and not elsewhere(row)}
    current = _ASSUMED.get()
    if current and current[0] == company:  # 判定范围里临时当作选过的，同 :func:`chosen`
        found.update({subject: value for subject, value in (current[1].get(kind) or {}).items() if value and str(subject).startswith("year:")})
    return [(subject.partition(":")[2], value) for subject, value in found.items()]


def returned(picked, needed="") -> bool | None:
    """停着等选过的（没选过的，一直写的）那本回来的单，此刻（``picked``：`target.pick` 或 `mrerp.catalog.pick` 按单据日期选的结论）：真 = 选出的正是人为这一年选过的那本（原来那本
    回来了，或人刚改选了），写进它；假 = 选过的那条没了、或选出的不是人选过的，不能自己写；None = 还没回来。
    ``needed``：停下时存的题（JSON）。上一年度选过的那本在原位置做了年结、成了今年唯一的一本，也算回来了；没选过的、
    此刻唯一的一本正是一直写的那本（``usual``，D-309）也算。停下时就列在题里的是剩下的那本，不算。"""
    if picked["book"] is None:
        return False if picked.get("asks") == "unchosen" else None
    if picked.get("recalled"):
        return True
    left = {option.get("code") for item in json.loads(needed or "[]") for option in item.get("options") or ()}
    return bool(picked.get("last_year") or picked.get("usual")) and picked["book"]["key"] not in left


def answered(company, kind, subject, book) -> tuple:
    """库里记着的这一项 ``(值, 最后一次答的时刻)``（不含判定范围里临时当作选过的）；没答过回 ``("", None)``。同一项再答同一个值
    也刷新时刻（:func:`remember` 照存一遍）：被拦后人重答一次就算新答案（`api._unanswered`）。"""
    row = frappe.db.get_value(CHOICE, _name(company, kind, subject, scope(kind, book)), ["value", "modified"], as_dict=True)
    return (str(row.get("value") or ""), row.get("modified")) if row else ("", None)


def remember(company, kind, subject, value, label="", book=None):
    """记下一项（同一本里同一项再选就改这一行）。调用方已核过权限与值在账套里。"""
    where = scope(kind, book)
    name = _name(company, kind, subject, where)
    values = {"value": str(value or "")[:200], "label": str(label or "")[:200], "chosen_by": frappe.session.user,
              "ledger": ledger_kind(company_ledger(company))}

    def change(taken) -> bool:
        if taken or frappe.db.exists(CHOICE, name):
            doc = frappe.get_doc(CHOICE, name, for_update=True)
            doc.update(values)
            doc.save(ignore_permissions=True)
            return False
        doc = frappe.get_doc({"doctype": CHOICE, "name": name, "company": company, "kind": kind, "subject": subject,
                              "book": where, **values})
        doc.flags.name_set = True
        doc.insert(ignore_permissions=True, set_name=name)
        return True

    if not keyed.write(change):  # 两个人同一刻答同一题：后到的改成它的值，不报「已存在」（12-28）
        return
    if kind in PER_DOCUMENT:
        _prune_per_document(company, kind)
    elif kind in ("party", SLIP_VAT) and choice_rules.is_document_subject(subject):
        _prune_per_document(company, kind, PARTY_DOCUMENT_LIKE)


def under(company, kind, prefix, book, limit=500) -> list:
    """这家公司这一类、归类键以 ``prefix`` 开头的几项（按「对方 × 品名」记的费用科目：``对方键|``，12-10）。"""
    rows = frappe.get_all(CHOICE, filters={**_of(company, kind, book), "subject": ["like", f"{prefix}%"]},
                          fields=["subject"], limit_page_length=limit)
    return [row.subject for row in rows if str(row.subject or "").startswith(prefix)]  # LIKE 的 % / _ 不当通配


def locked_values(company, kind, value, book) -> dict:
    """这家公司这一类记成 ``value`` 的几项 ``{subject: value}``，加锁读出（之后按它改写，`push.written_new_party`）。"""
    rows = frappe.db.sql(f"""SELECT subject, value FROM `tab{CHOICE}` WHERE company = %s AND kind = %s AND value = %s
        AND COALESCE(book, '') = %s LIMIT 200 FOR UPDATE""", (company, kind, value, scope(kind, book)), as_dict=True)
    return {row.subject or "": row.value or "" for row in rows}


def replace(company, kind, subject, expected, value, ledger, book) -> bool:
    """这一项此刻（加锁读出）仍是 ``expected`` 才改成 ``value``（收写成回执时把记成「新建」的对方改成回执带回的码，`push.written_new_party`：
    同时来的回执、期间有人改过都不覆盖）。回改了没有。
    ``ledger``：写成的是哪种账本。回执可能在公司换了账本以后才到：只改那种账本名下的（没记账本的旧答案也算），记的也是它，不按公司此刻接的
    记——不然下一张会把旧账本的编码当成新账本里的（D-170）。"""
    name = _name(company, kind, subject, scope(kind, book))
    current = frappe.db.get_value(CHOICE, name, ["value", "ledger"], as_dict=True, for_update=True)
    if not current or str(current.value or "").strip() != str(expected) or (current.ledger or ledger) != ledger:
        return False
    frappe.db.set_value(CHOICE, name, {"value": str(value or "")[:200], "ledger": ledger})
    return True


# 只管一张单的答案（A7 明细对不上，键带票号）：存着供再准备时用；记一条新的时顺手删掉这家公司 90 天前的同类，不越积越多
# （不开定时任务；还没写的旧单到时重问一次）
PER_DOCUMENT, PER_DOCUMENT_DAYS = ("detail", "cost_basis"), 90
# 同税号几个对方档、这张票没有记号时只管这一张的对方档答案（``方向|税号|doc:票号``，12-14）：同上按天清，公司页不列
PARTY_DOCUMENT_LIKE = "%|doc:%"


SLIP_VAT = "vat"  # 小票 / 简易税票抵不抵进项（共用写账规则 `choices.resolve` 的 ``vat`` 题，按供应商记）
SLIP_CHOICE = "slip_vat_choice"  # 收单记录上记的这一张的答案（``line_choices`` 里，`integrations.intake.build_payload` 读）


def slip_subject(result, ticket="") -> str:
    """一张采购识别结果的「抵不抵」记忆键：小票按供应商（同共用写账规则 `supplier_subject`）；完整税票没读到买方、买方是别家公司、票种认不出的
    （``slip_vat.undecided``，12-23）、供应商没读到的（12-24）只管这一张，键带收单记录名 ``ticket``（同写账判定的 `party_document_subject`），没有记录名回空串。"""
    from pearnly_core.express_rules.push import choices as choice_rules

    if (result.get("slip_vat") or {}).get("undecided") or choice_rules.party_unread(result.get("supplier_tax_id"), result.get("supplier_name")):
        return choice_rules.party_document_subject(
            {"seller_name": result.get("supplier_name"), "seller_tax": result.get("supplier_tax_id"), "ticket_key": ticket},
            "purchase") if ticket else ""
    return choice_rules.supplier_subject("purchase", result.get("supplier_tax_id"), result.get("supplier_name"))


def slip_answer(company, result, ticket="", session_id="") -> str:
    """这家公司对这家供应商的小票税额（或这一张票，见 :func:`slip_subject`）选过「抵 / 记费用」：回 ``claim`` / ``expense``；
    没选过、不用问回空串。"""
    subject = slip_subject(result, ticket) if company and (result or {}).get("slip_vat") else ""
    if not subject:
        return ""
    from pearnly_erp_portal.express import book_match

    return chosen(company, SLIP_VAT, subject, book_match.answer_key(company, result.get("doc_date"), session_id))   # 这张票要写的那一本里答的


def slip_suggestion(company, result) -> str:
    """网页预选：这家供应商在这张单要写进的那本 Express 账套里，有税额的单一贯一种（CC 桌面版上报的口径串，
    `express_rules.push.input_vat`）就回那一种；读不到、没有历史、两种都有回空串（照不抵）。"""
    from pearnly_core.express_rules.push import choices as choice_rules, input_vat
    from pearnly_core.write_precheck import contracts as card
    from pearnly_core.write_precheck import preselect
    from pearnly_erp_portal.express import book_match, facts

    book = book_match.book_for(company, result.get("doc_date"))
    data = facts.load(book["key"]) if book else None
    rows = (facts.reported(data).get("reported_suppliers") or []) if data else []
    tax = choice_rules.digits(result.get("supplier_tax_id"))
    branch = result.get("supplier_branch_no") or ("00000" if result.get("supplier_branch_type") == "head_office" else "")
    same = [row for row in rows if choice_rules.digits(row.get("tax_id")) == tax and input_vat.KEY in row]
    exact = [row for row in same if choice_rules.branch5(row.get("branch")) == choice_rules.branch5(branch)]
    if not (len(exact) == 1 or (len(same) == 1 and not exact)):
        return ""
    # 同 Express 那道小票税额题、Cowork 同一个分派（`preselect.propose`，12-04）：只有按历史定下的才预选
    value, source, _note = preselect.propose({"kind": "vat", "subject": "slip", "history": (exact or same)[0].get(input_vat.KEY)})
    return value if source == card.HISTORY else ""


def _prune_per_document(company, kind, like=None) -> None:
    from frappe.utils import add_days, now_datetime

    filters = {"company": company, "kind": kind, "modified": ["<", add_days(now_datetime(), -PER_DOCUMENT_DAYS)]}
    if like:
        filters["subject"] = ["like", like]  # 对方档只清单张键，长期记住的不动
    frappe.db.delete(CHOICE, filters)


def operator_subject(book_key, doc_type) -> str:
    """代录子菜单那一类的对象：「账套 | 单据种类（大写）」（同一家公司几份账套、几种单各记各的）。"""
    return f"{str(book_key or '').strip()}|{str(doc_type or '').strip().upper()}"


def operator_form(company, book_key, doc_type) -> str:
    """这家公司这份账套这种单（``HP`` / ``RR`` …）记住的代录子菜单文字（代录载荷 ``operator.form_choice``）；没记过回空串。"""
    if not company or not str(book_key or "").strip() or not str(doc_type or "").strip():
        return ""
    return frappe.db.get_value(CHOICE, _name(company, OPERATOR_FORM, operator_subject(book_key, doc_type), scope(OPERATOR_FORM, book_key)), "value") or ""


def listing(company) -> list:
    """这家公司记住的选择，全部（公司页「记住的选择」卡，欠账 B51，同 Cowork 能看能删；12-22 去掉只列 50 条的上限）：原样的行，新改的在前；显示的写法在
    `masters.cc_service._choice_rows` 里换成人看得懂的。接着账本的公司，没记账套的（分不清是哪本的旧答案、没定哪本时答的）已不沿用，不列。"""
    rows = frappe.get_all(CHOICE, filters={"company": company, "kind": ["not in", list(PER_DOCUMENT)]},  # 只管一张单的不列（同 Cowork `of_sets`）  # bounded: 一家公司记住的选择
                          or_filters=[["subject", "not like", PARTY_DOCUMENT_LIKE], ["subject", "is", "not set"]],
                          fields=["name", "kind", "subject", "value", "label", "chosen_by", "modified", "book"],
                          order_by="modified desc, name desc", limit_page_length=0)
    linked = bool(rows) and ledger_kind(company_ledger(company))
    return [row for row in rows if row.get("book") or row.kind == ACCOUNT_SET or not linked]


def forget(company, name) -> bool:
    """删掉这家公司记住的一条（``name`` 是 :func:`listing` 给的行名；不是这家的不删）。下次遇到同一问题重新问人。"""
    if not name or frappe.db.get_value(CHOICE, name, "company") != company:
        return False
    frappe.delete_doc(CHOICE, name, ignore_permissions=True)
    return True


SEVERAL_MAX = 2000  # 一次最多看这家公司几条长期对方档记忆


def forget_several(company, config, book) -> int:
    """这份账套主档（``config``：``reported_customers`` / ``reported_suppliers``）里同税号有几个对方档的那些对方，删掉这家公司
    记过的长期对方档记忆在这一本名下的（12-14 用户：新的压住旧的，旧的直接删）：只管一张票的答案（``|doc:``）不动，单档税号不动。经
    ``frappe.delete_doc`` 删（留原生「已删除文档」记录）。主档读回落地时（`masters._land`）、写账准备遇到几个档时（`prepare`）、
    迁移补丁时调用；同一事务。回删掉几条。"""
    several = choice_rules.several_party_taxes(config)
    if not company or not any(several.values()):
        return 0
    rows = frappe.get_all(CHOICE, filters={**_of(company, PARTY, book), "subject": ["not like", PARTY_DOCUMENT_LIKE]},
                          fields=["name", "subject"], limit_page_length=SEVERAL_MAX)
    stale = [row.name for row in rows if choice_rules.stale_party_subject(row.subject, several)]
    for name in stale:
        frappe.delete_doc(CHOICE, name, ignore_permissions=True, force=True)
    return len(stale)


def operator_dialogs(company, book) -> dict:
    """这家公司在这一本里答过的代录中途选择框 ``{指纹: 按钮原文}``（最近答的 50 个），交代录时带进载荷 ``operator.dialog_answers``。"""
    if not company:
        return {}
    rows = frappe.get_all(CHOICE, filters=_of(company, OPERATOR_DIALOG, book), fields=["subject", "value"],
                          order_by="modified desc", limit_page_length=OPERATOR_DIALOGS_MAX)
    return {str(row.subject or ""): str(row.value or "") for row in rows if row.subject and row.value}
