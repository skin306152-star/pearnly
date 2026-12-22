"""流程用例：Cowork 录入编辑页「提交」，票面没写单位的新物料让人选一次单位（用户 12-22「让人选一次」）。

造数据沿用 `cowork_operator_lib`（换成本流程自己的连接名、账套键与公司税号）：这份账套报来一件库存品、单位表两个单位；一张进项票两行
库存物料，账套里都没有：一行没写单位，一行写了单位表里有的「กล่อง」。
1. 点页头「提交」：弹窗里两行各一道物料题；没写单位的那行紧跟一道单位题、还没显示（物料没选「新建」），写了单位的那行没有单位题；
2. 两行选「新建」：单位题显示出来、必填、选项是整张单位表、不预选；选单位、保存 → 弹窗收起，不再问第二次；
verify：答案按这一行记下；按此刻的内容再准备，载荷里没写单位的那行带选的单位码、写了的那行不带键。不连 Express、不发 LINE、不调模型。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cowork_intake_submit_service_new import DIALOG, _open_and_submit  # noqa: E402
from cowork_operator_lib import BASE, CLEANUP, LABEL, SELLER_TAX, SUBJECT, TAX  # noqa: E402
from erp_lib import JS, js_value  # noqa: E402

TITLE = "Cowork 录入编辑页提交：没写单位的新物料，物料题与单位题一次问完，选的单位随载荷带出（12-22）"
MY_LABEL = "Flow intake new item unit"
MY_TAX = "0994000777051"
BARE, BOXED = "Flow new item without unit", "Flow new item in boxes"
PRODUCTS = [{"code": "STK01", "name": "Flow stock item", "kind": "stock"}]
UNITS = [{"code": "ชน", "name": "ชิ้น", "short": "ชิ้น"}, {"code": "กล", "name": "กล่อง", "short": "กล่อง"}]
GROUPS = [{"acccod": "ST01", "desc": "Stock", "fit": True, "used_by": 1}]


def _mine(snippet: str) -> str:
    return (snippet.replace(LABEL, MY_LABEL).replace("FLOWOP", "FLOWNU").replace("flowop", "flownu")
            .replace(TAX, MY_TAX))


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    out = lab.python(manifest["site"], _mine(CLEANUP + BASE) + f"""
row = frappe.get_doc("Cowork ERP Connection", conn["name"])
pool.put_facts(row, "flownu", {{"reported_customers": [], "reported_suppliers": [], "reported_products": {PRODUCTS!r},
    "reported_units": {UNITS!r}, "reported_stock_acc_groups": {GROUPS!r},
    "reported_accounts": [{{"code": c, "name": c}} for c in ("A", "V", "P", "S", "O", "R", "5300")]}},
               device="lab", routine=False, now=frappe.utils.now_datetime())
fields = {{"direction": "purchase", "seller_name": "Flow seller", "seller_tax": {SELLER_TAX!r}, "buyer_tax": {MY_TAX!r},
          "buyer_name": "Flow Operator Co", "subtotal": "300", "vat": "21", "total_amount": "321", "date": period + "-01",
          "document_type": "tax_invoice", "invoice_number": "FLOW-NU-{tag}",
          "items": [{{"name": {BARE!r}, "qty": "1", "price": "100", "subtotal": "100", "posting_kind": "stock"}},
                    {{"name": {BOXED!r}, "qty": "2", "unit": "กล่อง", "price": "100", "subtotal": "200", "posting_kind": "stock"}}]}}
pages = [{{"page_index": 1, "fields": fields}}]
made = storage.create_recognized(ws, pages, uuid4().hex, source="manual", confidence="high", ai_raw=pages)
storage.set_push_targets([made["name"]], conn["name"], "FLOWNU", "express")
application.save_choices(made["name"], conn["name"], "FLOWNU", json.dumps([
    {{"kind": "payment", "subject": {SUBJECT!r}, "value": "credit", "label": "Flow seller"}}]))
frappe.db.commit()
print(json.dumps({{"connection": conn["name"], "ticket": made["name"]}}, default=str))
""")
    return {**out, "cases": []}


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], _mine(CLEANUP) + "\nprint(json.dumps(cleanup()))")


PICK = JS + DIALOG + """
const dialog=window.__service_new; if(!dialog||!dialog.display) return {error:'no choice dialog'};
const before=fields_of(dialog);
for(const item of before.filter(f=>(f.options||[]).includes('__new__'))) await dialog.set_value(item.name, '__new__');
await sleep(700);
const shown=fields_of(dialog); const unit=shown.find(f=>(f.options||[]).includes('กล'));
if(!unit) return {error:'no unit question', before, shown};
const required=!!dialog.fields_dict[unit.name].df.reqd;
await dialog.set_value(unit.name, 'กล'); await sleep(300);
dialog.get_primary_btn().click();
await until(()=>!dialog.display, 20000); await sleep(4000);
const again=cur_dialog&&cur_dialog.display&&cur_dialog!==dialog?fields_of(cur_dialog):null;
return {before: before.find(f=>f.name===unit.name), unit, required, order: shown.map(f=>f.name), closed: !dialog.display, again};"""


def steps(params, camera_code=None):
    return [{"name": "点提交", "shot": True, "file": "1-item", "js": _open_and_submit(js_value(params["ticket"]))},
            {"name": "选新建与单位", "shot": True, "file": "2-saved", "js": PICK}]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    shown, picked = by.get("点提交") or {}, by.get("选新建与单位") or {}
    items = [f for f in shown.get("fields") or [] if "__new__" in (f.get("options") or [])]
    units = [f for f in shown.get("fields") or [] if "กล" in (f.get("options") or [])]
    unit = picked.get("unit") or {}
    return [
        {"case": "弹窗里两道物料题；只有没写单位的那行带单位题，物料没选「新建」时不显示", "seen": shown.get("fields"),
         "ok": len(items) == 2 and len(units) == 1 and not units[0].get("shown")},
        {"case": "选「新建」后单位题显示、必填、列整张单位表、不预选", "seen": picked,
         "ok": bool(unit.get("shown")) and picked.get("required") and not unit.get("value")
         and [code for code in unit.get("options") or [] if code] == ["ชน", "กล"]},
        {"case": "选完保存：弹窗收起，不再问第二次", "seen": picked, "ok": bool(picked.get("closed")) and not picked.get("again")},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from pearnly_cowork.push.application import service as application
frappe.set_user("admin@cowork.regression")
rows = frappe.get_all("Cowork Express Choice", filters={{"connection": {params['connection']!r}, "kind": "unit"}},
                      fields=["subject", "value"], limit_page_length=20)
records = frappe.get_all("Cowork Push Record", filters={{"connection": {params['connection']!r}}},
                         fields=["status", "reason", "payload_json"], order_by="creation desc", limit_page_length=5)
last = json.loads(records[0].payload_json or "{{}}") if records else {{}}
print(json.dumps({{"units": rows, "records": [[r.status, r.reason] for r in records], "version": last.get("payload_version"),
                  "lines": [[i.get("name"), i.get("unit"), i.get("unit_code")] for i in last.get("items") or []]}}, default=str))
""")
    return [
        {"case": "单位按这一行记下", "saved": got["units"],
         "ok": [row["value"] for row in got["units"]] == ["กล"] and got["units"][0]["subject"].startswith("purchase|")},
        {"case": "载荷：没写单位的那行带选的单位码，写了单位的那行不带键", "saved": got,
         "ok": [line[2] for line in got["lines"]] == ["กล", None] and got["version"] == 21},
    ]
