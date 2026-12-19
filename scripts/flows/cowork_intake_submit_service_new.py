"""流程用例：Cowork 录入编辑页「提交」，销售服务行对不上出物料题，选「新建」下面不出「允许负库存」（12-19 真机 B6）。

真机所见：销售服务行那一题（`express_rules.push.choices._sales_service_lines`）答「新建」建的是非库存服务品（STKTYP 3），卡上却出了
「允许负库存」勾选框，勾了也写不进（NEGALLOW 只在库存品上）。改后题上标 ``no_negallow``，网页 / CC 卡 / LINE 都不出这一项。

造数据沿用 `cowork_operator_lib`（换成本流程自己的连接名、账套键与公司税号）：这份账套报上来一件非库存品、一件库存品，名字都和票面
那一行对不上；一张销售税票，一行服务（票面品名在账套里没有）。记账画像没上报指纹，按非库存走（`posting_profile.infer_profile`）。
1. 打开这张，点页头「提交」：弹窗里有这一行的物料题，选项里有「新建」，不预选；
2. 选「新建」：弹窗里没有「允许负库存」勾选框（字段 ``n<序号>`` 不存在，也看不见）；关掉弹窗，不保存。
verify：这份账套没记下任何「允许负库存」答案。不连 Express、不发 LINE、不调模型。
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cowork_operator_lib import BASE, CLEANUP, LABEL, TAX  # noqa: E402
from desk_list import ACTION  # noqa: E402
from erp_lib import JS, js_value  # noqa: E402

TITLE = "Cowork 录入编辑页提交：销售服务行选「新建」下面不出「允许负库存」（12-19 真机 B6）"
MY_LABEL = "Flow intake service new"
MY_TAX = "0994000777043"
BUYER_TAX = "0994000777044"  # 编造（实验室专用号段）
LINE = "Flow install service"
# 编造：账套里一件非库存品、一件库存品，名字都和票面那一行对不上
PRODUCTS = [{"code": "SRV01", "name": "Flow existing service", "kind": "non_stock"},
            {"code": "STK01", "name": "Flow stock item", "kind": "stock"}]


def _mine(snippet: str) -> str:
    return (snippet.replace(LABEL, MY_LABEL).replace("FLOWOP", "FLOWSN").replace("flowop", "flowsn")
            .replace(TAX, MY_TAX))


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    out = lab.python(manifest["site"], _mine(CLEANUP + BASE) + f"""
row = frappe.get_doc("Cowork ERP Connection", conn["name"])
pool.put_facts(row, "flowsn", {{"reported_customers": [], "reported_suppliers": [], "reported_products": {PRODUCTS!r}}},
               device="lab", routine=False, now=frappe.utils.now_datetime())
fields = {{"direction": "sales", "seller_name": "Flow Operator Co", "seller_tax": {MY_TAX!r}, "buyer_name": "Flow buyer",
          "buyer_tax": {BUYER_TAX!r}, "subtotal": "100", "vat": "7", "total_amount": "107", "date": period + "-01",
          "document_type": "tax_invoice", "invoice_number": "FLOW-SN-{tag}",
          "items": [{{"name": {LINE!r}, "qty": "1", "price": "100", "subtotal": "100"}}]}}
pages = [{{"page_index": 1, "fields": fields}}]
made = storage.create_recognized(ws, pages, uuid4().hex, source="manual", confidence="high", ai_raw=pages)
storage.set_push_targets([made["name"]], conn["name"], "FLOWSN", "express")
frappe.db.commit()
print(json.dumps({{"connection": conn["name"], "ticket": made["name"]}}, default=str))
""")
    return {**out, "cases": []}


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], _mine(CLEANUP) + "\nprint(json.dumps(cleanup()))")


DIALOG = """
const fields_of=d=>Object.values(d.fields_dict).map(f=>({name: f.df.fieldname, type: f.df.fieldtype, label: f.df.label,
  value: f.get_value?.(), shown: !!(f.$wrapper&&f.$wrapper.is(':visible')),
  options: (f.df.options||[]).map?.(o=>typeof o==='string'?o:o.value)||[]}));
"""


def _open_and_submit(record):
    return JS + ACTION + DIALOG + f"""
frappe.pearnly.intake_choice=null;
frappe.set_route('pearnly-intake', 'new', {record});
await until(()=>frappe.get_route()[2]==={record}&&all('.page-head .primary-action, .page-head .btn-primary')[0], 25000); await idle(); await sleep(800);
const via=await action(__('Submit')); if(!via) return {{error:'no Submit button', head: all('.page-head button').map(b=>b.innerText.trim())}};
const dialog=await until(()=>cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict&&cur_dialog, 30000);
if(!dialog) return {{via, error:'no choice dialog'}};
window.__service_new=dialog;
return {{via, title: dialog.title||'', fields: fields_of(dialog)}};"""


PICK_NEW = JS + DIALOG + """
const dialog=window.__service_new; if(!dialog||!dialog.display) return {error:'no choice dialog'};
const item=fields_of(dialog).find(f=>/^c\\d+$/.test(f.name||'')&&(f.options||[]).includes('__new__'));
if(!item) return {error:'no item question', fields: fields_of(dialog)};
await dialog.set_value(item.name, '__new__'); await sleep(500);
const after=fields_of(dialog);
const checks=after.filter(f=>f.type==='Check');
const out={item: item.name, before: item.value, checks, fields: after};
dialog.hide(); await sleep(300);
return out;"""


def steps(params, camera_code=None):
    record = js_value(params["ticket"])
    return [
        {"name": "点提交", "shot": True, "file": "1-item", "js": _open_and_submit(record)},
        {"name": "选新建", "shot": True, "file": "2-new-no-negallow", "js": PICK_NEW},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    shown, picked = by.get("点提交") or {}, by.get("选新建") or {}
    item = next((f for f in shown.get("fields") or [] if (f.get("options") or []) and "__new__" in f["options"]), {})
    return [
        {"case": "点「提交」：弹窗里有这一行销售服务行的物料题，选项里有「新建」、不预选", "seen": shown,
         "ok": bool(shown.get("via")) and bool(item) and not item.get("value")},
        {"case": "选「新建」：弹窗里没有「允许负库存」勾选框（新建的是非库存服务品，勾了写不进）", "seen": picked,
         "ok": picked.get("item") == item.get("name") and not picked.get("checks") and not picked.get("error")},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
rows = frappe.get_all("Cowork Express Choice", filters={{"connection": {params['connection']!r}, "kind": "negallow"}},
                      fields=["subject", "value"], limit_page_length=20)
print(json.dumps({{"negallow": rows}}, default=str))
""")
    rows = got.get("negallow") or []
    return [{"case": "这份账套没记下「允许负库存」答案（弹窗关掉没保存，也没有那一项可答）", "saved": rows, "ok": not rows}]
