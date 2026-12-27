"""流程用例：接 MR.ERP、有部门的公司，采购 / 销售 / 库存「导出」弹窗（12-27 导出通用化时没测到的两处）。

造一家接 MR.ERP 的公司（`erp_cc_guide_mrerp_lib`，编造的连接、不带凭据、不连网），两个部门——一个停用；采购、销售各三张已写进 MR.ERP 的单：
启用部门的、停用部门的、没有部门的；另有一件有结存的物料。
- 弹窗有「部门」、没有「Express 状态」；一打开每格都是默认，直接导出三张都在；
- 单选一个部门只出那一张，停用的部门也选得到（查旧单用），表里部门写「编号 · 名称」，不出内部编号；
- 库存导出只有这家公司的那一件。
"""
from __future__ import annotations

import base64
import csv
import io
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import erp_cc_guide_mrerp_lib as base  # noqa: E402
from erp_collection_slips import _grid  # noqa: E402
from erp_lib import JS, js_value  # noqa: E402
from export_dialog_lib import DIALOG  # noqa: E402

TITLE = "ERP 接 MR.ERP、有部门的公司：采购 / 销售 / 库存「导出」弹窗，单选部门（含停用的）只出那几张"
USER = base.USER
PAGES = {"purchase": ("pearnly-purchase", "Purchase Document"), "sales": ("pearnly-sales", "ERP Sales Document")}
LINES = {"purchase": "Purchase Line", "sales": "ERP Sales Document Line"}
HEAD = JS + DIALOG


def prepare(lab, manifest):
    tag, site = "exm" + uuid.uuid4().hex[:6], manifest["site"]
    before = lab.python(site, f"""
from pearnly_erp_portal.masters import company as companies
frappe.set_user({USER!r})
print(json.dumps({{"company": companies.active_company()}}))
""")
    made = lab.python(site, f"TAG, DIRECTION = {tag!r}, 'purchase'\n" + base.SEED)
    params = {"tag": tag, "company": made["company"], "connection": made["connection"], "business": "purchase", "before": before["company"], "cases": []}
    try:
        lab.set_fields(site, "ERP Company", made["company"], {
            "mrerp_enabled": 1, "express_enabled": 0, "mrerp_connection": made["connection"], "mrerp_account_set": base.SET,
            "mrerp_company": "tax:" + base.BOOK_TAX, "mrerp_linked_at": base._five_minutes_ago(lab, site)})
        out = lab.python(site, f"""
from pearnly_erp_portal.masters import company as companies
co, tag, PAGES, LINES = {made["company"]!r}, {tag!r}, {PAGES!r}, {LINES!r}
frappe.set_user("Administrator")
departments = {{}}
for key, code, active in (("on", "A1", 1), ("off", "B2", 0)):
    doc = frappe.get_doc({{"doctype": "ERP Department", "company": co, "department_code": code, "department_name": f"แผนก {{tag}} {{key}}", "is_active": active}})
    doc.flags.express_sync = True
    departments[key] = doc.insert(ignore_permissions=True).name
warehouse = frappe.get_all("ERP Warehouse", filters={{"company": co, "is_active": 1}}, fields=["name", "warehouse_name"], limit_page_length=1)[0]
item = frappe.get_doc({{"doctype": "ERP Product", "product_name": "EXPORT ITEM " + tag, "base_unit": "ชิ้น", "is_active": 1, "express_company": co,
                       "express_code": tag.upper(), "origin": "mrerp", "ledger": "mrerp"}})
item.flags.express_sync = True
item.insert(ignore_permissions=True)
stock = frappe.get_doc({{"doctype": "ERP Stock Balance", "product": item.name, "warehouse": warehouse.name, "qty_on_hand": 7}})
stock.flags.ignore_validate = True
stock.insert(ignore_permissions=True)
names, day = {{}}, "2026-04-10"
base = ["name", "creation", "modified", "owner", "modified_by"]
for kind, (_route, doctype) in PAGES.items():
    names[kind], docs, lines = {{}}, [], []
    for n, (key, department) in enumerate((("on", departments["on"]), ("off", departments["off"]), ("none", None))):
        name = f"EXM{{kind[0].upper()}}{{tag}}{{key}}"
        stamp = f"{{day}} 10:0{{n}}:00"
        names[kind][key] = name
        docs.append((name, stamp, stamp, {USER!r}, {USER!r}, co, day, "purchase_invoice" if kind == "purchase" else "receipt", "unpaid", "submitted", "written", "mrerp",
                     name, 107.5, department, "flow party"))
        lines.append((name + "L", stamp, stamp, {USER!r}, {USER!r}, name, doctype, "lines", 1, "line of " + name, 2.5, 43))
    frappe.db.bulk_insert(doctype, [*base, "company", "doc_date", "doc_kind", "payment_status", "status", "ledger_state", "ledger_target", "system_no", "grand_total",
                                    "department", "supplier_name" if kind == "purchase" else "buyer_name"], docs)
    frappe.db.bulk_insert(LINES[kind], [*base, "parent", "parenttype", "parentfield", "idx", "description", "qty", "unit_price"], lines)
frappe.set_user({USER!r})
companies.set_active_company(co)
frappe.db.commit()
print(json.dumps({{"departments": departments, "names": names, "item": item.name, "code": item.code or item.name, "warehouse": warehouse.warehouse_name,
                  "words": {{key: f"{{code}} · แผนก {{tag}} {{key}}" for key, code in (("on", "A1"), ("off", "B2"))}}}}))
""")
    except Exception:
        cleanup(lab, manifest, params)
        raise
    return {**params, **out}


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
from pearnly_erp_portal.masters import company as companies
co = {params["company"]!r}
if {params["before"]!r}:
    frappe.set_user({USER!r})
    companies.set_active_company({params["before"]!r})
frappe.set_user("Administrator")
for doctype, line in (("Purchase Document", "Purchase Line"), ("ERP Sales Document", "ERP Sales Document Line")):
    for name in frappe.get_all(doctype, filters={{"company": co}}, pluck="name", limit_page_length=0):
        frappe.db.delete(line, {{"parent": name}})
    frappe.db.delete(doctype, {{"company": co}})
items = frappe.get_all("ERP Product", filters={{"express_company": co}}, pluck="name", limit_page_length=0)
frappe.db.delete("ERP Stock Balance", {{"product": ["in", items or [""]]}})
frappe.db.delete("ERP Product", {{"name": ["in", items or [""]]}})
frappe.db.delete("ERP Department", {{"company": co}})
frappe.db.commit()
print("{{}}")
""")
    base.cleanup(lab, manifest, params)


def steps(params, camera_code=None):
    out = []
    for kind, (route, _doctype) in PAGES.items():
        out.append({"name": f"{kind} 打开", "shot": True, "js": HEAD + f"await go({route!r}); const d=await open('导出'); if(!d) return {{error:'no dialog'}}; return {{values:values(d),labels:labels(d),wide:wide()}};"})
        out.append({"name": f"{kind} 直接导出", "js": HEAD + "const d=await shown_dialog(); return await file(d);"})
        for key in ("on", "off"):
            out.append({"name": f"{kind} 部门 {key}", "js": HEAD + f"const d=await open('导出'); await change(d,{js_value({'department': params['departments'][key]})}); return await file(d);"})
    out.append({"name": "库存 导出", "js": HEAD + "await go('pearnly-inventory'); const d=await open('导出'); if(!d) return {error:'no dialog'}; const seen=labels(d); return {labels:seen,...await file(d)};"})
    return out


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    checks = []
    for kind in PAGES:
        names, opened = params["names"][kind], by.get(f"{kind} 打开") or {}
        found = opened.get("values") or {}
        checks.append({"case": f"{kind}: the dialog has the department, not the Express status, and opens on its defaults", "seen": opened,
                       "ok": "department" in found and "ledger_word" not in found and "部门" in (opened.get("labels") or []) and opened.get("wide") is True
                       and all(value in ("", "all") for value in found.values())})
        for step, want in ((f"{kind} 直接导出", ("on", "off", "none")), (f"{kind} 部门 on", ("on",)), (f"{kind} 部门 off", ("off",))):
            seen = by.get(step) or {}
            grid = list(_grid(base64.b64decode(seen["b64"])).values()) if seen.get("b64") else []
            rows = {row[0]: row for row in (grid[0][1:] if grid else [])}
            words = {key: [cell for cell in rows.get(names[key], []) if str(cell).startswith(("A1", "B2", "DEP-"))] for key in want}
            checks.append({"case": step, "seen": {"rows": sorted(rows), "departments": words, "said": seen.get("said")}, "expect": sorted(names[key] for key in want),
                           "ok": sorted(rows) == sorted(names[key] for key in want) and seen.get("open") is False
                           and all(words[key] == ([params["words"][key]] if key in params["words"] else []) for key in want)})
    stock = by.get("库存 导出") or {}
    lines = list(csv.reader(io.StringIO(base64.b64decode(stock["b64"]).decode("utf-8-sig"))))[1:] if stock.get("b64") else []
    checks.append({"case": "stock: only the item of this company", "seen": lines or stock, "expect": [params["warehouse"], 7],
                   "ok": [(row[5], float(row[7] or 0)) for row in lines] == [(params["warehouse"], 7.0)]})
    return checks


def verify(lab, manifest, params, camera_code=None):
    """服务端只认弹窗里的几格：别家公司的部门导不出东西，也不会因此放出全部。"""
    found = lab.python(manifest["site"], f"""
from io import BytesIO
from openpyxl import load_workbook
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.purchasing import output as purchase
from pearnly_erp_portal.sales import output as sales
frappe.set_user({USER!r})
companies.set_active_company({params["company"]!r})
out = {{}}
for kind, output in (("purchase", purchase), ("sales", sales)):
    for key, chosen in (("off", {{"department": {params["departments"]["off"]!r}}}), ("unknown", {{"department": "DEP-does-not-exist"}})):
        try:
            book = load_workbook(BytesIO(output.workbook(output.chosen(chosen))))
            out[kind + " " + key] = [row[0].value for row in book.worksheets[0].iter_rows(min_row=2) if row[0].value]
        except frappe.ValidationError as error:
            out[kind + " " + key] = []
            frappe.clear_messages()
print(json.dumps(out))
""")
    return [{"case": f"{kind} {key}: only what the chosen department has", "saved": found[f"{kind} {key}"],
             "ok": found[f"{kind} {key}"] == ([params["names"][kind]["off"]] if key == "off" else [])}
            for kind in PAGES for key in ("off", "unknown")]
