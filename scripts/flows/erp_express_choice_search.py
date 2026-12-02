"""流程用例：ERP 单据 Express 弹窗里选项多的题按服务端分页搜索、「新建」总在最前（12-02 三星真机：物料题 887 项，「สร้างใหม่」排最后，
手机下拉只显示前 99 项、打字也筛不出来，选不到「新建」）。

准备：给一份测试账套写 150 个库存品（`facts.save`），开一张采购单提交后把它停成「物料要人选」（``ledger_needed`` 一项 ``item``，
账套就是这份），同写账规则停在选择题时单据上的样子。
- 打开单据点「Express」：物料一项是原生 Autocomplete，弹窗首屏下拉第一项就是「新建」（中文界面显示「新建」，不是泰文、不是码）；
  下拉的选项来自服务端（页面请求了 `express.api.choice_options`），不再整张塞进浏览器（弹窗拿到的选项不到 20 条）；
- 打第 130 个物料的编码、再打它的名称：下拉里有它，「新建」仍在最前；
- 电脑与手机宽度都跑。
收尾作废这张单、删掉测试账套那份事实文件。
"""
from __future__ import annotations

import hashlib
import json
import uuid

from desk_list import ACTION, IDLE
from erp_lib import void_documents

TITLE = "ERP Express 弹窗选项多的题：服务端分页搜索、「新建」总在最前（电脑 / 手机）"
API = "pearnly_erp_portal.express.api.choice_options"
COUNT = 150
TARGET = 130   # 排在第 100 名以后的那一个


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
    hook = ("window.__calls=[]; const _ajax=$.ajax; $.ajax=function(o){ if(o&&String(o.url||'').includes(API)) "
            "window.__calls.push(String(o.type||o.method||'GET').toUpperCase()); return _ajax.apply(this, arguments); };").replace(
        "API", json.dumps(API))
    # 下拉里此刻显示的各项（文字）；物料那一格的输入框
    lib = (IDLE + "const pause=ms=>new Promise(r=>setTimeout(r,ms));"
           "const field=()=>cur_dialog&&cur_dialog.fields_dict.pick_0;"
           "const shown=()=>[...(field()?.$wrapper[0].querySelectorAll('.awesomplete ul li')||[])].filter(li=>li.offsetParent!==null||li.getClientRects().length)"
           ".map(li=>(li.innerText||'').trim());"
           # 打字后等服务端那一页画出来：下拉内容变了（或首屏从无到有）再读，最多 10 秒（负载高时回得慢，不拿上一次的旧列表当结果）
           "const typeIn=async t=>{const f=field(); const before=JSON.stringify(shown()); f.$input.focus(); f.$input.val(t);"
           "f.$input[0].dispatchEvent(new Event('input',{bubbles:true}));"
           "for(let k=0;k<40;k++){await pause(250); const now=shown(); if(now.length&&JSON.stringify(now)!==before) break;} await pause(400); return shown();};")
    doc = json.dumps(params["doc"])
    return [
        {"name": "打开弹窗", "js": lib + "await idle();"
         f"frappe.set_route('pearnly-purchase', {doc}); for(let k=0;k<80&&!document.querySelector('.page-head .page-title');k++) await pause(250); await idle();"
         + hook + ACTION +
         "const via=await action('Express'); if(!via) return {button:false};"
         "for(let k=0;k<80&&!(window.cur_dialog&&cur_dialog.$wrapper.is(':visible'));k++) await pause(250); await idle();"
         "const f=field(); if(!f) return {button:true, field:false, body:(cur_dialog?.$body.text()||'').slice(0,200)};"
         "return {button:true, field:true, type:f.df.fieldtype, offered:(f.df.options||[]).length};"},
        {"name": "首屏下拉", "shot": True, "file": "1-open", "js": lib + "const list=await typeIn(''); return {list:list.slice(0,5), n:list.length, calls:window.__calls};"},
        {"name": "按编码搜", "shot": True, "file": "2-code", "js": lib + f"const list=await typeIn({json.dumps(params['target_code'])}); return {{list:list.slice(0,5), n:list.length}};"},
        {"name": "按名称搜", "js": lib + f"const list=await typeIn({json.dumps(params['target_name'][-12:])}); return {{list:list.slice(0,5), n:list.length}};"},
        {"name": "关弹窗", "js": "cur_dialog&&cur_dialog.hide(); return 1;"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    opened, first, by_code, by_name = (by.get(k) or {} for k in ("打开弹窗", "首屏下拉", "按编码搜", "按名称搜"))
    code = params["target_code"]
    return [
        {"case": "单据 Express 弹窗：物料题是原生 Autocomplete，选项不再整张下发（弹窗拿到的不到 20 条）",
         "seen": opened, "ok": opened.get("field") is True and opened.get("type") == "Autocomplete" and 0 < (opened.get("offered") or 0) < 20},
        {"case": "首屏下拉第一项就是「新建」（中文界面），选项来自服务端搜索接口",
         "seen": first, "ok": (first.get("list") or [None])[0] == "新建" and len(first.get("calls") or []) >= 1},
        {"case": f"打第 {TARGET} 个物料的编码：下拉里有它，「新建」仍在最前",
         "seen": by_code, "ok": (by_code.get("list") or [None])[0] == "新建" and any(code in row for row in by_code.get("list") or [])},
        {"case": f"打第 {TARGET} 个物料的名称：下拉里有它",
         "seen": by_name, "ok": any(code in row for row in by_name.get("list") or [])},
    ]


def verify(lab, manifest, params, camera_code=None):
    """提交前弹窗同一套（`api.preflight(paged_options=1)` 经 `api.paged`）：服务端直接量 —— 选项多的项只下发「新建」与预选、带令牌；
    令牌只认本人（换个人取回空）；打字时「新建」不被筛掉、在最前；少的项照旧整张。"""
    out = lab.python(manifest["site"], f"""
from pearnly_erp_portal.express import api
frappe.set_user("purchase@erp.regression")
rows = [{{"code": "C%03d" % i, "name": "ชื่อ %03d" % i}} for i in range(1, 121)] + [{{"code": "__new__", "name": ""}}]
big = api.paged([{{"kind": "item", "subject": "s", "options": rows, "current": "C050"}}])[0]
small = api.paged([{{"kind": "payment", "subject": "s", "options": rows[:5]}}])[0]
mine = api.choice_options(big["choice_token"], "C11")
first = api.choice_options(big["choice_token"], "")
frappe.set_user("sales@erp.regression")
other = api.choice_options(big["choice_token"], "")
print(json.dumps({{"offered": [r["code"] for r in big["options"]], "token": bool(big.get("choice_token")), "small": len(small["options"]),
                  "small_token": bool(small.get("choice_token")), "mine": [r["value"] for r in mine], "first": [r["value"] for r in first][:3],
                  "first_n": len(first), "other": len(other)}}))
""")
    return [{"case": "提交前弹窗同一套：多的项只下发「新建」与预选并带令牌、少的照旧整张；打字搜「新建」仍在最前；一页 21 条（新建 + 20）；别人拿令牌取回空",
             "seen": out,
             "ok": out["offered"] == ["__new__", "C050"] and out["token"] and out["small"] == 5 and not out["small_token"]
             and out["mine"][:1] == ["__new__"] and set(out["mine"][1:]) == {"C110", "C111", "C112", "C113", "C114", "C115", "C116", "C117", "C118", "C119"}
             and out["first"][:2] == ["__new__", "C001"] and out["first_n"] == 21 and out["other"] == 0}]
