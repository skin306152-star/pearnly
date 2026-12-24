"""流程用例：Cowork 录入编辑页「提交」弹窗里选项多的题到服务端按页搜（12-22）。

原来物料表整张下发、在浏览器里筛，而且只给前 5000 件、科目只给前 2000 个，超出的选不到也不提示。
造数据沿用 `cowork_operator_lib`（本流程自己的连接名、账套键与公司税号）：这份账套报上来 5200 件物料；一张销售税票，一行服务，
票面品名在账套里没有。不连 Express、不发 LINE、不调模型。
1. 打开这张，点页头「提交」：弹窗里物料题是原生 Autocomplete，拿到的选项不到 20 条；点开下拉最后一项是「新建」；
2. 打第 5150 件的编码：下拉里有它；过期后再打字，页面自己重新取一次接着搜，不出错误提示；
3. 点它、按「保存」：这份账套记下的就是它；
4. 另一张进项库存票：同税号 40 个供应商档、账套 120 个仓，两题各自打编号搜到排在后面的、选得上。
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cowork_operator_lib import BASE, CLEANUP, LABEL, TAX  # noqa: E402
from choice_search_lib import JS as SEARCH  # noqa: E402
from desk_list import ACTION  # noqa: E402
from erp_lib import JS, js_value  # noqa: E402

TITLE = "Cowork 提交弹窗选项多的题：5200 件物料到服务端按页搜、排在 5000 件以后的也选得到、过期自己续（电脑 / 手机）"
MY_LABEL = "Flow intake choice search"
MY_TAX = "0994000777045"
BUYER_TAX = "0994000777046"  # 编造（实验室专用号段）
LINE = "Flow install service"
COUNT, TARGET = 5200, 5150   # 原来只下发前 5000 件，第 5001 件起选不到也不说


def _code(i):
    return f"CS{i:05d}"


def _mine(snippet: str) -> str:
    return (snippet.replace(LABEL, MY_LABEL).replace("FLOWOP", "FLOWCS").replace("flowop", "flowcs")
            .replace(TAX, MY_TAX))


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    out = lab.python(manifest["site"], _mine(CLEANUP + BASE) + f"""
row = frappe.get_doc("Cowork ERP Connection", conn["name"])
pool.put_facts(row, "flowcs", {{"reported_customers": [],
    # 同税号 40 个供应商档（各分店）
    "reported_suppliers": [{{"code": f"V{{i:03d}}", "name": f"ผู้ขาย {{i:03d}}", "tax_id": "0107561000013", "branch": f"{{i:05d}}"}} for i in range(1, 41)], "reported_products": [{{"code": f"CS{{i:05d}}", "name": f"สินค้าค้นหา ลำดับ {{i:05d}}", "kind": "stock" if i % 2 else "non_stock"}}
                                                                   for i in range(1, {COUNT} + 1)] + [{{"code": "ICE01", "name": "Ice flow", "kind": "stock"}}],
    # 多仓账套一百多个仓（12-19 真机 NLTTEST 那种）
    "reported_warehouses": [{{"code": f"W{{i:03d}}", "name": f"คลัง {{i:03d}}", "used": "1", **({{"main": "1"}} if i == 1 else {{}})}} for i in range(1, 121)]}},
               device="lab", routine=False, now=frappe.utils.now_datetime())
fields = {{"direction": "sales", "seller_name": "Flow Operator Co", "seller_tax": {MY_TAX!r}, "buyer_name": "Flow buyer",
          "buyer_tax": {BUYER_TAX!r}, "subtotal": "100", "vat": "7", "total_amount": "107", "date": period + "-01",
          "document_type": "tax_invoice", "invoice_number": "FLOW-CS-{tag}",
          "payment_status": "unpaid",  # 票面写明赊：没写明的销售税票要先问付款（12-23），这里只看物料题
          "items": [{{"name": {LINE!r}, "qty": "1", "price": "100", "subtotal": "100"}}]}}
pages = [{{"page_index": 1, "fields": fields}}]
made = storage.create_recognized(ws, pages, uuid4().hex, source="manual", confidence="high", ai_raw=pages)
storage.set_push_targets([made["name"]], conn["name"], "FLOWCS", "express")
# 第二张：进项库存行，物料对得上，要选「哪个供应商档」「进哪个仓」
stock = {{"direction": "purchase", "seller_name": "Flow seller", "seller_tax": "0107561000013", "buyer_tax": {MY_TAX!r}, "buyer_name": "Flow Operator Co",
         "subtotal": "100", "vat": "7", "total_amount": "107", "date": period + "-01", "document_type": "tax_invoice", "invoice_number": "FLOW-CSW-{tag}",
         "posting_kind": "stock", "items": [{{"name": "Ice flow", "qty": "1", "price": "100", "subtotal": "100", "posting_kind": "stock"}}]}}
pages = [{{"page_index": 1, "fields": stock}}]
place = storage.create_recognized(ws, pages, uuid4().hex, source="manual", confidence="high", ai_raw=pages)
storage.set_push_targets([place["name"]], conn["name"], "FLOWCS", "express")
application.save_choices(place["name"], conn["name"], "FLOWCS", json.dumps([{{"kind": "payment", "subject": "purchase|0107561000013", "value": "credit", "label": "Flow seller"}}]))
frappe.db.commit()
print(json.dumps({{"connection": conn["name"], "ticket": made["name"], "place": place["name"]}}, default=str))
""")
    return {**out, "cases": []}


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], _mine(CLEANUP) + "\nprint(json.dumps(cleanup()))")


DOCUMENT = "pearnly_cowork.push.application.api.choices"
# 弹窗里到服务端搜的题；一个弹窗里有几题时按题名认（window.__want，没给就第一题）
FIELD = ("const longs=()=>{const d=window.__choice; return d?Object.values(d.fields_dict).filter(f=>/^c\\d+$/.test(f.df.fieldname)&&f.df.fieldtype==='Autocomplete'):[];};"
         "const field=()=>longs().find(f=>!window.__want||f.df.label.includes(window.__want));")


def _open_and_submit(record):
    return JS + ACTION + f"""
frappe.pearnly.intake_choice=null;
frappe.set_route('pearnly-intake', 'new', {record});
await until(()=>frappe.get_route()[2]==={record}&&all('.page-head .primary-action, .page-head .btn-primary')[0], 25000); await idle(); await sleep(800);
const via=await action(__('Submit')); if(!via) return {{error:'no Submit button', head: all('.page-head button').map(b=>b.innerText.trim())}};
const dialog=await until(()=>cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict&&cur_dialog, 30000);
if(!dialog) return {{via, error:'no choice dialog'}};
window.__choice=dialog;
""" + FIELD + """
const f=field();
return {via, title: dialog.title||'', say: f?'':dialog.$body.text().trim().slice(0,300), type: f&&f.df.fieldtype, offered: f&&(f.df.options||[]).length, value: f&&f.get_value()};"""


def steps(params, camera_code=None):
    record, code = js_value(params["ticket"]), json.dumps(_code(TARGET))
    lib = FIELD + SEARCH
    return [
        {"name": "仓库与供应商题", "js": _open_and_submit(js_value(params["place"])).replace("return {via, title", "return {via, labels: longs().map(x=>x.df.label), title")},
        {"name": "供应商题", "shot": True, "file": "0-party", "js": lib + "window.__want='供应商'; const open=await typeIn(''); const list=await typeIn('V037'); "
         "const tax=await typeIn('00038'); await typeIn('V037'); const got=await pick('V037'); return {open: open.length, last: open.at(-1), list, tax, ...got};"},
        {"name": "仓库题", "shot": True, "file": "0-warehouse", "js": lib + "window.__want='仓库'; const open=await typeIn(''); const list=await typeIn('W115'); const got=await pick('W115'); "
         "window.__want=''; window.__choice.hide(); for(let k=0;k<40&&!(cur_dialog&&cur_dialog!==window.__choice&&cur_dialog.display);k++) await pause(250); if(cur_dialog&&cur_dialog.display) cur_dialog.hide(); await pause(500); return {open: open.length, list, ...got};"},
        {"name": "点提交", "js": _open_and_submit(record)},
        {"name": "点开下拉", "shot": True, "file": "1-open", "js": lib + "const list=await typeIn(''); return {first:list[0], last:list.at(-1), n:list.length};"},
        {"name": "按编码搜", "shot": True, "file": "2-code", "js": lib + f"const list=await typeIn({code}); return {{list:list.slice(0,5), last:list.at(-1)}};"},
        # 上一步打的是完整编码，离开输入框就算选定，弹窗会按它问一次还要补什么题（12-23）：先让这一次落稳，下面只数过期重取
        {"name": "过期后再搜", "js": lib + "field().$input[0].blur(); await pause(800); for(let k=0;k<40&&$.active;k++) await pause(250);"
         f"window.__pages.expire=1; const at=window.__pages.calls.length; const list=await typeIn({code});"
         f"return {{list:list.slice(0,5), reread:window.__pages.calls.slice(at).filter(m=>m==={json.dumps(DOCUMENT)}).length, message:document.querySelectorAll('.modal.show .msgprint').length}};"},
        {"name": "选上并保存", "shot": True, "file": "3-saved", "js": lib + f"const got=await pick({code}); window.__choice.get_primary_btn().click();"
         "for(let k=0;k<60&&window.__choice.display;k++) await pause(500); return {...got, closed:!window.__choice.display};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    shown, first, found, renewed, picked = (by.get(k) or {} for k in ("点提交", "点开下拉", "按编码搜", "过期后再搜", "选上并保存"))
    code = _code(TARGET)
    has = lambda seen: any(code in row for row in seen.get("list") or [])
    asked, party, place = by.get("仓库与供应商题") or {}, by.get("供应商题") or {}, by.get("仓库题") or {}
    return [
        {"case": "同税号 40 个供应商档：点开列一页、「新建」在末尾，打编号搜到第 37 个、打分店号也搜得到，选得上", "seen": {"asked": asked, **party},
         "ok": party.get("value") == "V037" and party.get("open") == 21 and "新建" in str(party.get("last"))
         and any("V037" in row for row in party.get("list") or []) and any("V038" in row for row in party.get("tax") or [])},
        {"case": "120 个仓：点开列一页，打编号搜到第 115 个、选得上", "seen": place,
         "ok": place.get("value") == "W115" and place.get("open") == 20 and len(place.get("list") or []) == 1},
        {"case": "点「提交」：物料题是原生 Autocomplete、不预选，选项不整张下发（弹窗拿到的不到 20 条）", "seen": shown,
         "ok": shown.get("type") == "Autocomplete" and 0 < (shown.get("offered") or 0) < 20 and not shown.get("value")},
        {"case": "点开下拉：先列物料，「新建」在末尾看得到", "seen": first,
         "ok": _code(1) in str(first.get("first")) and "新建" in str(first.get("last")) and first.get("n") == 21},
        {"case": f"打第 {TARGET} 件的编码（原来 5000 件以后选不到）：下拉里有它，「新建」仍在末尾", "seen": found,
         "ok": has(found) and "新建" in str(found.get("last"))},
        {"case": "服务端留的选项过期后再打字：页面自己重新取一次接着搜到，不出错误提示", "seen": renewed,
         "ok": has(renewed) and renewed.get("reread") == 1 and renewed.get("message") == 0},
        {"case": "点它、按「保存」：弹窗收起", "seen": picked, "ok": picked.get("value") == code and picked.get("closed") is True},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
rows = frappe.get_all("Cowork Express Choice", filters={{"connection": {params['connection']!r}, "kind": "item"}},
                      fields=["subject", "value"], limit_page_length=20)
from pearnly_core.write_precheck import choice_pages
from pearnly_cowork.push.application import api
frappe.db.delete("Cowork Express Choice", {{"connection": {params['connection']!r}, "kind": "item"}})
frappe.db.commit()
frappe.set_user("admin@cowork.regression")
item = next(i for i in api.choices({params['ticket']!r}, {params['connection']!r}, "flowcs", options="page")["needed"] if i["kind"] == "item")
size = len(frappe.cache.get_value(choice_pages._data_key(item["choice_token"])))
print(json.dumps({{"rows": rows, "bytes": size}}, default=str))
""")
    return [{"case": "记下的就是点的那一件", "saved": got, "ok": [row["value"] for row in got.get("rows") or []] == [_code(TARGET)]}]
