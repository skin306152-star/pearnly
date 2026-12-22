"""流程用例：ERP 单据 Express 弹窗里选项多的题到服务端按页搜（12-02 三星真机：物料题 887 项，「新建」排最后，手机下拉只画前 99 项，选不到）。

准备：给一份测试账套写 900 个库存品（`facts.save`），开一张采购单提交后把它停成「物料要人选」（``ledger_needed`` 一项 ``item``，
账套就是这份），同写账规则停在选择题时单据上的样子。
- 打开单据点「Express」：物料一项是原生 Autocomplete，弹窗拿到的选项不到 20 条；点开下拉最后一项是「新建」（12-16：已有的在前、新建在后）；
- 打第 850 个物料的编码、再打它的名称：下拉里有它，最后一项仍是「新建」；
- 服务端留的选项过期（弹窗开着放久了）：再打字，页面自己重新取一次接着搜，不出错误提示；
- 点那一项选上：值是它的编码；离开再点开，选好的还在。
收尾作废这张单、删掉测试账套那份事实文件。
"""
from __future__ import annotations

import hashlib
import json
import uuid

from choice_search_lib import JS
from desk_list import ACTION, IDLE
from erp_lib import void_documents

TITLE = "ERP Express 弹窗选项多的题：到服务端按页搜、「新建」总在末尾看得到、过期自己续（电脑 / 手机）"
DOCUMENT = "pearnly_erp_portal.express.api.document_express"
COUNT = 900
TARGET = 850


def _code(i):
    return f"SRCH{i:04d}"


def _name(i):
    return f"สินค้าค้นหา ทดสอบ ลำดับ {i:04d}"


def prepare(lab, manifest):
    company = manifest["company"]
    warehouse = manifest["warehouses"][0]["name"]
    product = manifest["products"]["by_code"]["product"]
    tag = uuid.uuid4().hex[:8]
    book = hashlib.sha1(("flow-choice-" + tag).encode()).hexdigest()
    products = [{"code": _code(i), "name": _name(i), "kind": "stock"} for i in range(1, COUNT + 1)]
    out = lab.python(manifest["site"], f"""
from pearnly_erp_portal.express import contracts, facts
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.purchasing import entry, suppliers
facts.save({book!r}, {{"products": {json.dumps(products, ensure_ascii=False)}}})
frappe.set_user("purchase@erp.regression")
companies.set_active_company({company!r})
supplier = frappe.db.get_value("ERP Supplier", {{"supplier_name": "ผู้ขายทดสอบ Express"}}) or \\
    suppliers.create_supplier(supplier_name="ผู้ขายทดสอบ Express")["name"]
frappe.db.commit()
doc = entry.post({{"company": {company!r}, "supplier": supplier, "doc_date": "2026-10-20", "currency": "THB", "fx_rate": 1,
                  "has_vat": 1, "price_mode": "exclusive", "doc_kind": "purchase_invoice", "update_stock": 1,
                  "doc_no": "FLOW-SRCH-" + {tag!r}, "warehouse": {warehouse!r},
                  "lines": [{{"product": {product!r}, "item_type": "goods", "description": "flow", "qty": 1, "unit": "ชิ้น",
                             "unit_price": 100, "vat_rate": 7, "warehouse": {warehouse!r}, "location": ""}}]}},
                 request_id="flow-choice-" + {tag!r})
frappe.db.commit()
# 实验室后台会把刚提交的单推下去：等它离开排队，再照写账规则停在选择题时的样子停下（只改写账栏，不动单据内容）
import time
for _ in range(60):
    frappe.db.rollback()
    if frappe.db.get_value("Purchase Document", doc["name"], "ledger_state") != "queued":
        break
    time.sleep(1)
frappe.db.set_value("Purchase Document", doc["name"], {{"ledger_state": contracts.HELD, "ledger_reason": contracts.CHOICE + ":item",
    "ledger_job": None, "ledger_book": {book!r},
    "ledger_needed": json.dumps([{{"kind": "item", "subject": "flow|" + {tag!r}, "label": "flow item " + {tag!r}}}])}},
    update_modified=False)
frappe.db.commit()
print(json.dumps({{"doc": doc["name"]}}))
""")
    return {"doc": out["doc"], "book": book, "target_code": _code(TARGET), "target_name": _name(TARGET)}


def cleanup(lab, manifest, params):
    void_documents(lab, manifest["site"], [params["doc"]])
    lab.python(manifest["site"], f"""
import os
from pearnly_erp_portal.express import facts
try:
    os.remove(facts._path({params['book']!r}))
except OSError:
    pass
print("{{}}")
""")


def steps(params, camera_code=None):
    lib = IDLE + "const field=()=>cur_dialog&&cur_dialog.fields_dict.pick_0;" + JS
    doc, code, name = json.dumps(params["doc"]), json.dumps(params["target_code"]), json.dumps(params["target_name"][-12:])
    return [
        {"name": "打开弹窗", "js": lib + "await idle();"
         f"frappe.set_route('pearnly-purchase', {doc}); for(let k=0;k<80&&!document.querySelector('.page-head .page-title');k++) await pause(250); await idle();"
         + ACTION +
         "const via=await action('Express'); if(!via) return {button:false};"
         "for(let k=0;k<80&&!(window.cur_dialog&&cur_dialog.$wrapper.is(':visible'));k++) await pause(250); await idle();"
         "const f=field(); if(!f) return {button:true, field:false, body:(cur_dialog?.$body.text()||'').slice(0,200)};"
         "return {button:true, field:true, type:f.df.fieldtype, offered:(f.df.options||[]).length};"},
        {"name": "点开下拉", "shot": True, "file": "1-open", "js": lib + "const list=await typeIn(''); return {first:list[0], last:list.at(-1), n:list.length, asked:window.__pages.asked.length};"},
        {"name": "按编码搜", "shot": True, "file": "2-code", "js": lib + f"const list=await typeIn({code}); return {{list:list.slice(0,5), last:list.at(-1), n:list.length}};"},
        {"name": "没等结果就看", "js": lib + f"return await tooSoon({code});"},
        {"name": "按名称搜", "js": lib + f"const list=await typeIn({name}); return {{list:list.slice(0,5), last:list.at(-1), n:list.length}};"},
        {"name": "过期后再搜", "shot": True, "file": "3-expired", "js": lib + f"window.__pages.expire=1; const at=window.__pages.calls.length; const list=await typeIn({code});"
         f"return {{list:list.slice(0,5), reread:window.__pages.calls.slice(at).filter(m=>m==={json.dumps(DOCUMENT)}).length, message:document.querySelectorAll('.modal.show .msgprint').length}};"},
        {"name": "选上", "js": lib + f"return await pick({code});"},
        {"name": "离开再点开", "js": lib + "const f=field(); f.$input[0].focus(); await pause(1500); const list=shown(); f.$input[0].blur(); await pause(500);"
         "return {n:list.length, value:f.get_value()};"},
        {"name": "关弹窗", "js": "cur_dialog&&cur_dialog.hide(); return 1;"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    opened, first, by_code, by_name, renewed, picked, again = (
        by.get(k) or {} for k in ("打开弹窗", "点开下拉", "按编码搜", "按名称搜", "过期后再搜", "选上", "离开再点开"))
    code = params["target_code"]
    has = lambda found: any(code in row for row in found.get("list") or [])
    soon = by.get("没等结果就看") or {}
    return [
        {"case": "打完字、结果还没回来：下拉里没有上一次搜索的无关项（这时回车不会选错）", "seen": soon,
         "ok": (soon.get("pending") or 0) >= 1 and all(code in row for row in soon.get("rows") or [])},
        {"case": "单据 Express 弹窗：物料题是原生 Autocomplete，选项不整张下发（弹窗拿到的不到 20 条）",
         "seen": opened, "ok": opened.get("field") is True and opened.get("type") == "Autocomplete" and 0 < (opened.get("offered") or 0) < 20},
        {"case": "点开下拉：一页 50 件，最后一项是「新建」（中文界面），选项向服务端取",
         "seen": first, "ok": first.get("last") == "新建" and first.get("n") == 51 and (first.get("asked") or 0) >= 1},
        {"case": f"打第 {TARGET} 个物料的编码：下拉里有它，「新建」仍在末尾",
         "seen": by_code, "ok": has(by_code) and by_code.get("last") == "新建"},
        {"case": f"打第 {TARGET} 个物料的名称：下拉里有它，「新建」仍在末尾", "seen": by_name, "ok": has(by_name) and by_name.get("last") == "新建"},
        {"case": "服务端留的选项过期后再打字：页面自己重新取一次接着搜到，不出错误提示",
         "seen": renewed, "ok": has(renewed) and renewed.get("reread") == 1 and renewed.get("message") == 0},
        {"case": "点那一项：选上的是它的编码", "seen": picked, "ok": picked.get("value") == code},
        {"case": "离开再点开：列表照出，选好的还在", "seen": again, "ok": (again.get("n") or 0) > 1 and again.get("value") == code},
    ]


def verify(lab, manifest, params, camera_code=None):
    """真接口（页面用的同一个）：换个人拿同一个令牌取不到；重开同一张单，服务端留的还是一份。"""
    out = lab.python(manifest["site"], f"""
from pearnly_core.write_precheck import choice_pages
from pearnly_erp_portal.express import api
frappe.set_user("purchase@erp.regression")
def opened():
    return api.document_express("Purchase Document", {params['doc']!r}, paged=1)["needed"][0]["choice_token"]
first, second = opened(), opened()
mine = choice_pages.options(first, {params['target_code']!r})
size = len(frappe.cache.get_value(choice_pages._data_key(first)))
whole = len(api._view("Purchase Document", api._document("Purchase Document", {params['doc']!r}))["needed"][0]["options"])
frappe.set_user("sales@erp.regression")
other = choice_pages.options(first, "")
print(json.dumps({{"same": first == second, "mine": [r["code"] for r in mine["options"]], "other": other, "bytes": size, "whole": whole}}))
""")
    return [{"case": "重开同一张单还是同一份、本人搜得到、别人拿令牌取不到；服务端自己用的照旧整张", "seen": out,
             "ok": out["same"] and out["mine"] == [params["target_code"]] and out["other"] == {"expired": True} and out["whole"] == COUNT + 1}]
