"""流程用例：ERP 里定好包装换算、Express 还没有的物料，按包装买 / 卖 / 入库时随单新建（12-23 D-61）。

造数据（只用 new 数据集，公司接了 Express）：账套资料带单位表（ชิ้น / กล่อง / อัน）；新物料的基本单位「อัน」、单位表 1 กล่อง = 12：
- 采购、销售各一张 2 กล่อง；一张同一物料两行（กล่อง 在前、อัน 在后）；一张入库单 2 กล่อง（每箱成本 120）；一张盘点前没有的收银不在这里；
- 基本单位账套里没有（「ก้อน」）的物料：不问，连单位一起建（用户 12-30）；
- 照写账件替 Express 建出物料与结存（电脑新建只认写账件的单位，四个单位列同码、系数 1），挂码、主档同步落一次；
- 采购、销售各一件新物料，第一张写成之前已经开了两张；
- 同一张采购单给 MR.ERP 的样子；
- 这件物料已在 Express 之后再入库一张、代录销售三张（没有销售包装、แพ็ค × 8、× 7）：交前换好，凑不成整数的停下（12-26）。
核：写账件按基本单位交（数量 24、单价跟着换、行金额不变、不带换算率），ERP 物料的基本单位与包装换算同步后还在、结存与 Express 一致；再来一张按箱的照 12 换。
1. 打开那张采购单：明细仍写 2 กล่อง。
"""
from __future__ import annotations

import json
import uuid

from erp_lib import JS, void_documents

TITLE = "ERP 定好包装换算的新物料随单新建：写进 Express 的是基本单位与换好的数量，主档同步后包装换算还在"
USER = "admin@erp.regression"
TAX = "0105561000097"  # 编造


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    company = manifest["company"]
    warehouse = next(w["name"] for w in manifest["warehouses"] if w.get("company") in (None, company))
    return lab.python(manifest["site"], f"""
import os, uuid
from decimal import Decimal
from pearnly_core.cc_desktop import jobs
from pearnly_erp_portal.express import book_match, choices, facts, masters, push, target
from pearnly_erp_portal.inventory import documents as stock_documents
from pearnly_erp_portal.masters import company as companies
from pearnly_core.express_rules.push import desktop_units, pack_lines
from pearnly_core.express_rules.push.common import PACK_LINES_VERSION
from pearnly_core.mrerp import item_units
from pearnly_erp_portal.mrerp import contracts as mrerp
from pearnly_erp_portal.products import service as items
from pearnly_erp_portal.purchasing import entry as buying, suppliers
from pearnly_erp_portal.sales import entry as selling
frappe.set_user({USER!r})
company, warehouse, tag = {company!r}, {warehouse!r}, {tag!r}
companies.set_active_company(company)
key = target.pick(push._company(company), frappe.utils.nowdate())["book"]["key"]
path = facts._path(key)
backup = path + ".flow-" + tag
if os.path.exists(path):
    os.replace(path, backup)
UNITS = [{{"code": "ชน", "name": "ชิ้น"}}, {{"code": "กล", "name": "กล่อง"}}, {{"code": "อน", "name": "อัน"}}]
data = {{"version": 2, "customers": [{{"code": "C-NP", "name": "Flow pack party", "tax_id": {TAX!r}, "branch": "00000"}}],
    "suppliers": [{{"code": "S-NP", "name": "Flow pack party", "tax_id": {TAX!r}, "branch": "00000"}}], "departments": [], "units": UNITS,
    "products": [{{"code": "NP-" + tag, "name": "Flow other " + tag, "kind": "stock", "unit": "ชน", "balance": "5", "std_cost": "1"}}],
    "facts": {{"accounts": [{{"code": c, "name": c, "type": c[0]}} for c in (
                   "11-01-01-00", "11-02-01-00", "11-04-01-00", "41-01-00-00", "11-03-01-00", "21-04-01-00",
                   "51-03-00-00", "21-01-01-00", "11-06-01-00")],
              "stock_books": {{"PI": "11-04-01-00", "JU": "11-04-01-00"}},
              "mapping": {{"revenue_acc": "41-01-00-00", "ar_acc": "11-03-01-00", "vat_output_acc": "21-04-01-00",
                          "fallback_acc": "51-03-00-00", "ap_acc": "21-01-01-00", "vat_input_acc": "11-06-01-00"}},
              "catalog": {{"isacc_candidates": [{{"code": "DM", "desc": "DM", "inv_acc": "11-04-01-00", "fit": True, "used_by": 1}}],
                         "fingerprint": {{"stock_master_count": 1}}}}}}}}
facts.save(key, data)
CREATED = 'created' in push.link_products.__code__.co_varnames  # 旧代码上跑对照时没有这个参数
documents, products, out, seq = [], [], {{}}, [0]

def item(base="อัน"):
    seq[0] += 1
    name = items.create_product(product_name=f"Flow pack {{seq[0]}} {{tag}}", unit=base, unit_price=100, default_cost=10)["name"]
    items.add_unit(name, unit_name="กล่อง", factor_to_base=12, barcode=f"NP{{seq[0]}}{{tag}}")
    products.append(name)
    return name

def post(doctype, name, *units):
    # 一张单，每行 2 个单位、每单位 1800
    label = frappe.db.get_value("ERP Product", name, "product_name")
    lines = [{{"product": name, "item_type": "goods", "description": label, "qty": 2, "unit": unit, "unit_price": 1800, "vat_rate": 7,
              "warehouse": warehouse, "location": ""}} for unit in units]
    body = {{"company": company, "doc_date": frappe.utils.nowdate(), "has_vat": 1, "price_mode": "exclusive", "is_paid": 0, "warehouse": warehouse,
            "update_stock": 1, "lines": lines, "currency": "THB", "fx_rate": 1}}
    if doctype == push.PURCHASE:
        made = buying.post({{**body, "supplier_name": "Flow pack party", "supplier_tax_id": {TAX!r}, "doc_kind": "purchase_invoice",
                            "doc_no": "NP-" + uuid.uuid4().hex[:6]}}, request_id="flow-pack-" + uuid.uuid4().hex[:10])
    else:
        made = selling.post({{**body, "buyer_name": "Flow pack party", "buyer_tax_id": {TAX!r}, "party_type": "company", "doc_kind": "receipt",
                             "vat_rate": 7}}, request_id="flow-pack-" + uuid.uuid4().hex[:10], allow_duplicate=True)
    frappe.db.commit()
    documents.append([doctype, made["name"]])
    return made["name"]

def payload(doctype, name, unit="ชน"):
    # 答完要人选的（物料：新建；单位：给的那个），交出写账件；回 (写账件, 问过的种类)
    asked = []
    for _ in range(5):
        got = push.prepare_only(doctype, name)
        if "payload" in got:
            push.send(doctype, name)
            frappe.db.commit()
            job = frappe.db.get_value(doctype, name, "ledger_job")
            return json.loads(frappe.db.get_value(jobs.JOB, job, "payload")) if job else got["payload"], asked
        if not got.get("needed"):
            return {{"stopped": got.get("hold") or got.get("failed")}}, asked
        for need in got["needed"]:
            asked.append(need["kind"])
            value = {{"item": "__new__", "unit": unit}}.get(need["kind"]) or ((need.get("options") or [{{}}])[0].get("code") or "11-04-01-00")
            choices.remember(company, need["kind"], need["subject"], value, book=book_match.answer_key(company))
        frappe.db.commit()
    return {{"stopped": "asked again"}}, asked

def lines_of(sent):
    # Express 已有的物料带换算率交、记着 base_unit，由领单的电脑换（D-45）：这里照同一个算法换好再比，说的是账上记的个数
    rows = [pack_lines.in_base(row, "อัน", row["factor"]) if "base_unit" in row and row.get("factor") else row for row in sent.get("items") or []]
    return [[row.get(field) for field in ("unit", "unit_code", "factor", "qty", "unit_price", "unit_cost", "amount")] for row in rows]

def written(doctype, name, product, sent):
    # 电脑照写账件建出来的物料与结存 → 挂码 → 主档同步落一次
    rows = sent.get("items") or []
    if not rows:
        return {{}}
    code = "PN" + uuid.uuid4().hex[:6].upper()
    known = {{row["name"]: row["code"] for row in UNITS}}
    of = lambda row: row.get("unit_code") or known.get(row.get("unit")) or row.get("unit")
    stock_unit = of(rows[0])
    qty = sum(Decimal(row["qty"]) * (1 if of(row) == stock_unit else Decimal(row.get("factor") or 1)) for row in rows)
    push.link_products(doctype, name, company, [{{"seq": n, "name": row["name"], "code": code}} for n, row in enumerate(rows, start=1)], *([{{code}}] if CREATED else []))
    data["products"].append({{"code": code, "name": rows[0]["name"], "kind": "stock", "unit": stock_unit, "sale_unit": stock_unit, "sale_factor": "1",
                             "purchase_unit": stock_unit, "purchase_factor": "1", "balance": str(qty), "std_cost": "0"}})
    facts.save(key, data)
    retire, masters._retire = masters._retire, lambda *args, **kwargs: 0  # 这家公司别的物料不在这份资料里，不停用
    try:
        masters._products(company, "Flow", data)
        again = masters._products(company, "Flow", data)
    finally:
        masters._retire = retire
    frappe.db.commit()
    doc = frappe.get_doc("ERP Product", product)
    moved = frappe.db.sql("select sum(qty_base) from `tabERP Stock Movement` where product=%s", product)[0][0]
    return {{"express": [stock_unit, f"{{qty.normalize():f}}"], "item": [doc.express_code == code, doc.base_unit, doc.unit], "erp_qty": abs(float(moved or 0)),
            "packs": [[row.unit_name, float(row.factor_to_base), bool(row.barcode)] for row in doc.units], "again": again}}

for label, doctype in (("purchase", push.PURCHASE), ("sales", push.SALES)):
    row, product = {{}}, item()
    name = post(doctype, product, "กล่อง")
    if doctype == push.PURCHASE:
        out["open"] = name
        flat = mrerp.history(push.document(doctype, name), company_name="Flow")["fields"]["items"][0]
        item_units.fit(flat, item_units.uniform("EA", flat.get("unit")), "purchase")  # 导入那一步按随单新建的物料换算（12-24 D-80 起只在这一处）
        out["mrerp"] = [flat.get("unit"), flat.get("qty"), flat.get("unit_price"), flat.get("amount")]
    sent, row["asked"] = payload(doctype, name)
    row["sent"], row["stopped"] = lines_of(sent), sent.get("stopped")
    row["after"] = written(doctype, name, product, sent)
    name = post(doctype, product, "กล่อง")
    again, row["again_asked"] = payload(doctype, name)
    row["again"] = lines_of(again)
    product = item()
    name = post(doctype, product, "กล่อง", "อัน")
    sent, _asked = payload(doctype, name)
    row["two"], row["two_after"] = lines_of(sent), written(doctype, name, product, sent)
    product = item("ก้อน")
    name = post(doctype, product, "กล่อง")
    sent, row["other_asked"] = payload(doctype, name)
    row["other"], row["other_after"] = lines_of(sent), written(doctype, name, product, sent)
    product = items.create_product(product_name=f"Flow pack blank {{label}} {{tag}}", unit_price=100, default_cost=10)["name"]
    items.add_unit(product, unit_name="กล่อง", factor_to_base=12)
    products.append(product)
    name = post(doctype, product, "กล่อง", "")
    sent, row["blank_asked"] = payload(doctype, name, "กล")
    row["blank"] = lines_of(sent)
    # 第一张写成之前已经用同一件新物料开了两张（12-24 D-71）：写成那一刻就挂上码（同步认领之前看），同步后只有这一件
    product = item()
    name, later = post(doctype, product, "กล่อง"), post(doctype, product, "กล่อง")
    linked, sync = [], masters._products
    masters._products = lambda *args, **kwargs: (linked.append(frappe.db.get_value("ERP Product", product, "express_code")), sync(*args, **kwargs))[1]
    try:
        after = written(doctype, name, product, payload(doctype, name)[0])
    finally:
        masters._products = sync
    same = frappe.get_all("ERP Product", filters={{"product_name": frappe.db.get_value("ERP Product", product, "product_name"), "is_active": 1}}, pluck="name", limit_page_length=5)
    row["several"] = {{"linked": bool(linked and linked[0]), "item": after.get("item"), "same_name": len(same), "later_asked": payload(doctype, later)[1]}}
    out[label] = row

product = item()
entry = stock_documents.create_entry(direction="in", posting_date=frappe.utils.nowdate(), warehouse=warehouse, submit=True,
    lines=[{{"product": product, "qty": 2, "unit": "กล่อง", "unit_cost": 120}}])["name"]
documents.append([push.STOCK, entry])
sent, asked = payload(push.STOCK, entry)
out["entry"] = {{"asked": asked, "sent": lines_of(sent), "stopped": sent.get("stopped"), "after": written(push.STOCK, entry, product, sent)}}
# 这件物料已在 Express，包装还是 ERP 自己定的：入库、销售（直写、代录）都换好了再交（12-26）
again = stock_documents.create_entry(direction="in", posting_date=frappe.utils.nowdate(), warehouse=warehouse, submit=True,
    lines=[{{"product": product, "qty": 2, "unit": "กล่อง", "unit_cost": 120}}])["name"]
documents.append([push.STOCK, again])
out["entry_again"] = lines_of(desktop_units.for_desktop(payload(push.STOCK, again)[0], PACK_LINES_VERSION - 1))  # 旧版电脑领到的
from unittest import mock

def operated(units):
    # 真走 `push.send` 的代录那一支；对话与钉电脑不在这条里核，换成放行
    name = post(push.SALES, product, *units)
    with mock.patch.object(push, "_conversation_lost", return_value=""), mock.patch.object(push.jobs, "pin", return_value=""), \
            mock.patch.object(push.conversation, "for_task", side_effect=lambda task: __import__("contextlib").nullcontext()):
        done = push.send(push.SALES, name, operator={{"id": "flow-" + tag, "index": 1, "total": 1, "start_at": 0}})
    frappe.db.commit()
    job = frappe.db.get_value(push.SALES, name, "ledger_job")
    sent = json.loads(frappe.db.get_value(jobs.JOB, job, "payload")) if job else {{}}
    return {{"mode": sent.get("entry_mode"), "sent": lines_of(sent), "state": frappe.db.get_value(push.SALES, name, "ledger_state"), "reason": done.get("reason")}}

out["operator"] = operated(["กล่อง"])
def boxed(factor):
    # Express 主档给这件物料定了销售单位：单位框会带出 แพ็ค × factor
    known = facts.load(key)
    known["units"] = [*UNITS, {{"code": "พค", "name": "แพ็ค"}}]
    for row in known["products"]:
        if row["code"] == frappe.db.get_value("ERP Product", product, "express_code"):
            row.update(sale_unit="พค", sale_factor=factor)
    facts.save(key, known)

boxed("8")
out["operator_pack"] = operated(["กล่อง"])
boxed("7")
out["operator_stopped"] = operated(["อัน"])
print(json.dumps({{"company": company, "path": path, "backup": backup, "documents": documents, "products": products, "rows": out}},
                 default=str, ensure_ascii=False))
""")


def cleanup(lab, manifest, params):
    for doctype in ("ERP Sales Document", "Purchase Document"):
        void_documents(lab, manifest["site"], [name for kind, name in params.get("documents") or [] if kind == doctype], doctype)
    lab.python(manifest["site"], f"""
import os
from pearnly_erp_portal.express import book_match, choices
from pearnly_erp_portal.inventory import documents as stock_documents
frappe.set_user({USER!r})
for name in {[name for kind, name in params.get("documents") or [] if kind == "ERP Stock Entry"]!r}:
    stock_documents.void_entry(name)
path, backup = {params.get("path")!r}, {params.get("backup")!r}
if backup and os.path.exists(backup):
    os.replace(backup, path)
elif path and os.path.exists(path):
    os.remove(path)  # 原来没有资料：不留下这份编造的
for row in frappe.get_all(choices.CHOICE, filters={{"company": {params.get("company")!r}}}, fields=["name", "subject"], limit_page_length=0):
    if {TAX!r} in (row.subject or "") or any(name in (row.subject or "") for name in {params.get("products") or []!r}):
        frappe.delete_doc(choices.CHOICE, row.name, ignore_permissions=True, force=True)
for name in {params.get("products") or []!r}:
    frappe.db.set_value("ERP Product", name, "is_active", 0, update_modified=False)
frappe.db.commit()
print("{{}}")
""")


def steps(params, camera_code=None):
    return [{"name": "打开采购单", "shot": True, "file": "1-purchase", "js": JS + f"""
frappe.set_route('pearnly-purchase', {json.dumps(params['rows']['open'])});
const text=await until(()=>{{const t=document.querySelector('.page-container:not([style*="display: none"]) .layout-main')?.innerText||'';return t.includes('กล่อง')&&t;}}, 30000);
await idle(); return {{pack: Boolean(text)}};"""}]


def judge(params, results, camera_code=None):
    rows, out = params.get("rows") or {}, []
    kept = [["กล่อง", 12.0, True]]
    for where in ("purchase", "sales"):
        row = rows.get(where) or {}
        after, two, other = row.get("after") or {}, row.get("two_after") or {}, row.get("other_after") or {}
        out += [
            {"case": f"{where} 2 กล่อง 交给电脑的是 24 อัน、单价跟着换、行金额不变、不带换算率", "seen": [row.get("sent"), row.get("stopped"), row.get("asked")],
             "ok": row.get("sent") == [["อัน", None, None, "24", "150.0000", None, "3600.00"]]},
            {"case": f"{where} 写完同步：基本单位、包装换算（连条码）都在，结存与 Express 同为 24，再同步一次不改", "seen": after,
             "ok": after.get("express") == ["อน", "24"] and after.get("item") == [True, "อัน", "อัน"] and after.get("packs") == kept
             and after.get("erp_qty") == 24 and after.get("again") == 0},
            {"case": f"{where} 写完后再来一张按箱的：不再问，仍按 12 换", "seen": [row.get("again_asked"), row.get("again")],
             "ok": row.get("again_asked") == [] and row.get("again") == [["อัน", None, None, "24", "150.0000", None, "3600.00"]]},
            {"case": f"{where} 同一新物料两行，箱在前、个在后：都按个交，结存 26", "seen": [row.get("two"), two],
             "ok": [[line[0], line[3]] for line in row.get("two") or []] == [["อัน", "24"], ["อัน", "2.00"]] and two.get("express") == ["อน", "26"]
             and two.get("erp_qty") == 26 and two.get("packs") == kept},
            {"case": f"{where} 基本单位账套里没有：不问单位，按基本单位交、连单位一起建，数量照样换好，同步后换算还在", "seen": [row.get("other_asked"), row.get("other"), other],
             "ok": "unit" not in (row.get("other_asked") or []) and [[line[0], line[1], line[3]] for line in row.get("other") or []] == [["ก้อน", None, "24"]]
             and other.get("express") == ["ก้อน", "24"] and other.get("packs") == kept and other.get("erp_qty") == 24},
            {"case": f"{where} 没写过基本单位、只定了包装的物料，一行按箱、一行没写单位：不问，都按基本单位交", "seen": [row.get("blank_asked"), row.get("blank")],
             "ok": "unit" not in (row.get("blank_asked") or []) and [[line[0], line[1], line[3]] for line in row.get("blank") or []] == [["ชิ้น", None, "24"], ["ชิ้น", None, "2.00"]]},
            {"case": f"{where} 第一张写成之前同一件新物料已经开了两张：写成就挂上码，不另建同名的，第二张不再问物料", "seen": row.get("several"),
             "ok": (row.get("several") or {}).get("linked") is True and row["several"]["item"] == [True, "อัน", "อัน"] and row["several"]["same_name"] == 1
             and row["several"]["later_asked"] == []},
        ]
    entry = rows.get("entry") or {}
    after = entry.get("after") or {}
    out += [
        {"case": "入库单 2 กล่อง（每箱 120）：交 24 อัน、每个 10，同步后换算还在、结存一致", "seen": entry,
         "ok": [[line[0], line[2], float(line[3] or 0), float(line[5] or 0)] for line in entry.get("sent") or []] == [["อัน", None, 24.0, 10.0]]
         and after.get("express", [""])[0] == "อน" and after.get("packs") == kept and after.get("erp_qty") == 24},
        {"case": "同一件物料已在 Express，再入 2 กล่อง（每箱 120）：交 24 อัน、每个 10，货值 240 不是 2,880", "seen": rows.get("entry_again"),
         "ok": [[line[0], line[2], float(line[3] or 0), float(line[5] or 0)] for line in rows.get("entry_again") or []] == [["อน", None, 24.0, 10.0]]},
        {"case": "代录 2 กล่อง：数量格是 24、单价 150，行金额不变", "seen": rows.get("operator"),
         "ok": (rows.get("operator") or {}).get("mode") == "operator" and [[line[2], line[3], line[4], line[6]] for line in rows["operator"]["sent"]] == [[None, "24", "150.0000", "3600.00"]]},
        {"case": "代录，Express 单位框会带出 แพ็ค × 8：交 3 แพ็ค = 24 个", "seen": rows.get("operator_pack"),
         "ok": [[line[0], line[2], line[3], line[4], line[6]] for line in (rows.get("operator_pack") or {}).get("sent") or []] == [["พค", None, "3", "1200.0000", "3600.00"]]},
        {"case": "代录 2 อัน，单位框带出 แพ็ค × 7、凑不成整数：不录，单据停下说明", "seen": rows.get("operator_stopped"),
         "ok": (rows.get("operator_stopped") or {}).get("sent") == [] and rows["operator_stopped"]["state"] == "failed"
         and "ERR_EXPRESS_LINE_QTY_UNIT" in str(rows["operator_stopped"]["reason"])},
        {"case": "给 MR.ERP 的同一张：数量换成 24 时单位也是อัน，不是 24 กล่อง", "seen": rows.get("mrerp"),
         "ok": rows.get("mrerp") == ["อัน", "24", "150.0000", "3600.00"]},
        {"case": "采购单打开：明细仍写票面的 กล่อง", "seen": next((r.get("value") for r in results if r.get("step") == "打开采购单"), None),
         "ok": (next((r.get("value") or {} for r in results if r.get("step") == "打开采购单"), {})).get("pack") is True},
    ]
    return out


def verify(lab, manifest, params, camera_code=None):
    return []  # 入账、写账件与同步都在 prepare 里做、judge 里核；页面只打开
