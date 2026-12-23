"""推往 MR.ERP 的票里要人定的（12-23 用户：程序无法 100% 决定的事，写入前交给人）：与 Express 同一套题、同一份判据
（`pearnly_core.express_rules.push.choices`），原来推 MR.ERP 一道都不问——没读到买方的税票归「采购费用」，没读到客户的税票改成现销。

- ``vat``：采购税额抵不抵（小票 / 简易税票按供应商记；完整税票没读到买方、票种认不出的只管这一张）；
- ``party``：销售票没读到客户（只管这一张）。MR.ERP 没有把客户表报给 Cowork：可选的是推往这份账套的票上出现过的客户，加现金客户；
  不在里面的打客户名称（``typed``），按名称建客户；
- ``payment``：上传前没选过现金 / 赊账、票面也没写明的（同 `choices.resolve`；销售收据按现销不问），按对方记住。

题由 `push.application.service.choices_view` 交给各入口（网页、LINE、CC、文件夹任务、待处理），答案记在这份账套的选择里，
推送准备（`service.mrerp_basis`）按答案改票面字段后照旧分流。只读库；调用方已核过这条连接的推送权限。
"""
from __future__ import annotations

import hashlib

import frappe

from pearnly_core.express_rules.push import choices as rules, question_context
from pearnly_core.express_rules.push.payment import payment_contradicts, payment_verdict, payment_written, sale_payment_unclear
from pearnly_core.express_rules.contracts.push import clean_tax_id
from pearnly_core.tax_documents import rules as tax_rules
from pearnly_core.write_precheck import preselect
from pearnly_cowork.push import choices as store

CUSTOMERS_MAX = 2000
NAMED = "name:"  # 按名称认的客户（没有税号，或人打的名称）：选项编码 = 前缀 + 名称
NAME_MAX = 130  # 加前缀后放得进选择记忆的值（140）
KINDS = ("vat", "party", "payment")
VALUES = {"vat": rules.VAT_VALUES, "payment": rules.PAYMENT_VALUES}


def customers(workspace, connection, account_set) -> list:
    """推往这份账套的票上出现过的客户（有 13 位税号的按税号、取最近的名称；没有的按名称），最后是现金客户。"""
    rows = frappe.db.sql("""SELECT buyer_tax AS code, buyer_name AS name FROM `tabCowork OCR History`
        WHERE workspace=%s AND push_connection=%s AND push_account_set=%s AND COALESCE(buyer_name, '')!=''
        ORDER BY creation DESC LIMIT %s""", (workspace, connection, account_set, CUSTOMERS_MAX), as_dict=True)
    own = _own(workspace, connection, account_set)
    found = {}
    for row in rows:
        name = str(row.name or "").strip().splitlines()[0].strip() if str(row.name or "").strip() else ""
        code = str(row.code or "")
        if not name or code == own or tax_rules.printed_cash_buyer(name) or not tax_rules.has_buyer_identity(None, name):
            continue
        found.setdefault(code if len(code) == 13 else NAMED + rules.norm_name(name), (code if len(code) == 13 else NAMED + name[:NAME_MAX], name))
    return [{"code": code, "name": name} for code, name in sorted(found.values(), key=lambda pair: pair[1])] + \
        [{"code": rules.WALK_IN_CODE, "name": rules.WALK_IN_CODE}]


def _own(workspace, connection, account_set) -> str:
    from pearnly_cowork.access import own_company

    return own_company.tax(workspace, connection=connection, account_set=account_set)


def view(doc, fields, direction, connection, account_set, *, fixed=None, original="", again=False) -> dict:
    """→ ``{"needed": [题], "applied": {类: 值}}``。``fields`` 是主页字段（带 ``ticket_key``）；``fixed`` 是任务默认，只管小票的税额与付款。
    ``again``：不看记住的，这张票会问的题全列（核答案用：别处刚答过的也能再答）。"""
    remembered, fixed = {} if again else store.remembered(connection, account_set), fixed or {}
    needed, applied = [], {}

    def settle(kind, subject, question, default=""):
        value = str((remembered.get(kind) or {}).get(subject) or default or "").strip()
        if value:
            applied[kind] = value
        else:
            needed.append({"kind": kind, "subject": subject, "current": "", **question})

    if direction == "purchase":
        subject = rules.vat_subject(fields)
        manual = str(fields.get("posting_item_type_manual") or "").strip()
        if subject and not manual:
            undecided = rules.claim_undecided(fields)
            settle("vat", subject, {"label": str(fields.get("seller_name") or ""), "options": [{"code": code} for code in rules.VAT_VALUES],
                                    **({"undecided": undecided} if undecided else {})}, "" if undecided else fixed.get("vat"))
        if str(fields.get("posting_payment_manual") or "").strip() not in rules.PAYMENT_VALUES and not payment_written(fields):
            settle("payment", rules.supplier_subject("purchase", fields.get("seller_tax"), fields.get("seller_name")),
                   {"label": str(fields.get("seller_name") or ""), "options": [{"code": code} for code in rules.PAYMENT_VALUES]}, fixed.get("payment"))
    elif direction == "sales":
        missing = rules.customer_missing(fields)
        if missing:
            settle("party", rules.party_document_subject(fields, "sales"),
                   {"label": "", "missing": True, "typed": True, "options": customers(doc.workspace, connection, account_set)})
        manual = str(fields.get("posting_payment_manual") or "").strip()
        receipt = str(fields.get("document_type") or "") != "tax_invoice"
        if manual not in rules.PAYMENT_VALUES and not payment_written(fields) and (
                sale_payment_unclear(fields) or payment_contradicts(fields) or (missing and receipt)):
            subject = rules.party_document_subject(fields, "sales") if missing else \
                rules.supplier_subject("sales", fields.get("buyer_tax"), fields.get("buyer_name"))
            settle("payment", subject, {"label": str(fields.get("buyer_name") or ""),
                                        "options": [{"code": code} for code in rules.PAYMENT_VALUES]}, fixed.get("payment"))
    for item in needed:
        value, source, note = preselect.propose(item, fields=fields, direction=direction)
        if value:
            item["preselect"] = {"value": value, "source": source, "note": note}
    return {"needed": question_context.with_context(needed, fields, direction, original), "applied": applied}


def save(doc, fields, direction, connection, account_set, items) -> int:
    """记下作答：只收这张票会问的那几题（别处已答过的可以再答）、值在选项里的，客户题也收打的名称；别的整批拒。"""
    asked = {(item["kind"], item["subject"]): item for item in view(doc, fields, direction, connection, account_set, again=True)["needed"]}
    chosen = []
    for item in items:
        found = asked.get((item.get("kind"), str(item.get("subject") or ""))) if isinstance(item, dict) else None
        value = str(item.get("value") or "").strip() if isinstance(item, dict) else ""
        option = next((row for row in (found or {}).get("options") or () if row["code"] == value), None)
        if option is None and found and found.get("typed"):
            option = typed_customer(value)
        if option is None:
            frappe.throw(frappe._("cowork.choice.invalid"))
        chosen.append((found["kind"], found["subject"], option["code"], option.get("name") or found.get("label") or ""))
    return sum(int(store.record(connection, account_set, *answer)) for answer in chosen)  # loop-query: 一张票最多三题（抵扣、客户、付款）


def typed_customer(text):
    """人打的客户 → 选项 ``{code, name}``：13 位税号按税号，其余按名称；不是个名称的回 None。"""
    name = " ".join(str(text or "").removeprefix(NAMED).split())[:NAME_MAX]
    if clean_tax_id(name):
        return {"code": clean_tax_id(name), "name": name}
    if not tax_rules.has_buyer_identity(None, name) or tax_rules.printed_cash_buyer(name):
        return None
    return {"code": NAMED + name, "name": name}


def apply(fields, applied, connection, account_set, *, subject_of) -> dict:
    """答案写进要推的那份票面字段（副本，票本身不改）：抵 / 记费用 = 货品 / 费用，付款 = 人定的现 / 赊，客户 = 买方。
    ``subject_of``：出题用的那份票面（带这张票的记录名，单张答案的键按它算）。"""
    out = dict(fields)
    if applied.get("vat"):
        out["posting_item_type_manual"] = "goods" if applied["vat"] == "claim" else "expense"
    if applied.get("payment"):
        out["posting_payment_manual"] = applied["payment"]
    if applied.get("party"):
        out["customer_picked"] = True  # 人选的：选了现金客户也不再改成现销（`mrerp.push.routing`）
        if applied["party"] != rules.WALK_IN_CODE:
            label = store.label(connection, account_set, "party", rules.party_document_subject(subject_of, "sales"))
            named = applied["party"].startswith(NAMED)
            out.update(buyer_tax="" if named else applied["party"], buyer_name=label or applied["party"].removeprefix(NAMED))
    return out


def named_customer(fields) -> str:
    """有名称、没税号、又没收款（或人选定）的客户 → 按名称算的客户记录号（MR.ERP 按「C + 记录号」自建，同名同码）；其余回空串。
    原来这类票改成现销、挂「เงินสด」，哪怕票面写明赊 30 天（12-23）。"""
    name = str(fields.get("buyer_name") or "").strip()
    if clean_tax_id(fields.get("buyer_tax")) or tax_rules.printed_cash_buyer(name) \
            or not tax_rules.has_buyer_identity(None, name) or (payment_verdict(fields, direction="sales")[0] is True and not fields.get("customer_picked")):
        return ""
    return "N" + hashlib.sha256(rules.norm_name(name).encode("utf-8")).hexdigest()[:12].upper()
