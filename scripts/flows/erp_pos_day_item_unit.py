"""流程用例：收银日汇总里 Express 还没有的物料，单位怎么交（12-23：夜里没人在场，单位没人写过就停下等人选一次；按包装卖的换成基本单位）。

造数据（只用 new 数据集，公司接了 Express）：账套资料带单位表；两件本地物料，各在收银卖过，再照夜间那一步合成日汇总（`pos_day._summarize`，
只合这几张小票，不动别的）：
- 甲：没人写过单位（基本单位是系统默认的 ชิ้น）。一张小票行上抄着 ชิ้น、一张行上空着 → 两张日汇总都停下，只问单位；
  选 กล่อง 一次 → 两张都能交，单位是选的那个；
- 乙：基本单位 อัน、1 กล่อง = 12，卖 2 กล่อง → 交 24 อัน，金额不变，不问单位。
1. 打开收银单据列表，页面正常。
"""
from __future__ import annotations

import uuid

from erp_lib import JS

TITLE = "ERP 收银日汇总：新物料的单位没人写过就停下选一次、选过都照用；按包装卖的新物料换成基本单位交"
USER = "admin@erp.regression"


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    company = manifest["company"]
    return lab.python(manifest["site"], f"""
import os, uuid
from pearnly_core.cc_desktop import jobs
from pearnly_erp_portal.cashier import sales as pos, shifts, terminals
from pearnly_erp_portal.express import choices, facts, pos_day, push, target
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.products import service as items
frappe.set_user({USER!r})
company, tag = {company!r}, {tag!r}
companies.set_active_company(company)
key = target.pick(push._company(company), frappe.utils.nowdate())["book"]["key"]
path = facts._path(key)
backup = path + ".flow-" + tag
if os.path.exists(path):
    os.replace(path, backup)
facts.save(key, {{"version": 2, "customers": [], "suppliers": [], "departments": [],
    "units": [{{"code": "ชน", "name": "ชิ้น"}}, {{"code": "กล", "name": "กล่อง"}}, {{"code": "อน", "name": "อัน"}}],
    "products": [{{"code": "PD-" + tag, "name": "Flow other " + tag, "kind": "stock", "unit": "ชน", "balance": "5", "std_cost": "1"}}],
    "facts": {{"accounts": [{{"code": c, "name": c, "type": c[0]}} for c in (
                   "11-01-01-00", "11-02-01-00", "11-04-01-00", "41-01-00-00", "11-03-01-00", "21-04-01-00",
                   "51-03-00-00", "21-01-01-00", "11-06-01-00")],
              "mapping": {{"revenue_acc": "41-01-00-00", "ar_acc": "11-03-01-00", "vat_output_acc": "21-04-01-00", "cash_acc": "11-01-01-00",
                          "fallback_acc": "51-03-00-00", "ap_acc": "21-01-01-00", "vat_input_acc": "11-06-01-00"}},
              "catalog": {{"isacc_candidates": [{{"code": "DM", "desc": "DM", "inv_acc": "11-04-01-00", "fit": True, "used_by": 1}}],
                         "fingerprint": {{"stock_master_count": 1}}}}}}}})
till = terminals.ensure_default(company=company)
if not frappe.db.get_value("ERP POS Terminal", till, "warehouse"):
    terminals.update_terminal(till, warehouse=frappe.get_all("ERP Warehouse", filters={{"company": company, "is_active": 1}}, pluck="name",
                                                             order_by="express_code asc, creation asc")[0])
for shift in frappe.get_all("ERP Shift", filters={{"status": "open", "terminal": till}}, pluck="name"):
    shifts.close_shift(shift, counted={{"cash": shifts.summary(shift, own_only=False)["expected_cash"]}})
shift = shifts.open_shift(terminal=till, opening_float=500)["name"]
vat_before = frappe.db.get_value("ERP Company", company, "vat_registered")
if not vat_before:
    frappe.db.set_value("ERP Company", company, "vat_registered", "yes", update_modified=False)  # 不去外面查
plain = items.create_product(product_name="Flow pos plain " + tag, unit_price=100, default_cost=10)["name"]
packed = items.create_product(product_name="Flow pos pack " + tag, unit="อัน", unit_price=100, default_cost=10)["name"]
items.add_unit(packed, unit_name="กล่อง", factor_to_base=12)
sales, days, out = [], [], {{"master": frappe.db.get_value("ERP Product", plain, ["unit", "base_unit"])}}

def day(product, unit):
    # 卖一张，照夜间那一步合成日汇总
    line = {{"product": product, "description": frappe.db.get_value("ERP Product", product, "product_name"), "qty": 2, "unit_price": 100}}
    if unit:
        line["unit"] = unit
    sale = pos.create_sale(lines=[line], payments=[{{"method": "cash", "amount": 200}}], shift=shift, terminal=till, client_uuid="flow-pdu-" + uuid.uuid4().hex)["name"]
    sales.append(sale)
    name = pos_day._summarize(company, frappe.utils.nowdate(), pos_day.HS, [sale])
    days.append(name)
    frappe.db.commit()
    push.send(pos_day.DOCTYPE, name)
    frappe.db.commit()
    return name, frappe.get_all("ERP Sale Line", filters={{"parent": sale}}, pluck="unit", limit_page_length=1)[0] or ""

def seen(name):
    row = frappe.db.get_value(pos_day.DOCTYPE, name, ["ledger_state", "ledger_reason", "ledger_needed", "ledger_job"], as_dict=True)
    sent = json.loads(frappe.db.get_value(jobs.JOB, row.ledger_job, "payload")) if row.ledger_job else {{}}
    return {{"state": row.ledger_state, "reason": row.ledger_reason, "needed": [[need["kind"], need["subject"]] for need in json.loads(row.ledger_needed or "[]")],
            "sent": [[item.get(field) for field in ("unit", "unit_code", "factor", "qty", "amount")] for item in sent.get("items") or []]}}

def settle(name, unit):
    # 除单位以外要人选的先答掉（物料：新建；其余取第一个），单位答 ``unit``（空 = 不答）
    asked = []
    for _ in range(5):
        now = seen(name)
        rest = [need for need in now["needed"] if need[0] != "unit" or unit]
        if not rest:
            break
        full = json.loads(frappe.db.get_value(pos_day.DOCTYPE, name, "ledger_needed"))
        for need in full:
            if need["kind"] == "unit" and not unit:
                continue
            value = {{"item": "__new__", "unit": unit}}.get(need["kind"]) or need["options"][0]["code"]
            choices.remember(company, need["kind"], need["subject"], value) if need["kind"] != "vat_registered" else \\
                frappe.db.set_value("ERP Company", company, "vat_registered", value, update_modified=False)
            asked.append(need["kind"])
        push.send(pos_day.DOCTYPE, name)
        frappe.db.commit()
    return {{**seen(name), "asked": asked}}

copied, out["copied_line"] = day(plain, "ชิ้น")
blank, out["blank_line"] = day(plain, "")
out["copied"], out["blank"] = settle(copied, ""), settle(blank, "")
out["copied_after"], out["blank_after"] = settle(copied, "กล"), None
push.send(pos_day.DOCTYPE, blank)
frappe.db.commit()
out["blank_after"] = seen(blank)
name, out["pack_line"] = day(packed, "กล่อง")
out["pack"] = settle(name, "กล")
shifts.close_shift(shift, counted={{"cash": shifts.summary(shift, own_only=False)["expected_cash"]}})
frappe.db.commit()
print(json.dumps({{"company": company, "path": path, "backup": backup, "sales": sales, "days": days, "products": [plain, packed],
                  "vat_before": vat_before, "rows": out}}, default=str, ensure_ascii=False))
""")


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
import os
from pearnly_core.cc_desktop import jobs
from pearnly_erp_portal.cashier import sales as pos
from pearnly_erp_portal.express import choices, pos_day
from pearnly_erp_portal.masters import company as companies
frappe.set_user({USER!r})
companies.set_active_company({params.get("company")!r})
for name in {params.get("days") or []!r}:
    for job in frappe.get_all("Pearnly CC Job", filters={{"source_doctype": pos_day.DOCTYPE, "source_name": name}}, pluck="name", limit_page_length=20):
        jobs.cancel(job, "flow cleanup")
    frappe.db.set_value("ERP Sale", {{"express_summary": name}}, "express_summary", "", update_modified=False)
    frappe.delete_doc(pos_day.DOCTYPE, name, ignore_permissions=True, force=True)
for name in {params.get("sales") or []!r}:
    pos.void_sale(name, reason="flow cleanup")
path, backup = {params.get("path")!r}, {params.get("backup")!r}
if backup and os.path.exists(backup):
    os.replace(backup, path)
elif path and os.path.exists(path):
    os.remove(path)
for name in {params.get("products") or []!r}:
    frappe.db.set_value("ERP Product", name, "is_active", 0, update_modified=False)
for row in frappe.get_all(choices.CHOICE, filters={{"company": {params.get("company")!r}, "subject": ["like", "%flowpos%"]}}, pluck="name", limit_page_length=0):
    frappe.delete_doc(choices.CHOICE, row, ignore_permissions=True, force=True)
frappe.db.set_value("ERP Company", {params.get("company")!r}, "vat_registered", {params.get("vat_before")!r}, update_modified=False)
frappe.db.commit()
print("{{}}")
""")


def steps(params, camera_code=None):
    return [{"name": "收银单据", "shot": True, "file": "1-receipts", "js": JS + """
await idle(); await sleep(800); return {open: Boolean(document.querySelector('.page-head'))};"""}]


def judge(params, results, camera_code=None):
    row = params.get("rows") or {}
    stopped = [row.get("copied") or {}, row.get("blank") or {}]
    after = [row.get("copied_after") or {}, row.get("blank_after") or {}]
    pack = row.get("pack") or {}
    return [
        {"case": "造出来的样子：物料的单位没人写过；一张小票行上抄着默认单位、一张空着", "seen": [row.get("master"), row.get("copied_line"), row.get("blank_line")],
         "ok": not (row.get("master") or ["-"])[0] and row.get("copied_line") == "ชิ้น" and row.get("blank_line") == ""},
        {"case": "没人选过单位：两张日汇总都停下，只差单位这一题，不拿默认单位写", "seen": stopped,
         "ok": all(one.get("state") == "held" and [need[0] for need in one.get("needed") or []] == ["unit"] and not one.get("sent") for one in stopped)},
        {"case": "选一次 กล่อง：两张都能交，单位是选的那个，第二张不再问", "seen": after,
         "ok": all(not one.get("needed") and [[line[1], line[3]] for line in one.get("sent") or []] == [["กล", "2.00"]] for one in after)},
        {"case": "按箱卖的新物料：交 24 อัน、金额不变、不带换算率，不问单位", "seen": [row.get("pack_line"), pack],
         "ok": "unit" not in (pack.get("asked") or []) and [line[:4] for line in pack.get("sent") or []] == [["อัน", None, None, "24"]]},
        {"case": "收银单据页打开正常", "seen": next((r.get("value") for r in results if r.get("step") == "收银单据"), None),
         "ok": (next((r.get("value") or {} for r in results if r.get("step") == "收银单据"), {})).get("open") is True},
    ]


def verify(lab, manifest, params, camera_code=None):
    return []  # 日汇总在 prepare 里合、judge 里核
