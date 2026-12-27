"""流程用例：Cowork 已有物料、票面单位不是它的单位（用户 12-23「程序无法 100% 决定的事，在写入前一定要交给人」，D-44）。

造数据沿用 `cowork_operator_lib`（换成本流程自己的连接名、账套键与公司税号）：这份账套报来一件库存品（库存单位 ชิ้น，销售 / 采购包装 แพ็ค × 7）、
单位表五个单位；进项、销项各几张票，票面写「2 โหล」「2 ลัง」这些它没有的单位。
1. 网页（采购一张、销售一张）点页头「提交」：单位题列它的两个单位加两个写明方向的「填换算」、不预选；选了才出数字框；填 12、保存 → 弹窗收起，不问第二次；
2. LINE（产品自己的出题函数，不发 LINE）：同一道题，点「1 ลัง = ? ชิ้น」、打 24 → 这张出卡；另一张同单位的不再问；
3. CC（写账前置判定接口）：同一道题，选包装单位；
4. 没人在场（文件夹定时任务的取题与推送）：没记过的单位不停、照票面；记过的带上换算。
verify：答案按「方向 × 物料 × 票面单位」记下；各张写账件的数量、单位、换算、行金额；同一份交给旧版电脑是个数、交给新版是票面的。
不连 Express、不发 LINE、不调模型。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cowork_intake_submit_service_new import DIALOG, _open_and_submit  # noqa: E402
from cowork_operator_lib import BASE, CLEANUP, LABEL, SELLER_TAX, TAX  # noqa: E402
from erp_lib import JS, js_value  # noqa: E402

TITLE = "Cowork：已有物料、票面单位对不上，网页 / LINE / CC 问一次并记住，定时任务照写不停，换算带进写账件（12-23）"
MY_LABEL = "Flow intake known unit"
MY_TAX = "0994000777061"
NAME = "Flow item sold in pieces"
PRODUCTS = [{"code": "STK01", "name": NAME, "kind": "stock", "unit": "ชน", "sale_unit": "พค", "sale_factor": "7", "purchase_unit": "พค",
             "purchase_factor": "7"}]
UNITS = [{"code": "ชน", "name": "ชิ้น"}, {"code": "พค", "name": "แพ็ค"}, {"code": "หล", "name": "โหล"}, {"code": "ลง", "name": "ลัง"},
         {"code": "ถง", "name": "ถุง"}]
GROUPS = [{"acccod": "ST01", "desc": "Stock", "fit": True, "used_by": 1}]
SIDES = ("purchase", "sales")


def _mine(snippet: str) -> str:
    return (snippet.replace(LABEL, MY_LABEL).replace("FLOWOP", "FLOWKU").replace("flowop", "flowku")
            .replace(TAX, MY_TAX))


HEAD = """
import copy
from datetime import datetime, timezone
from pearnly_core.express_rules.push import desktop_units
from pearnly_core.write_precheck import contracts as card, line_ask
from pearnly_cowork.assistant import precheck_source
from pearnly_cowork.connections import service as connections
from pearnly_cowork.line import ask
from pearnly_cowork.push.application import service as application
from pearnly_cowork.history import storage
from uuid import uuid4
frappe.set_user("admin@cowork.regression")
frappe.conf.pearnly_cowork_erp_push_enabled = True
def units_of(needed):
    return [[item["subject"], [row.get("code") for row in item.get("options") or []]] for item in needed if item.get("kind") == "unit"]
def needed(name, **more):
    view = application.choices_view(name, CONN, "FLOWKU", **more)
    frappe.db.rollback()
    return view["needed"]
def line_of(name, **more):
    doc = storage.read(name)
    result = application.prepare(name, CONN, uuid4().hex, doc.record_version, connections.detail(CONN)["revision"], "FLOWKU", **more)
    payload = json.loads(frappe.db.get_value("Cowork Push Record", result["name"], "payload_json") or "{}") if result.get("name") else {}
    frappe.db.rollback()
    item = (payload.get("items") or [{}])[0]
    seen = lambda row: [row.get(key) for key in ("qty", "unit", "factor", "unit_code", "unit_price", "amount")]
    return {"status": result.get("status"), "reason": result.get("reason"), "line": seen(item),
            "old": seen((desktop_units.for_desktop(payload, 26).get("items") or [{}])[0]),
            "new": seen((desktop_units.for_desktop(payload, 28).get("items") or [{}])[0])}
"""


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    out = lab.python(manifest["site"], _mine(CLEANUP + BASE) + f"""
row = frappe.get_doc("Cowork ERP Connection", conn["name"])
pool.put_facts(row, "flowku", {{"reported_customers": [{{"code": "C1", "name": "Flow buyer", "tax_id": {SELLER_TAX!r}, "branch": "00000"}}],
    "reported_suppliers": [{{"code": "S1", "name": "Flow seller", "tax_id": {SELLER_TAX!r}, "branch": "00000"}}],
    "reported_products": {PRODUCTS!r}, "reported_units": {UNITS!r}, "reported_stock_acc_groups": {GROUPS!r},
    "reported_accounts": [{{"code": c, "name": c}} for c in ("A", "V", "P", "S", "O", "R", "5300")]}},
               device="lab", routine=False, now=frappe.utils.now_datetime())
def ticket(direction, number, unit):
    mine, other = ("seller", "buyer") if direction == "sales" else ("buyer", "seller")
    fields = {{"direction": direction, mine + "_name": "Flow Operator Co", mine + "_tax": {MY_TAX!r}, other + "_name": "Flow " + other,
              other + "_tax": {SELLER_TAX!r}, "subtotal": "240", "vat": "16.8", "total_amount": "256.8", "date": period + "-01",
              "document_type": "tax_invoice", "invoice_number": number,
              "items": [{{"name": {NAME!r}, "qty": "2", "unit": unit, "price": "120", "subtotal": "240", "posting_kind": "stock"}}]}}
    pages = [{{"page_index": 1, "fields": fields}}]
    made = storage.create_recognized(ws, pages, uuid4().hex, source="manual", confidence="high", ai_raw=pages)
    storage.set_push_targets([made["name"]], conn["name"], "FLOWKU", "express")
    return made["name"]
out = {{"connection": conn["name"]}}
for direction in {SIDES!r}:
    names = {{key: ticket(direction, f"FLOW-KU-{{direction[0]}}-{{key}}-{tag}", unit) for key, unit in (
        ("web", "โหล"), ("again", "โหล"), ("line", "ลัง"), ("cc", "ถุง"), ("alone", "ม้วน"))}}
    application.save_choices(names["web"], conn["name"], "FLOWKU", json.dumps([
        {{"kind": "payment", "subject": direction + "|{SELLER_TAX}", "value": "credit", "label": "Flow"}}]))
    out[direction] = names
frappe.db.commit()
print(json.dumps(out, default=str))
""")
    return {**out, "cases": []}


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], _mine(CLEANUP) + "\nprint(json.dumps(cleanup()))")


PICK = JS + DIALOG + """
const dialog=window.__service_new; if(!dialog||!dialog.display) return {error:'no choice dialog'};
const before=fields_of(dialog); const unit=before.find(f=>(f.options||[]).includes('factor'));
if(!unit) return {error:'no unit question', before};
const box=()=>fields_of(dialog).find(f=>f.name===unit.name+'_number');
const hidden=box();
await dialog.set_value(unit.name, 'factor'); await sleep(500);
const shown=box(); const required=!!dialog.fields_dict[shown.name].df.reqd;
await dialog.set_value(shown.name, 12); await sleep(300);
const typed=box()?.value;
return {title: dialog.title, unit, hidden, shown, required, typed};"""

SAVE = JS + DIALOG + """
const dialog=window.__service_new; dialog.get_primary_btn().click();
await until(()=>!dialog.display, 20000); await sleep(4000);
const again=cur_dialog&&cur_dialog.display&&cur_dialog!==dialog?fields_of(cur_dialog):null;
return {closed: !dialog.display, again};"""


def steps(params, camera_code=None):
    return [{"name": f"{side}：{name}", "shot": True, "file": f"{side}-{index}", "js": js} for side in SIDES for index, (name, js) in enumerate((
        ("点提交", _open_and_submit(js_value(params[side]["web"]))), ("选填换算", PICK), ("保存", SAVE)), 1)]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    out = []
    for side in SIDES:
        picked, saved = by.get(f"{side}：选填换算") or {}, by.get(f"{side}：保存") or {}
        unit, hidden, shown = (picked.get(key) or {} for key in ("unit", "hidden", "shown"))
        out += [
            {"case": f"{side}：单位题列这件物料的两个单位加两个方向的「填换算」，不预选", "seen": picked,
             "ok": [code for code in unit.get("options") or [] if code] == ["ชน", "พค", "per", "factor"] and not unit.get("value")},
            {"case": f"{side}：选「填换算」才出数字框、必填，填得进 12", "seen": picked,
             "ok": bool(hidden) and not hidden.get("shown") and bool(shown.get("shown")) and picked.get("required") and picked.get("typed") == 12},
            {"case": f"{side}：保存后弹窗收起，不问第二次", "seen": saved, "ok": bool(saved.get("closed")) and not saved.get("again")}]
    return out


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"CONN = {params['connection']!r}\n" + HEAD + f"""
def line_card(name):
    payload, ticket, messages = {{}}, {{"name": name, "card": {{"target": "Express"}}}}, []
    asking = ask._start(payload, ticket, messages)
    quick = (messages[-1].get("quickReply") or {{}}).get("items") or [] if messages else []
    return payload, asking, messages, [[item["action"].get("label"), item["action"].get("data") or ""] for item in quick]
def line_answers(name, typed):
    payload, asking, messages, buttons = line_card(name)
    out = {{"asking": asking, "buttons": [label for label, _data in buttons]}}
    entry = next((data for label, data in buttons if label.startswith("1 ลัง")), None)
    if not entry:
        return {{**out, "said": str(messages)[:600]}}
    said = []
    ask._settle(payload, line_ask.postback(payload, entry, user=frappe.session.user), said)
    out["prompt"] = len(said)
    ask._settle(payload, line_ask.text(payload, typed, user=frappe.session.user), said)
    frappe.db.commit()
    return {{**out, "left": bool((payload.get(ask.TICKETS) or {{}}).get("current")), "last": said[-1].get("type") if said else ""}}
out = {{}}
for side, names in {{side: params for side, params in {[(s, params[s]) for s in SIDES]!r}}}.items():
    company = precheck_source.line_ticket(names["cc"])["company"]
    row = {{"web": line_of(names["web"]), "again_asked": units_of(needed(names["again"])), "again": line_of(names["again"])}}
    row["line"], row["line_after"] = line_answers(names["line"], "24"), line_of(names["line"])
    row["line_again"] = line_card(names["line"])[1]
    judged = precheck_source.check(company, [names["cc"]])
    items = [item for doc in judged["documents"] for item in doc.get("items") or [] if item.get("kind") == "unit"]
    frappe.db.rollback()
    row["cc_asked"] = [[item["subject"], [[option.get("code"), bool(option.get("entry"))] for option in item["options"]]] for item in items]
    for wrong in ("หล", "factor", "factor:0"):
        try:
            precheck_source.remember(company, {{names["cc"]: [{{"kind": "unit", "subject": items[0]["subject"], "value": wrong}}]}})
            row.setdefault("wrong", []).append(wrong)
        except frappe.ValidationError:
            frappe.clear_messages()
        frappe.db.rollback()
    precheck_source.remember(company, {{names["cc"]: [{{"kind": "unit", "subject": items[0]["subject"], "value": "พค", "label": items[0]["label"]}}]}})
    frappe.db.commit()
    row["cc"] = line_of(names["cc"])
    row["alone_needed"] = units_of(needed(names["alone"], ask_units=False))
    row["alone"] = line_of(names["alone"], unattended=True)
    row["alone_known"] = line_of(names["again"], unattended=True)
    row["alone_seen"] = units_of(needed(names["alone"]))
    out[side] = row
saved = frappe.get_all("Cowork Express Choice", filters={{"connection": CONN, "kind": "unit"}}, fields=["subject", "value"], order_by="subject asc",
                       limit_page_length=20)
print(json.dumps({{**out, "saved": [[r.subject, r.value] for r in saved]}}, default=str, ensure_ascii=False))
""")
    cases = [{"case": "答案按「方向 × 物料 × 票面单位」记下", "seen": got["saved"],
              "ok": sorted(map(tuple, got["saved"])) == sorted((f"unit|{side}|STK01|{unit}", value) for side in SIDES for unit, value in (
                  ("โหล", "factor:12"), ("ลัง", "factor:24"), ("ถุง", "พค")))}]
    for side in SIDES:
        row = got[side]
        printed = lambda unit, factor=None, code=None: ["2.00", unit, factor, code, "120.00", "240.00"]  # noqa: E731
        web, line, cc, alone = row["web"], row["line_after"], row["cc"], row["alone"]
        pieces = ["24", "ชน", None, None, "10.0000", "240.00"] if side == "sales" else printed("โหล", "12")
        cases += [
            {"case": f"{side} 网页：写账件是票面 2 โหล 带换算 12、行金额不变；交旧版电脑是 24 ชิ้น（采购旧版本来写得对，原样），交新版是票面的",
             "seen": web, "ok": web["status"] == "prepared" and web["line"] == printed("โหล", "12") and web["old"] == pieces
             and web["new"] == printed("โหล", "12")},
            {"case": f"{side}：同一件同一单位的下一张不再问，换算照用", "seen": [row["again_asked"], row["again"]],
             "ok": row["again_asked"] == [] and row["again"]["line"] == printed("โหล", "12")},
            {"case": f"{side} LINE：出单位题，点「填换算」打 24，问完出卡，同单位不再问；写账件带 24", "seen": [row["line"], line, row["line_again"]],
             "ok": row["line"].get("asking") and not row["line"].get("left") and line["line"] == printed("ลัง", "24") and not row["line_again"]},
            {"case": f"{side} CC：同一道题带「填换算」；不合的值拒收；选包装单位后写账件带单位码", "seen": [row["cc_asked"], row.get("wrong"), cc],
             "ok": row["cc_asked"] == [[f"unit|{side}|STK01|ถุง", [["ชน", False], ["พค", False], ["per", True], ["factor", True]]]] and not row.get("wrong")
             and cc["line"] == printed("ถุง", None, "พค")},
            {"case": f"{side} 没人在场：不出单位题、照票面写不停；记过的带上换算；人来看时照问", "seen": [row["alone_needed"], alone, row["alone_known"], row["alone_seen"]],
             "ok": row["alone_needed"] == [] and alone["status"] == "prepared" and alone["line"] == printed("ม้วน")
             and row["alone_known"]["line"] == printed("โหล", "12") and len(row["alone_seen"]) == 1}]
    return cases
