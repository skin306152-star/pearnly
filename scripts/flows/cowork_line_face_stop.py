"""流程用例：Cowork LINE 借项通知单出卡就说录不了、不给「保存」；【编辑】打开的编辑页不是死路（12-22）。

原来：LINE 识别出借项 / 贷项单照样先问一圈题、出带「保存」的卡，点了保存才说「需在 Express 中人工处理」；识别把普通票误判成借项单时，
人在编辑页改了单据类型照样被拦（推送只认识别给的 ``doc_kind``），页上显示的还是「税务发票」，和说的原因对不上。
造数据沿用 `cowork_operator_lib`（换成本流程自己的连接名、账套键与公司税号）：两张进项票，一张识别成借项通知单，一张普通税票，
付款方式都没记（本来要问）。LINE 一侧用产品自己的出卡函数（`line.ask._start`，不发 LINE）：
- 借项单：不问题，直接一张卡，最后一行是那句原因，按钮只有编辑、取消；普通税票：照常先问付款。
页面：打开借项单的编辑页（卡上【编辑】的同一页），单据类型显示「借项通知单」；只改单号保存 → 仍是借项通知单、仍停；
改成税务发票保存一次 → 即解除。库里：先后各看一眼判定，没有推送记录。
不连 Express、不发 LINE、不调模型。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cowork_operator_lib import BASE, CLEANUP, LABEL, TAX  # noqa: E402
from desk_list import ACTION  # noqa: E402
from erp_lib import JS, js_value  # noqa: E402

TITLE = "Cowork LINE 借项通知单：出卡就写原因、没有「保存」、不问题；编辑页显示借项通知单，只改别的仍停，改成税务发票保存即解除（12-22）"
MY_LABEL = "Flow line face stop"
MY_TAX = "0994000777053"
SELLER = "0107561000013"

LINE = """
from pearnly_cowork.line import ask
def face_card(name):
    payload, ticket, messages = {}, {"name": name, "card": {"target": "Express"}}, []
    asking = ask._start(payload, ticket, messages)
    frappe.db.rollback()
    out = []
    for message in messages:
        bubble = message.get("contents") or {}
        out.append({"type": message.get("type"), "text": message.get("text") or "", "last": (bubble.get("body") or {}).get("contents", [{}])[-1].get("text") or "",
                    "buttons": [b["action"].get("data") or b["action"]["type"] for b in (bubble.get("footer") or {}).get("contents") or []],
                    "quick": len(((message.get("quickReply") or {}).get("items")) or [])})
    return {"asking": bool(asking), "messages": out}
"""


def _mine(snippet: str) -> str:
    return (snippet.replace(LABEL, MY_LABEL).replace("FLOWOP", "FLOWFS").replace("flowop", "flowfs")
            .replace(TAX, MY_TAX))


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    return {**lab.python(manifest["site"], _mine(CLEANUP + BASE) + LINE + f"""
def ticket(number, kind):
    fields = {{"direction": "purchase", "seller_name": "Flow seller", "seller_tax": {SELLER!r}, "buyer_tax": {MY_TAX!r},
              "buyer_name": "Flow Operator Co", "subtotal": "100", "vat": "7", "total_amount": "107", "date": period + "-01",
              "document_type": "tax_invoice", "doc_kind": kind, "invoice_number": number}}
    pages = [{{"page_index": 1, "fields": fields}}]
    made = storage.create_recognized(ws, pages, uuid4().hex, source="cowork_line", confidence="high", ai_raw=pages)
    storage.set_push_targets([made["name"]], conn["name"], "FLOWFS", "express")
    frappe.db.commit()
    return made["name"]
debit, plain = ticket("FLOW-FS-D-{tag}", "debit_note"), ticket("FLOW-FS-T-{tag}", "tax_invoice")
def settled(kind, value):
    application.save_choices(plain, conn["name"], "FLOWFS", json.dumps([
        {{"kind": kind, "subject": "purchase|{SELLER}", "value": value, "label": "Flow seller"}}]))
    frappe.db.commit()
settled("account", "5300")  # 科目先记住（实验栈没有电脑读科目表）；付款方式不记，LINE 本来要问
out = {{"connection": conn["name"], "debit": debit, "debit_line": face_card(debit), "plain_line": face_card(plain)}}
settled("payment", "credit")  # 看过两张 LINE 卡再记住：网页点提交才不先停在选择框上
print(json.dumps(out, default=str))
"""), "cases": []}


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], _mine(CLEANUP) + "\nprint(json.dumps(cleanup()))")


SAVE = JS + ACTION + """
if(cur_dialog&&cur_dialog.display){cur_dialog.hide(); await sleep(400);}
const control=name=>all(`.frappe-control[data-fieldname="${name}"]`).find(e=>e.offsetParent)?.fieldobj;
const field=%r; const target=control(field); if(!target) return {error:'no field '+field};
const before=control('document_type')?.get_value();
await target.set_value(%s); $(target.wrapper).find('input, textarea, select').first().trigger('change'); await sleep(700);
const via=await action(__('Save')); await sleep(900); await idle(); await sleep(700);
const kept=await frappe.call({method:'pearnly_cowork.history.api.detail', type:'GET', args:{name: %s}});
return {via, before, type: control('document_type')?.get_value(), note: kept?.message?.note_kind,
  red: [...document.querySelectorAll('.form-message.red')].filter(e=>e.offsetParent).map(e=>e.innerText.trim())};"""


def steps(params, camera_code=None):
    record = js_value(params["debit"])
    return [
        {"name": "打开编辑页", "shot": True, "file": "1-edit", "js": JS + ACTION + f"""
frappe.pearnly.intake_choice=null; frappe.set_route('pearnly-intake', 'new', {record});
await until(()=>frappe.get_route()[2]==={record}&&all('.page-head .primary-action, .page-head .btn-primary')[0], 25000); await idle(); await sleep(800);
const field=all('.frappe-control[data-fieldname="document_type"]').find(e=>e.offsetParent);
return {{shown: !!field, value: field?.fieldobj?.get_value()||'', text: $(field).find('select, input').val()||''}};"""},
        {"name": "点提交", "wait_ms": 1500, "shot": True, "file": "2-submit", "js": JS + ACTION + """
const via=await action(__('Submit')); await until(()=>frappe.get_route().length===1, 40000); await idle(); await sleep(1200);
return {via, route: frappe.get_route()};"""},
        # 提交后回到列表：再打开这张，页上那条红色提示写着停下的原因
        {"name": "停下的原因", "shot": True, "file": "3-reason", "js": JS + f"""
frappe.set_route('pearnly-intake', 'new', {record});
await until(()=>document.querySelector('.form-message.red'), 25000); await idle(); await sleep(800);
return {{said: [...document.querySelectorAll('.form-message')].filter(e=>e.offsetParent).map(e=>e.innerText.trim())}};"""},
        {"name": "只改单号保存", "shot": True, "file": "4-still-debit", "js": SAVE % ("invoice_number", "'FLOW-FS-EDITED'", record)},
        {"name": "改成税务发票保存", "shot": True, "file": "5-tax-invoice", "js": SAVE % ("document_type", "'tax_invoice'", record)},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    debit, plain = params.get("debit_line") or {}, params.get("plain_line") or {}
    card = (debit.get("messages") or [{}])[0]
    return [
        {"case": "LINE 借项通知单：不问题，一张卡，卡底是那句原因，只有编辑、取消", "seen": debit,
         "ok": not debit.get("asking") and len(debit.get("messages") or []) == 1 and card.get("type") == "flex" and "Express" in card.get("last", "")
         and len(card.get("buttons") or []) == 2 and not any("cowork_save" in b for b in card["buttons"])},
        {"case": "普通税票照常先问（付款方式没记）", "seen": plain,
         "ok": bool(plain.get("asking")) and (plain.get("messages") or [{}])[-1].get("quick", 0) > 1},
        {"case": "编辑页的单据类型显示借项通知单，和原因对得上；点提交照旧在页面上说原因（12-19 定这一页先不改）", "seen": [by.get("打开编辑页"), by.get("停下的原因")],
         "ok": (by.get("打开编辑页") or {}).get("value") == "debit_note" and any("Express" in text for text in (by.get("停下的原因") or {}).get("said") or [])},
        {"case": "只改单号保存：还是借项通知单，仍然停", "seen": by.get("只改单号保存"),
         "ok": bool((by.get("只改单号保存") or {}).get("via")) and (by.get("只改单号保存") or {}).get("type") == "debit_note"
         and (by.get("只改单号保存") or {}).get("note") == "debit_note" and bool((by.get("只改单号保存") or {}).get("red"))},
        {"case": "改成税务发票保存一次：不再判成借项，页上那句原因也收掉", "seen": by.get("改成税务发票保存"),
         "ok": bool((by.get("改成税务发票保存") or {}).get("via")) and (by.get("改成税务发票保存") or {}).get("type") == "tax_invoice"
         and (by.get("改成税务发票保存") or {}).get("note") == "" and (by.get("改成税务发票保存") or {}).get("red") == []},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], LINE + f"""
frappe.set_user("admin@cowork.regression")
from pearnly_cowork.history import storage
from pearnly_cowork.push.application import service
doc = storage.read({params['debit']!r})
fields = json.loads(doc.pages)[0]["fields"]
print(json.dumps({{"type": fields.get("document_type"), "manual": fields.get("document_type_manual"), "number": fields.get("invoice_number"), "stop": service.face_stop(doc),
                  "line": face_card(doc.name)}}, default=str))
""")
    return [{"case": "改了类型就照人定的：不再拦，LINE 出带「保存」的卡；改单号那次也存住了", "saved": got,
             "ok": got.get("type") == "tax_invoice" and got.get("manual") == "tax_invoice" and got.get("number") == "FLOW-FS-EDITED" and got.get("stop") == "" and any("cowork_save" in b for m in (got.get("line") or {}).get("messages") or [] for b in m.get("buttons") or [])}]
