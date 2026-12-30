"""流程用例：电脑写单时以「单位要人选」停下（``UNIT_CHOICE``，用户 12-22），人在单据上选一次单位，原单再交就带上单位码。

造数据照 `erp_cc_blocked_answered_once`（临时账套资料 + 真提交 + 写账件转人工带原因码，不经页面）。三张单各走一遍：直写采购单、代录采购单、
入库单。交的时候账套资料里还没有单位表（判不出、不问，照旧交电脑）；电脑停下后资料里有了单位表：
票面单位用 Express 放不下的字（泰文代码页没有）：放得下的 12-30 起连单位一起建，不用选。
- 单据上这张单要选的只有单位、选项是整张单位表；开始前确认卡片（待处理、代录补问同一份）同样问它；
- 存下答案 → 旧写账件撤掉、重新排一件（代录那张由人再交代录，这里核它不再问），载荷带选的单位码（入库单放在行上 ``unit``）。
用完还原账套资料、作废单、删答案。只用 new 数据集（接了 Express）。
"""
from __future__ import annotations

import uuid

from erp_lib import void_documents

TITLE = "ERP：电脑以「单位要人选」停下的采购单 / 入库单，在单据上选一次单位，原单再交带上单位码（12-22）"
USER = "admin@erp.regression"
REASON = "[UNIT_CHOICE] the unit of line 1 needs a choice"


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    company = manifest["company"]
    warehouse = manifest["warehouses"][0]["name"]
    lab.keep_fields(manifest["site"], "ERP Company", company, ["express_sync_state"])
    return lab.python(manifest["site"], f"""
import os
from pearnly_core.assistant import sessions
from pearnly_core.cc_desktop import jobs
from pearnly_erp_portal.express import book_match, api, choices, facts, operator, precheck, push, stock_entry, target
from pearnly_erp_portal.inventory import documents
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.products import service as products
from pearnly_erp_portal.purchasing import entry, suppliers
frappe.set_user({USER!r})
company, warehouse = {company!r}, {warehouse!r}
companies.set_active_company(company)
key = target.pick(push._company(company), frappe.utils.nowdate())["book"]["key"]
path = facts._path(key)
backup = path + ".flow-{tag}"
if os.path.exists(path):
    os.replace(path, backup)
def read(**more):
    facts.save(key, {{"version": 2, "customers": [], "departments": [],
        "products": [{{"code": "OTHER-{tag}", "name": "สินค้าอื่น {tag}", "kind": "stock"}}],
        "suppliers": [{{"code": "SUP-U-{tag}", "name": "ผู้ขาย U {tag}", "tax_id": "0105561116001", "branch": "00000"}}],
        "facts": {{"accounts": [{{"code": code, "name": code, "type": code[0]}} for code in (
                      "11-01-01-00", "11-02-01-00", "11-04-01-00", "41-01-00-00", "11-03-01-00", "21-04-01-00",
                      "51-03-00-00", "51-05-00-00", "21-01-01-00", "11-06-01-00")],
                  "mapping": {{"revenue_acc": "41-01-00-00", "ar_acc": "11-03-01-00", "vat_output_acc": "21-04-01-00",
                              "fallback_acc": "51-03-00-00", "ap_acc": "21-01-01-00", "vat_input_acc": "11-06-01-00"}},
                  "catalog": {{"isacc_candidates": [{{"code": "DM", "desc": "วัตถุดิบ", "inv_acc": "11-04-01-00", "fit": True, "used_by": 1}}],
                              "fingerprint": {{"stock_master_count": 1}}}}}}, **more}})
read()
supplier = suppliers.create_supplier(supplier_name="ผู้ขาย U {tag}", tax_id="0105561116001")["name"]
item = products.create_product(product_name="U Item {tag}", unit="箱", unit_price=500, default_cost=500)["name"]
books = [choices._name(company, "account", stock_entry.account_subject(code), book_match.answer_key(company)) for code in ("JU", "PI")]
had = [name for name in books if frappe.db.exists(choices.CHOICE, name)]
for code in ("JU", "PI"):
    if choices._name(company, "account", stock_entry.account_subject(code), book_match.answer_key(company)) not in had:
        choices.remember(company, "account", stock_entry.account_subject(code), "51-05-00-00", book=book_match.answer_key(company))
frappe.db.commit()
task = sessions.create(project=company, period=frappe.utils.nowdate()[:7], mode="operator")["task"]
frappe.db.commit()
out = {{"company": company, "path": path, "backup": backup, "tag": "{tag}", "item": item, "drop": [n for n in books if n not in had], "docs": {{}}}}
def units(job):
    items = json.loads(frappe.db.get_value(jobs.JOB, job, "payload") or "{{}}").get("items") or [] if job else []
    return [[row.get("unit"), row.get("unit_code")] for row in items]
def purchase(suffix):
    return entry.post({{"company": company, "supplier": supplier, "doc_date": frappe.utils.nowdate(), "currency": "THB", "fx_rate": 1,
        "has_vat": 1, "price_mode": "exclusive", "doc_kind": "purchase_invoice", "update_stock": 1, "doc_no": "U-{tag}-" + suffix,
        "warehouse": warehouse, "lines": [{{"product": item, "item_type": "goods", "description": "U Item {tag}", "qty": 2,
        "unit": "箱", "unit_price": 500, "vat_rate": 7, "warehouse": warehouse, "location": ""}}]}}, request_id="flow-u-{tag}-" + suffix)["name"]
def stock():
    return documents.create_entry(direction="in", posting_date=frappe.utils.nowdate(), warehouse=warehouse, submit=True,
        lines=[{{"product": item, "qty": 2, "unit": "箱", "unit_cost": 5}}])["name"]
for label, doctype, make, run in (("direct", push.PURCHASE, lambda: purchase("D"), None), ("operator", push.PURCHASE, lambda: purchase("O"), task),
                                  ("stock", push.STOCK, stock, None)):
    read()   # 交的时候没有单位表
    name = make(); frappe.db.commit()
    for asked in precheck.collect_document(doctype, name)["items"]:
        if asked["kind"] == "item":
            choices.remember(company, "item", asked["subject"], "__new__", book=book_match.answer_key(company))
    frappe.db.commit()
    push.send(doctype, name, **({{"operator": {{"id": "flow-{tag}", "index": 1, "total": 1, "task": run}}}} if run else {{}})); frappe.db.commit()
    job = frappe.db.get_value(doctype, name, "ledger_job")
    row = {{"doctype": doctype, "doc": name, "job": job, "reason": frappe.db.get_value(doctype, name, "ledger_reason"), "sent": units(job)}}
    out["docs"][label] = row
    if not job:
        continue
    frappe.db.set_value(jobs.JOB, job, {{"status": "manual", "reason": {REASON!r}}})
    push.job_changed({{"source_doctype": doctype, "source_name": name, "status": "manual", "job": job, "reason": {REASON!r}}})
    frappe.db.commit(); frappe.db.rollback()
    read(units=[{{"code": "ชน", "name": "ชิ้น"}}, {{"code": "กล", "name": "กล่อง"}}])
    view = api._view(doctype, api._document(doctype, name))
    row["asked"] = [[q["kind"], [o["code"] for o in q["options"]]] for q in view["needed"]]
    row["card"] = [q["kind"] for q in precheck.collect_document(doctype, name)["items"]]
    picked = lambda asked: [{{"kind": q["kind"], "subject": q["subject"], "value": "กล" if "กล" in [o["code"] for o in q["options"]] else "factor:3"}} for q in asked]
    for _round in range(2):   # 先选单位，再填「1 箱 = 几กล่อง」（票面数不照写，用户 12-30）
        if not view["needed"]:
            break
        if run:
            precheck.save_answers(company, doctype, name, picked(view["needed"]))
        else:
            api.answer(doctype, name, json.dumps(picked(view["needed"])))
        frappe.db.commit()
        view = api._view(doctype, api._document(doctype, name))
    now = frappe.db.get_value(doctype, name, "ledger_job")
    row["again"] = [now != job, units(now)]
    row["left"] = [q["kind"] for q in precheck.collect_document(doctype, name)["items"]]
    ready = push.prepare_only(doctype, name)
    row["ready"] = [[i.get("unit"), i.get("unit_code"), i.get("factor"), i.get("qty")] for i in (ready.get("payload") or {{}}).get("items") or []]
    choices_left = frappe.get_all(choices.CHOICE, filters={{"company": company, "kind": ["in", ["unit", "item"]], "subject": ["like", "%"]}}, fields=["name", "kind", "subject"])
    for kept in choices_left:   # 下一张从头问
        if "{tag}" in kept.subject or item in kept.subject:
            frappe.delete_doc(choices.CHOICE, kept.name, ignore_permissions=True, force=True)
    frappe.db.commit()
print(json.dumps(out, default=str))
""")


def steps(params, camera_code=None):
    return []  # 单据上那个弹窗与提交前同一份排法，页面由 erp.purchase.new-item-unit 覆盖


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    cases = []
    for label, chosen in (("direct", ["กล", "กล", None, "6"]), ("operator", ["กล", "กล", None, "6"]), ("stock", ["กล", None, None, "6"])):
        row = (params.get("docs") or {}).get(label) or {}
        cases += [
            {"case": f"{label}：没有单位表时照旧交电脑，不带单位码", "seen": row, "ok": bool(row.get("job")) and [unit[1] for unit in row.get("sent") or [["", "-"]]] == [None]},
            {"case": f"{label}：停下后先选单位、选项是整张单位表；确认卡片连换算一起问", "seen": [row.get("asked"), row.get("card")],
             "ok": row.get("asked") == [["unit", ["ชน", "กล"]]] and row.get("card") == ["unit", "unit"]},
            {"case": f"{label}：选了 กล่อง、填 1 箱 = 3 กล่อง 后不再问，2 箱写成 6 กล่อง", "seen": [row.get("again"), row.get("left"), row.get("ready")],
             "ok": row.get("left") == [] and row.get("ready") == [chosen] and (label == "operator" or row.get("again") == [True, [chosen[:2]]])},
        ]
    return cases


def cleanup(lab, manifest, params):
    docs = params.get("docs") or {}
    void_documents(lab, manifest["site"], [row["doc"] for row in docs.values() if row.get("doctype") == "Purchase Document"])
    stock = [row for row in docs.values() if row.get("doctype") == "ERP Stock Entry"]
    lab.python(manifest["site"], f"""
import os
from pearnly_core.cc_desktop import jobs
from pearnly_erp_portal.express import book_match, choices
from pearnly_erp_portal.inventory import documents
from pearnly_erp_portal.masters import company as companies
frappe.set_user({USER!r})
companies.set_active_company({params.get("company") or manifest["company"]!r})
for name in {[row["doc"] for row in stock]!r}:
    for job in frappe.get_all(jobs.JOB, filters={{"source_name": name, "status": ["in", ["queued", "manual"]]}}, pluck="name"):
        jobs.cancel(job, "flow cleanup")
    if frappe.db.get_value("ERP Stock Entry", name, "status") == "submitted":
        documents.void_entry(name)
path, backup = {params.get("path")!r}, {params.get("backup")!r}
if path and os.path.exists(path):
    os.remove(path)
if backup and os.path.exists(backup):
    os.replace(backup, path)
for name in {params.get("drop") or []!r}:
    frappe.db.delete(choices.CHOICE, {{"name": name}})
if frappe.db.exists("ERP Product", {params.get("item") or "-"!r}):
    frappe.db.set_value("ERP Product", {params.get("item") or "-"!r}, "is_active", 0, update_modified=False)
frappe.db.commit()
print("{{}}")
""")
