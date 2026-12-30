"""流程用例：同一批里几张票的同一个新品名，都答「新建并入库 / 出库」也只建一件物料（D-106，12-25 真机：建出两件，结存虚增）。

造数据（只用 new 数据集，公司接了 Express）：同时收进来的几张票、每行都答了「新建」，照各入口的提交函数一张张提交：
- CC 引导确定（`intake.submit_chat`）、LINE 保存（`intake.save_card` 重判那一步 + 提交）各两张，采购、销售各一遍；
- 一张票里两行同名；两张票写的单位不同（第二张不硬记：引导卡转回出题、代录出补问卡，只问单位）；
- 收票以前就有同名的一件（人看得到还选新建）：照旧另建；同一批两张票的同一个新对方（有税号、没税号）只建一个；
- 第一张写进账本、挂上码以后，再交第二张：对到同一件，不另建。
全在站点里核（入口走的是同一个服务端函数），不点页面。用完作废单据、停用物料与对方。
"""
from __future__ import annotations

import uuid

from cc_guide_composer_lib import PIXEL
from erp_lib import void_documents

TITLE = "ERP：同一批几张票的同一个新品名都答「新建」，只建一件物料、结存对得上（12-25 D-106）"
USER = "admin@erp.regression"
TAX = "0105561000097"  # 编造


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    company = manifest["company"]
    warehouse = next(w["name"] for w in manifest["warehouses"] if w.get("company") in (None, company))
    lab.keep_fields(manifest["site"], "ERP Company", company, ["express_sync_state"])
    return lab.python(manifest["site"], f"""
import base64, hashlib, os, uuid
from pearnly_erp_portal.express import facts, guide_documents, operator, push, target
from pearnly_erp_portal.integrations import intake, line_items
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.products import service as items
frappe.set_user({USER!r})
company, warehouse, tag = {company!r}, {warehouse!r}, {tag!r}
companies.set_active_company(company)
key = target.pick(push._company(company), frappe.utils.nowdate())["book"]["key"]
path = facts._path(key)
backup = path + ".flow-" + tag
if os.path.exists(path):
    os.replace(path, backup)
facts.save(key, {{"version": 2, "customers": [], "suppliers": [], "departments": [],
    "products": [{{"code": "OTHER-" + tag, "name": "Flow other " + tag, "kind": "stock"}}],
    "facts": {{"accounts": [{{"code": code, "name": code, "type": code[0]}} for code in (
                   "11-01-01-00", "11-02-01-00", "11-04-01-00", "41-01-00-00", "11-03-01-00", "21-04-01-00",
                   "51-03-00-00", "21-01-01-00", "11-06-01-00")],
              "mapping": {{"revenue_acc": "41-01-00-00", "ar_acc": "11-03-01-00", "vat_output_acc": "21-04-01-00",
                          "fallback_acc": "51-03-00-00", "ap_acc": "21-01-01-00", "vat_input_acc": "11-06-01-00"}},
              "catalog": {{"isacc_candidates": [{{"code": "DM", "desc": "Goods", "inv_acc": "11-04-01-00", "fit": True, "used_by": 1}}],
                          "fingerprint": {{"stock_master_count": 1}}}}}}}})
frappe.db.commit()
documents, intakes, parties, out = [], [], [], {{}}

def receive(direction, rows, source=intake.SOURCE_CC, party="Flow party", tax={TAX!r}):
    # 一张收进来、每行都答了「新建」的票；rows：[(品名, 数量, 单位)]
    which = uuid.uuid4().hex[:8]
    file = frappe.get_doc({{"doctype": "File", "file_name": f"one-{{which}}.png", "is_private": 1,
                           "content": base64.b64decode({PIXEL!r})}}).insert(ignore_permissions=True)
    lines = [{{"item_type": "goods", "description": title, "qty": qty, "unit": unit, "unit_price": 50, "vat_rate": 7}} for title, qty, unit in rows]
    result = {{"doc_date": frappe.utils.nowdate(), "has_vat": 1, "vat_rate": 7, "price_mode": "exclusive", "lines": lines}}
    result.update({{"doc_kind": "purchase_invoice", "doc_no": "ONE-" + which, "supplier_name": party, "supplier_tax_id": tax}} if direction == "purchase" else
                  {{"doc_kind": "receipt", "buyer_name": party, "buyer_tax_id": tax, "party_type": "company"}})
    chosen = {{"warehouse": warehouse, "payment_decided": True,
              "lines": [{{"item_type": "goods", "product": None, "new": True, "decided": True, "negallow": "N"}} for _ in rows]}}
    name = frappe.get_doc({{"doctype": intake.DOCTYPE, "status": intake.READY, "direction": direction, "sent_by": {USER!r},
        "line_user_id": "U-one-" + which, "language": "zh", "media_type": "image", "company": company, "party": "@doc", "source": source,
        "is_paid": 0, "payment_method": "", "source_file": file.file_url, "source_file_name": file.name,
        "file_hash": hashlib.sha256(which.encode()).hexdigest(), "received_at": frappe.utils.now(),
        "line_choices": json.dumps(chosen), "result": json.dumps(result, ensure_ascii=False)}}).insert(ignore_permissions=True).name
    intakes.append(name)
    frappe.db.commit()
    return name

DOCTYPES = {{"purchase": push.PURCHASE, "sales": push.SALES}}

def submit(name):
    doc = frappe.get_doc(intake.DOCTYPE, name)
    if doc.source == "line":
        line_items.refresh(doc)   # LINE 保存先重判一次（`intake.judged`）
        frappe.db.commit()
        made = intake.submit(name, intake.build_payload(frappe.get_doc(intake.DOCTYPE, name)))
    else:
        made = intake.submit_chat(name)
    frappe.db.commit()
    documents.append([DOCTYPES[doc.direction], made["name"]])
    return made["name"]

def made_of(title):
    found = frappe.get_all("ERP Product", filters={{"product_name": title, "is_active": 1}}, pluck="name", order_by="creation asc", limit_page_length=9)
    return [[name, abs(float(frappe.db.sql("select ifnull(sum(qty_base), 0) from `tabERP Stock Movement` where product=%s", name)[0][0]))] for name in found]

def tried(call):
    try:
        return call()
    except frappe.ValidationError as error:
        frappe.db.rollback()
        frappe.clear_messages()
        return {{"error": str(error)}}

for direction in ("purchase", "sales"):
    row = out.setdefault(direction, {{}})
    for source in (intake.SOURCE_CC, "line"):
        title = f"Flow one {{direction}} {{source}} {{tag}}"
        batch = [receive(direction, [(title, 2, "กล่อง")], source), receive(direction, [(title, 3, "กล่อง")], source)]
        for name in batch:
            submit(name)
        row[source] = made_of(title)
    title = f"Flow twice {{direction}} {{tag}}"
    submit(receive(direction, [(title, 2, "กล่อง"), (title, 3, "กล่อง")]))
    row["two_lines"] = made_of(title)
    # 一张票里两行同名、单位不同：建一件，用第一行的单位；第二行停下问一次换算（用户 12-30），下一张写那个单位的照这个换算
    title = f"Flow mixed {{direction}} {{tag}}"
    first, second = receive(direction, [(title, 2, "กล่อง"), (title, 5, "แพ็ค")]), receive(direction, [(title, 4, "แพ็ค")])
    row["two_units"] = [isinstance(tried(lambda: submit(first)), str)]
    doc = frappe.get_doc(intake.DOCTYPE, first)
    line_items.refresh(doc)
    frappe.db.commit()
    asked = [q for q in operator.intake_items(company, frappe.get_doc(intake.DOCTYPE, first), json.loads(doc.result)) if q["kind"] in ("item", "unit")]
    row["two_units"].append([[q["kind"], [option["code"] for option in q["options"]]] for q in asked])
    operator.apply_intake_answers(company, first, [{{"kind": "unit", "subject": asked[0]["subject"], "value": "factor:3"}}])
    frappe.db.commit()
    for name in (first, second):
        row["two_units"].append(tried(lambda: submit(name)))
    row["two_units"].append(made_of(title))
    # 第二张从编辑页交（页面上「新建」只剩一个勾）
    title = f"Flow edit {{direction}} {{tag}}"
    first, second = receive(direction, [(title, 2, "กล่อง")], "line"), receive(direction, [(title, 3, "กล่อง")], "line")
    form = intake.build_payload(frappe.get_doc(intake.DOCTYPE, second))
    form["lines"] = [{{**line, "new_item": 1}} for line in form["lines"]]
    submit(first)
    documents.append([DOCTYPES[direction], intake.submit(second, form)["name"]])
    frappe.db.commit()
    row["edit"] = made_of(title)
    # 单位不同：第二张不硬记，引导卡标「要选」、代录停在要人选；重判后只问单位，答完记到同一件上
    title = f"Flow unit {{direction}} {{tag}}"
    first, second, third, fourth = (receive(direction, [(title, qty, unit)]) for qty, unit in ((2, "กล่อง"), (5, "แพ็ค"), (1, "แพ็ค"), (3, "แพ็ค")))
    page = intake.build_payload(frappe.get_doc(intake.DOCTYPE, fourth))
    page["lines"] = [{{**line, "new_item": 1}} for line in page["lines"]]
    ids, ctx = ["I:" + first, "I:" + second], {{"company": company, "session": ""}}
    done = guide_documents.confirm(ctx, ids, "guide:flow:1")["docs"]
    frappe.db.commit()
    documents.append([DOCTYPES[direction], done[0].get("document")])
    row["unit_held"] = [done[1].get("status"), done[1].get("reason"), [bool(r.get("choose")) for r in guide_documents.result(ctx, ids)["rows"]]]
    handed = operator._submit_intake(company, ids[1], [])
    row["unit_operator"] = handed.get("reason") if isinstance(handed, dict) else "submitted"
    doc = frappe.get_doc(intake.DOCTYPE, second)
    line_items.refresh(doc)
    frappe.db.commit()
    asked = [q for q in operator.intake_items(company, frappe.get_doc(intake.DOCTYPE, second), json.loads(doc.result)) if q["kind"] in ("item", "unit")]
    row["unit_asked"] = [q["kind"] for q in asked]
    if row["unit_asked"] == ["unit"]:
        operator.apply_intake_answers(company, second, [{{"kind": "unit", "subject": asked[0]["subject"], "value": "กล่อง"}}])
        frappe.db.commit()
        submit(second)
    # 第三张也写那个单位：答过的直接套上，不再问、不报错
    handed = operator._submit_intake(company, "I:" + third, [])
    row["unit_third"] = handed if isinstance(handed, dict) else "submitted"
    row["unit_page"] = tried(lambda: intake.submit(fourth, page)["name"])   # 编辑页早就开着的那张
    frappe.db.commit()
    documents.append([DOCTYPES[direction], row["unit_page"] if isinstance(row["unit_page"], str) else None])
    if not isinstance(handed, dict):
        documents.append([handed[0], handed[1]])
    row["unit"] = made_of(title)
    # 收票以前就有同名的一件：人看得到还选新建，照旧另建
    title = f"Flow before {{direction}} {{tag}}"
    items.create_product(product_name=title, unit="กล่อง", unit_price=1, default_cost=1)
    frappe.db.commit()
    submit(receive(direction, [(title, 2, "กล่อง")]))
    row["before"] = len(made_of(title))
    # 第一张写进账本、挂上码以后再交第二张
    title = f"Flow linked {{direction}} {{tag}}"
    first, second = receive(direction, [(title, 2, "กล่อง")]), receive(direction, [(title, 3, "กล่อง")])
    name = submit(first)
    code = "PN" + uuid.uuid4().hex[:6].upper()
    push.link_products(DOCTYPES[direction], name, company, [{{"seq": 1, "name": title, "code": code}}], [{{code}}])
    frappe.db.commit()
    submit(second)
    row["linked"] = [frappe.db.get_value("ERP Product", made[0], "express_code") == code for made in made_of(title)] + made_of(title)
    # 同一批两张票的同一个新对方
    master, field, column = ("ERP Supplier", "supplier_name", "supplier") if direction == "purchase" else ("ERP Customer", "customer_name", "customer")
    for label, tax in (("party_tax", "0" + str(uuid.uuid4().int)[:12]), ("party_name", None)):
        party = f"Flow {{label}} {{direction}} {{tag}}"
        batch = [receive(direction, [(f"Flow p{{n}} {{label}} {{direction}} {{tag}}", 1, "กล่อง")], party=party, tax=tax) for n in (1, 2)]
        got = [tried(lambda: submit(name)) for name in batch]
        found = frappe.get_all(master, filters={{field: party}}, pluck="name", limit_page_length=9)
        parties += [[master, name] for name in found]
        row[label] = [len(found), len({{frappe.db.get_value(DOCTYPES[direction], name, column) for name in got if isinstance(name, str)}}), [g for g in got if not isinstance(g, str)]]
# 采购先建、销售接着卖同一件
title = f"Flow both {{tag}}"
batch = [receive("purchase", [(title, 5, "กล่อง")]), receive("sales", [(title, 2, "กล่อง")])]
for name in batch:
    submit(name)
out["both"] = made_of(title)
print(json.dumps({{"rows": out, "company": company, "path": path, "backup": backup, "documents": documents, "intakes": intakes, "parties": parties,
                  "tag": tag}}, default=str, ensure_ascii=False))
""")


def steps(params, camera_code=None):
    return []


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    rows, out = params["rows"], []
    for where in ("purchase", "sales"):
        row = rows.get(where) or {}
        for key, label in (("cc", "CC 引导"), ("line", "LINE 保存"), ("two_lines", "一张票里两行")):
            found = row.get(key) or []
            out.append({"case": f"{where} {label}：同一个新品名都答新建，只建一件、数量 5", "seen": found, "ok": len(found) == 1 and found[0][1] == 5})
        mixed = row.get("two_units") or []
        out += [
            {"case": f"{where} 第二张从编辑页交（页面上只剩一个勾）：还是一件、数量 5", "seen": row.get("edit"),
             "ok": len(row.get("edit") or []) == 1 and row["edit"][0][1] == 5},
            {"case": f"{where} 一张票里两行同名、单位不同：停下只问第二行的换算，答 1 แพ็ค = 3 กล่อง 后建一件；另一张写แพ็ค的照这个换算，共 2 + 15 + 12", "seen": mixed,
             "ok": mixed[:2] == [False, [["unit", ["per", "factor"]]]] and all(isinstance(name, str) for name in mixed[2:4]) and [found[1] for found in mixed[4]] == [29]},
            {"case": f"{where} 第二张单位不同：不硬记，引导卡标要选、代录停在要人选，只问单位；答完还是那一件，第三张、早开着编辑页的第四张都照答过的不再问，共 11",
             "seen": [row.get(key) for key in ("unit_held", "unit_operator", "unit_asked", "unit_third", "unit_page", "unit")],
             "ok": row.get("unit_held") == ["held", "unit_undecided", [False, True]] and row.get("unit_operator") == "choice_needed:unit"
             and row.get("unit_asked") == ["unit"] and row.get("unit_third") == "submitted" and len(row.get("unit") or []) == 1
             and isinstance(row.get("unit_page"), str) and row["unit"][0][1] == 11},
            {"case": f"{where} 收票以前就有的同名件：人选新建照旧另建", "seen": row.get("before"), "ok": row.get("before") == 2},
            {"case": f"{where} 第一张写进账本挂了码再交第二张：还是那一件、数量 5", "seen": row.get("linked"),
             "ok": len(row.get("linked") or []) == 2 and row["linked"][0] is True and row["linked"][1][1] == 5},
            {"case": f"{where} 同一批两张票的同一个新对方只建一个（有税号、没税号）", "seen": [row.get("party_tax"), row.get("party_name")],
             "ok": row.get("party_tax") == [1, 1, []] and row.get("party_name") == [1, 1, []]},
        ]
    both = rows.get("both") or []
    return [*out, {"case": "采购建的那件，同一批的销售票接着用：结存 3", "seen": both, "ok": len(both) == 1 and both[0][1] == 3}]


def cleanup(lab, manifest, params):
    for doctype in ("ERP Sales Document", "Purchase Document"):
        void_documents(lab, manifest["site"], [name for kind, name in params.get("documents") or [] if kind == doctype], doctype)
    lab.python(manifest["site"], f"""
import os
from pearnly_erp_portal.integrations import intake
frappe.set_user({USER!r})
path, backup = {params.get("path")!r}, {params.get("backup")!r}
if path and os.path.exists(path):
    os.remove(path)
if backup and os.path.exists(backup):
    os.replace(backup, path)
for name in {params.get("intakes") or []!r}:
    if frappe.db.get_value(intake.DOCTYPE, name, "status") == intake.READY:
        frappe.delete_doc(intake.DOCTYPE, name, ignore_permissions=True, force=True)
if {params.get("tag")!r}:
    for name in frappe.get_all("ERP Product", filters={{"product_name": ["like", "Flow %" + {params.get("tag")!r}]}}, pluck="name", limit_page_length=200):
        frappe.db.set_value("ERP Product", name, "is_active", 0, update_modified=False)
for master, name in {params.get("parties") or []!r}:
    frappe.db.set_value(master, name, "is_active", 0, update_modified=False)
frappe.db.commit()
print("{{}}")
""")
