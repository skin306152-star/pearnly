"""流程用例：接了账本、开了收银、没记「增值税登记户」的公司，夜间合日汇总时这一格从哪来（12-24 D-72）。

造数据（只用 new 数据集，公司接了 Express）：前天的收银小票各一张，照夜间任务 `pos_day.nightly` 合（只跑这一家）；税务局的回答先放进缓存，不连外面：
- 税务局查得到登记 → 公司自动记「是」，日汇总不问这一题；
- 税务局查不到登记 → 不替人记「不是」，日汇总停下问人；人答「不是」→ 记在公司上，下一张不再问。
1. 打开收银页，页面正常。
"""
from __future__ import annotations

import uuid

from erp_lib import JS

TITLE = "ERP 收银日汇总：没记增值税登记户的公司，夜里查得到就自动记，查不到停下问人一次并记住"
USER = "admin@erp.regression"


def prepare(lab, manifest):
    tag, company = uuid.uuid4().hex[:6], manifest["company"]
    lab.keep_fields(manifest["site"], "ERP Company", company, ["vat_registered", "express_linked_at"])
    lab.set_fields(manifest["site"], "ERP Company", company, {"vat_registered": "", "express_linked_at": "2020-01-01 00:00:00"})
    return lab.python(manifest["site"], f"""
from pearnly_erp_portal.cashier import sales as pos, shifts, terminals
from pearnly_erp_portal.express import api, pos_day, push
from pearnly_erp_portal.masters import company as companies, rd
from pearnly_erp_portal.products import service as items
frappe.set_user({USER!r})
company, tag = {company!r}, {tag!r}
companies.set_active_company(company)
tin = rd.normalize_tin(frappe.db.get_value("ERP Company", company, "tax_id"))
till = terminals.ensure_default(company=company)
if not frappe.db.get_value("ERP POS Terminal", till, "warehouse"):
    terminals.update_terminal(till, warehouse=frappe.get_all("ERP Warehouse", filters={{"company": company, "is_active": 1}}, pluck="name",
                                                             order_by="express_code asc, creation asc")[0])
for shift in frappe.get_all("ERP Shift", filters={{"status": "open", "terminal": till}}, pluck="name"):
    shifts.close_shift(shift, counted={{"cash": shifts.summary(shift, own_only=False)["expected_cash"]}})
shift = shifts.open_shift(terminal=till, opening_float=500)["name"]
product = items.create_product(product_name="Flow vat state " + tag, unit="ชิ้น", unit_price=107, default_cost=10)["name"]
pos_day.linked_companies = lambda: [frappe._dict(name=company)]   # 只跑这一家
calls = []
rd._soap_post = lambda url, body: calls.append(url)               # 不连外面：缓存没命中就记一笔、当连不上
sales, days = [], []

def night(moment):
    sale = pos.create_sale(lines=[{{"product": product, "description": "Flow vat state " + tag, "qty": 1, "unit": "ชิ้น", "unit_price": 107}}],
                           payments=[{{"method": "cash", "amount": 107}}], shift=shift, terminal=till, sold_at=moment, client_uuid="flow-vs-" + uuid4())["name"]
    sales.append(sale)
    frappe.db.commit()
    pos_day.nightly()
    name = frappe.db.get_value("ERP Sale", sale, "express_summary")
    days.append(name)
    push.send(pos_day.DOCTYPE, name)
    frappe.db.commit()
    row = frappe.db.get_value(pos_day.DOCTYPE, name, ["ledger_state", "ledger_reason", "ledger_needed"], as_dict=True)
    return {{"company": frappe.db.get_value("ERP Company", company, "vat_registered") or "", "reason": row.ledger_reason,
            "asked": [need["kind"] for need in json.loads(row.ledger_needed or "[]")]}}

import uuid
uuid4 = lambda: uuid.uuid4().hex
day = str(frappe.utils.add_days(frappe.utils.nowdate(), -2))
out = {{}}
rd._cache_set(tin, 0, "vat", {{"tax_id": tin, "name": "RD NAME", "address": "RD ADDRESS", "branch_no": 0}}, True)
out["found"] = night(day + " 10:00:00")
frappe.db.set_value("ERP Company", company, "vat_registered", "", update_modified=False)
rd._cache_set(tin, 0, "vat", {{}}, False, "not_found")
rd._cache_set(tin, 0, "tin", {{"exists": True}}, True)
out["missing"] = night(day + " 11:00:00")
if out["missing"]["asked"] == ["vat_registered"]:
    api.answer(pos_day.DOCTYPE, days[-1], [{{"kind": "vat_registered", "subject": "company", "value": "no"}}])
    frappe.db.commit()
    out["answered"] = frappe.db.get_value("ERP Company", company, "vat_registered")
out["next"] = night(day + " 12:00:00")
shifts.close_shift(shift, counted={{"cash": shifts.summary(shift, own_only=False)["expected_cash"]}})
frappe.db.commit()
print(json.dumps({{"company": company, "sales": sales, "days": days, "product": product, "tin": tin, "outside": calls, "rows": out}}, default=str))
""")


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
from pearnly_core.cc_desktop import jobs
from pearnly_erp_portal.cashier import sales as pos
from pearnly_erp_portal.express import pos_day
from pearnly_erp_portal.masters import company as companies, rd
frappe.set_user({USER!r})
companies.set_active_company({params.get("company")!r})
for name in filter(None, {params.get("days") or []!r}):
    for job in frappe.get_all("Pearnly CC Job", filters={{"source_doctype": pos_day.DOCTYPE, "source_name": name}}, pluck="name", limit_page_length=20):
        jobs.cancel(job, "flow cleanup")
    frappe.db.set_value("ERP Sale", {{"express_summary": name}}, "express_summary", "", update_modified=False)
    frappe.delete_doc(pos_day.DOCTYPE, name, ignore_permissions=True, force=True)
for name in {params.get("sales") or []!r}:
    pos.void_sale(name, reason="flow cleanup")
for service in ("vat", "tin"):
    frappe.db.delete(rd.CACHE, {{"name": rd._cache_key({params.get("tin") or ""!r}, 0, service)}})
if {params.get("product") or ""!r}:
    frappe.db.set_value("ERP Product", {params.get("product") or ""!r}, "is_active", 0, update_modified=False)
frappe.db.commit()
print("{{}}")
""")


def steps(params, camera_code=None):
    return [{"name": "收银", "js": JS + "await idle(); await sleep(800); return {open: Boolean(document.querySelector('.page-head'))};"}]


def judge(params, results, camera_code=None):
    row = params.get("rows") or {}
    found, missing, after = row.get("found") or {}, row.get("missing") or {}, row.get("next") or {}
    return [
        {"case": "税务局查得到：夜里自动记「是」，不问这一题", "seen": found, "ok": found.get("company") == "yes" and "vat_registered" not in (found.get("asked") or [])},
        {"case": "税务局查不到：公司照旧没记，日汇总停下只问这一题", "seen": missing,
         "ok": missing.get("company") == "" and missing.get("asked") == ["vat_registered"]},
        {"case": "答过「不是」：记在公司上，下一张不再问", "seen": [row.get("answered"), after],
         "ok": row.get("answered") == "no" and after.get("company") == "no" and "vat_registered" not in (after.get("asked") or [])},
        {"case": "没有连外面", "seen": params.get("outside"), "ok": params.get("outside") == []},
        {"case": "收银页打开正常", "seen": results, "ok": (next((r.get("value") or {} for r in results if r.get("step") == "收银"), {})).get("open") is True},
    ]


def verify(lab, manifest, params, camera_code=None):
    return []  # 夜间那一步在 prepare 里真跑、judge 里核
