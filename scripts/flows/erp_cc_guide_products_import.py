"""流程用例：ERP 版 CC「物料」引导里的两种导入（评估 docs/work/2026-11-30-cc-erp-parity-stock.md 第 3 期末尾；`products.guide`）。

真页面、全靠点；新开户那套数据；电脑与手机宽度各跑一遍。造数（站点代码）：
- 一份物料导入表（物料页导入同一种表，表头用字段名）：3 行，第 3 行售价写成字，网页导入会逐行报错跳过它；
- 这家公司临时改成按台管理（车，`lab.set_fields`，格结束还原）；建一件本地物料、入库 2 件到第一个仓（网页库存单同一个接口）；一份按台期初表：2 台、这个仓。
两份表经对话上传接口传进这段对话（同用户在输入框附文件）。点业务菜单「物料」两次：
1. Excel 导入：交 items.xlsx → 复核（文件名、行数 3）→ 确定 → 结果卡「已导入 2 个物料」、跳过 1 行；
2. 按台期初登记：搜那件物料按码点 → 号码种类照推荐 → 交 units.xlsx → 复核（台数 2）→ 确定 → 结果卡成功。
闭环：同一份 items.xlsx 再走物料页的导入（`import_products`）一次，建成 / 跳过的行数与 CC 那次一样，两次各建出那两件（物料页列表里同名各两件）；
那件物料已按台管理，物料页「按台记录」同一个列表（`serials.api_list_units`）里是表里的两台、在库。cleanup 作废造数入库单、删台与导入的物料、
删对话（公司类型由 run_flow 还原）。
"""
from __future__ import annotations

import base64
import json

import cowork_cc_guide_form_lib as form
import erp_cc_guide_form_lib as lib
import erp_cc_guide_products as products
import erp_lib
from cc_lib import JS

TITLE = "ERP 版 CC 物料导入（真页面点）：对话里交 Excel 导入物料、按台期初登记；行数与网页导入同一份文件一致、按台记录读回"
USER = lib.USER
ITEMS, UNITS = "items.xlsx", "units.xlsx"


def prepare(lab, manifest):
    # 临时改成按台管理（车）：走 lab.set_fields 记原值，这一格结束（成功、失败、超时）由 run_flow 统一还原
    lab.set_fields(manifest["site"], "ERP Company", erp_lib.company(manifest), {"company_type": "vehicle"})
    out = lib.prepare(lab, manifest, tag_prefix="epi", extra="""
import base64, io
import openpyxl
from pearnly_erp_portal.inventory import api, warehouses
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.products import service
tag = frappe.generate_hash(length=6)
def book(rows):
    wb = openpyxl.Workbook()
    for row in rows:
        wb.active.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return base64.b64encode(buf.getvalue()).decode()
with companies.acting(company):
    wh = warehouses.names_of()[0]
    made = service.create_product(product_name="flow units " + tag, unit="pc")
    entry = api.api_create_stock_entry(direction="in", posting_date=frappe.utils.today(), warehouse=wh, purpose="other",
                                       reason="flow units seed", submit=1,
                                       lines=[{"product": made["name"], "qty": 2, "warehouse": wh, "unit_cost": "5"}])
frappe.db.commit()
wh_name = frappe.db.get_value("ERP Warehouse", wh, "warehouse_name")
names = ["flow imp A " + tag, "flow imp B " + tag, "flow imp C " + tag]
extra = {"unit_product": made["name"], "unit_name": "flow units " + tag, "entry": entry["name"],
         "names": names, "serials": ["VF" + tag.upper() + "1", "VF" + tag.upper() + "2"],
         "items": book([["product_name", "unit", "unit_price"], [names[0], "pc", "10"], [names[1], "box", ""], [names[2], "pc", "abc"]])}
extra["units"] = book([["serial_no", "warehouse"], [extra["serials"][0], wh_name], [extra["serials"][1], wh_name]])
""")
    return out


def _upload(params, name, key):
    return ("{const bytes=Uint8Array.from(atob(" + json.dumps(params[key]) + "),c=>c.charCodeAt(0)); const fd=new FormData(); "
            f"fd.append('session_id',{json.dumps(params['session'])}); "
            f"fd.append('file',new File([bytes],{json.dumps(name)},{{type:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}})); "
            "const up=await fetch('/api/method/pearnly_core.assistant.api.upload',{method:'POST',"
            "headers:{'X-Frappe-CSRF-Token':window.csrf_token||''},body:fd}).then(r=>r.json()).catch(()=>({})); "
            "got.push(((up||{}).message||{}).fileId||'');} ")


def steps(params, camera_code=None):
    upload = "const got=[]; " + _upload(params, ITEMS, "items") + _upload(params, UNITS, "units") + "return {files: got};"
    return [
        form.open_conversation(params),
        {"name": "传表", "js": JS + upload},
        {**form.open_business("products"), "name": "点菜单 导入"},
        products._walk("导入物料", {"action": "import", "file": [ITEMS]}, "1-import"),
        {**form.open_business("products"), "name": "点菜单 按台"},
        products._walk("按台期初登记", {"action": "serial_import", "product": {"find": params["unit_name"], "code": params["unit_product"]},
                                     "file": [UNITS]}, "2-units"),
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    imported, units = by.get("导入物料") or {}, by.get("按台期初登记") or {}
    return [
        {"case": "两份表传进这段对话", "seen": by.get("传表"), "ok": len([f for f in (by.get("传表") or {}).get("files") or [] if f]) == 2},
        {"case": "导入：交 items.xlsx → 复核列文件名与行数 3 → 确定 → 结果卡已导入 2 个、写明跳过 1 行", "seen": imported,
         "ok": ITEMS in (imported.get("reviewed") or "") and "3" in (imported.get("reviewed") or "") and imported.get("result") == "entered"
         and "2" in (imported.get("text") or "") and "1" in (imported.get("text") or "")
         and "已跳过 1 行" in (imported.get("text") or "") and "见上方" not in (imported.get("text") or "")},
        {"case": "按台期初登记：菜单里有（按台管理的公司）、物料按码点中、交 units.xlsx → 复核台数 2 → 确定成功", "seen": units,
         "ok": any(page.get("did") == "pick:serial_import" for page in units.get("pages") or ())
         and any(page.get("did") == "pick:" + params["unit_product"] for page in units.get("pages") or ())
         and units.get("result") == "entered"},
        lib.no_internal_case(imported),
    ]


def verify(lab, manifest, params, camera_code=None):
    seen = lab.python(manifest["site"], f"""
import base64
from pearnly_erp_portal.inventory import serials
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.products import service
frappe.set_user({USER!r})
params = json.loads({json.dumps(json.dumps(params, default=str))})
runs = frappe.get_all("Pearnly Assistant Guide Run", filters={{"session_id": params["session"], "business": "products"}},
                      fields=["status", "result"], order_by="creation asc", limit_page_length=3)
cc = json.loads(runs[0]["result"] or "{{}}") if runs else {{}}
with companies.acting(params["company"]):
    web = service.import_products(base64.b64decode(params["items"]))   # 网页导入同一个函数、同一份文件
    frappe.db.commit()
    listed = {{name: len([r for r in service.list_products(search=name, limit=5) if r["product_name"] == name]) for name in params["names"]}}
    units = serials.api_list_units(product=params["unit_product"], limit=10)
track = frappe.db.get_value("ERP Product", params["unit_product"], "track_serial")
print(json.dumps({{"runs": [r["status"] for r in runs], "cc": {{"created": cc.get("created"), "failed": cc.get("failed")}},
    "web": {{"created": web["created"], "failed": web["failed"]}}, "listed": listed, "track": track,
    "units": sorted([u.get("serial_no"), u.get("status")] for u in units)}}, default=str))
""")
    names = params["names"]
    return [
        {"case": "两次引导运行都办完（done）", "seen": seen.get("runs"), "ok": seen.get("runs") == ["done", "done"]},
        {"case": "闭环：同一份表走网页导入，建成 / 跳过行数与 CC 那次一样（2 / 1）", "seen": {"cc": seen.get("cc"), "web": seen.get("web")},
         "ok": seen.get("cc") == seen.get("web") == {"created": 2, "failed": 1}},
        {"case": "闭环：物料页列表里两行好物料同名各两件（CC 一次、网页一次），售价写成字的那行没建", "seen": seen.get("listed"),
         "ok": (seen.get("listed") or {}).get(names[0]) == 2 and (seen.get("listed") or {}).get(names[1]) == 2
         and (seen.get("listed") or {}).get(names[2]) == 0},
        {"case": "闭环：那件物料已按台管理，物料页按台记录里是表里的两台、在库", "seen": {"track": seen.get("track"), "units": seen.get("units")},
         "ok": int(seen.get("track") or 0) == 1 and seen.get("units") == sorted([[number, "in_stock"] for number in params["serials"]])},
    ]


def cleanup(lab, manifest, params):
    lib.cleanup(lab, manifest, params, extra="""
from pearnly_erp_portal.inventory import documents
frappe.set_user("Administrator")
if params.get("entry") and frappe.db.get_value("ERP Stock Entry", params["entry"], "status") == "submitted":
    try:
        documents.void_entry(params["entry"])
    except Exception:
        frappe.db.rollback()
for name in frappe.get_all("ERP Serial No", filters={"product": params.get("unit_product") or "-"}, pluck="name", limit_page_length=10):
    frappe.delete_doc("ERP Serial No", name, force=True, ignore_permissions=True)
if params.get("unit_product"):
    frappe.db.set_value("ERP Product", params["unit_product"], "track_serial", 0)
for name in frappe.get_all("ERP Product", filters={"product_name": ["in", params.get("names") or ["-"]]}, pluck="name", limit_page_length=10):
    frappe.delete_doc("ERP Product", name, force=True, ignore_permissions=True)
frappe.set_user("admin@erp.regression")   # 删对话要以对话本人身份（`sessions.owned`）
""")
