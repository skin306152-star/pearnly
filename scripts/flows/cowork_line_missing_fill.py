"""流程用例：Cowork LINE 收到缺供应商 / 客户名 / 单号的票，卡底写缺哪几项、不给「保存」；从卡上【编辑】补齐就能写成单，不用重发票据（D-122，12-26）。

以前：只缺对方名称的票照样先问科目、付款，出带「保存」的卡，点了才说缺供应商；没有名称时答的还被记住，套到下一张没名称的票上。
造数据沿用 `cowork_office_writer`（换成本流程自己的连接名、账套键与公司税号；一台开着的电脑，报着科目表）：四张识别好的税票，
缺供应商、缺客户名（销售）、缺单号、供应商和单号都缺，对方税号各不相同，科目与付款都没记过。
1. LINE（产品自己的分发 `ask.arrive`，消息截住不发）：四张各出一张卡，不问题，卡底写明缺的那几项，只有【编辑】【取消】；
   另一张补上了供应商的（第五张）再走一次分发：照常先问题——补齐之后该问的不能省；
2. 页面：照卡上【编辑】的地址打开那张，补上缺的格，点「提交」；弹出的题和一开始就完整的同方向票一样多（采购问付款、科目），答完推出去；
3. 库里：每张一条推送记录，载荷的对方名称、单号是刚补的；电脑领走、回单号，LINE 那边查到的结果是「成功 · 单号」。
不连 Express、不发 LINE、不调模型。
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cowork_office_writer import A, SEED  # noqa: E402
from cowork_operator_lib import CLEANUP, LABEL, TAX  # noqa: E402
from desk_list import ACTION  # noqa: E402
from erp_lib import JS, js_value  # noqa: E402

TITLE = "Cowork LINE 缺供应商 / 客户名 / 单号的票：卡底写缺哪几项、没有「保存」、不问题；从【编辑】补齐后提交，该问的照问，写成单（D-122）"
MY_LABEL = "Flow line missing fill"
MY_TAX = "0994000777061"
# 键 → (方向, 对方税号, 缺的格, 卡底那句)
CASES = {
    "supplier": ("purchase", "0105561000201", ("party",), "缺少供应商，请补充后重新提交"),
    "customer": ("sales", "0105561000210", ("party",), "缺少客户，请补充后重新提交"),
    "number": ("purchase", "0105561000228", ("number",), "缺少单号，请补充后重新提交"),
    "both": ("purchase", "0105561000236", ("party", "number"), "缺少供应商、单号，请补充后重新提交"),
}


def _mine(snippet: str) -> str:
    return (snippet.replace(LABEL, MY_LABEL).replace("FLOWOP", "FLOWMF").replace("flowop", "flowmf").replace(TAX, MY_TAX)
            .replace("f10f0069-00000001", "f10f0069-000000mf"))


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    out = lab.python(manifest["site"], _mine(CLEANUP) + "\ntokens = {}\n" + _mine(SEED) + f"""
from pearnly_cowork.line import ask, flow
frappe.db.set_value("User", {A!r}, "language", "zh"); frappe.local.lang = "zh"
office = computer([{A!r}])
pool.put_facts(frappe.get_doc("Cowork ERP Connection", conn["name"]), "flowmf",
               {{"reported_accounts": [{{"code": code, "name": code}} for code in ("A", "V", "P", "S", "O", "R", "5300")],
                "reported_customers": [], "reported_suppliers": []}}, device="lab", routine=False, now=frappe.utils.now_datetime())
frappe.db.commit()
def ticket(direction, tax, name, number):
    own, other = {{"name": "Flow Operator Co", "tax": {MY_TAX!r}}}, {{"name": name, "tax": tax}}
    seller, buyer = (other, own) if direction == "purchase" else (own, other)
    fields = {{"direction": direction, "seller_name": seller["name"], "seller_tax": seller["tax"], "buyer_name": buyer["name"],
              "buyer_tax": buyer["tax"], "subtotal": "100", "vat": "7", "total_amount": "107", "date": period + "-01",
              "document_type": "tax_invoice", "invoice_number": number}}
    pages = [{{"page_index": 1, "fields": fields}}]
    made = storage.create_recognized(ws, pages, uuid4().hex, source="cowork_line", confidence="high", ai_raw=pages)
    storage.set_push_targets([made["name"]], conn["name"], "FLOWMF", "express")
    frappe.db.commit()
    return made["name"]
def arrive(name, direction):
    # 每张一个新的 LINE 用户：互不排队；消息是要发的那几条，截在这里
    who = "U-flow-missing-" + uuid4().hex[:8]
    messages = ask.arrive(who, [name], {{"direction": direction, "target": "Express", "push": True}})
    asking = bool((flow.choices(who).get(ask.TICKETS) or {{}}).get("current"))
    from pearnly_core import line_session
    line_session.clear_session(who)
    frappe.db.commit()
    out = []
    for message in messages:
        bubble = message.get("contents") or {{}}
        out.append({{"type": message.get("type"), "text": message.get("text") or "", "last": ((bubble.get("body") or {{}}).get("contents") or [{{}}])[-1].get("text") or "",
                    "buttons": [[b["action"].get("label"), b["action"].get("data") or b["action"].get("uri")] for b in (bubble.get("footer") or {{}}).get("contents") or []]}})
    return {{"asking": asking, "messages": out}}
docs, cards = {{}}, {{}}
for key, (direction, tax, lacks, _said) in {CASES!r}.items():
    docs[key] = ticket(direction, tax, "" if "party" in lacks else "Flow named " + key, "" if "number" in lacks else "FLOW-MF-{tag}-" + key)
    cards[key] = arrive(docs[key], direction)
full = ticket("purchase", "0105561000244", "Flow filled seller", "FLOW-MF-{tag}-full")
filled = arrive(full, "purchase")
# 对照：一开始就完整的票，网页提交前要问哪几项（补齐的那张要问得一样；销售的收入科目、付款这本账套定得了，本来就不问）
whole = {{way: [item["kind"] for item in application.choices_view(name, conn["name"], "FLOWMF", None).get("needed") or []]
         for way, name in (("purchase", full), ("sales", ticket("sales", "0105561000252", "Flow whole buyer", "FLOW-MF-{tag}-whole")))}}
print(json.dumps({{"connection": conn["name"], "docs": docs, "cards": cards, "filled": filled, "whole": whole, "token": next(iter(tokens.values()))}}, default=str, ensure_ascii=False))
""")
    return {**out, "tag": tag, "cases": []}


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], _mine(CLEANUP) + "\nprint(json.dumps(cleanup()))")


def _values(params, key):
    lacks = CASES[key][2]
    return {**({"party_name": f"Flow typed {key}"} if "party" in lacks else {}),
            **({"invoice_number": f"FLOW-MF-{params['tag']}-T{key}"} if "number" in lacks else {})}


def _fill_and_submit(params, key):
    uri = next((data for label, data in (params["cards"][key]["messages"] or [{}])[0].get("buttons") or [] if "intake" in str(data)), "")
    record = js_value(params["docs"][key])
    return JS + ACTION + f"""
// 卡上【编辑】的地址：LINE 登录入口带着站内地址 to=…，登录后就是这一页
const to=new URL({json.dumps(uri)}).searchParams.get('to')||''; const parts=to.split('/').filter(Boolean).slice(1).map(decodeURIComponent);
if(parts[2]!=={record}) return {{error:'edit link does not open this ticket', to}};
if(cur_dialog&&cur_dialog.display){{cur_dialog.hide(); await sleep(400);}}
frappe.pearnly.intake_choice=null; frappe.set_route(...parts);
const control=name=>all(`.frappe-control[data-fieldname="${{name}}"]`).find(e=>e.offsetParent)?.fieldobj;
await until(()=>frappe.get_route()[2]==={record}&&control('invoice_number')&&all('.page-head .primary-action, .page-head .btn-primary')[0], 25000); await idle(); await sleep(900);
const said=[...document.querySelectorAll('.form-message')].filter(e=>e.offsetParent).map(e=>e.innerText.trim());
for(const [field,value] of Object.entries({json.dumps(_values(params, key))})){{const c=control(field); if(!c) return {{error:'no field '+field}};
  await c.set_value(value); $(c.wrapper).find('input, textarea').first().trigger('change'); await sleep(500);}}
const via=await action(__('Submit')); if(!via) return {{error:'no Submit button'}};
const read=async()=>(await frappe.call({{method:'pearnly_cowork.history.api.detail', type:'GET', args:{{name:{record}}}}}))?.message||{{}};
const asked=[]; let last=null, push={{}};
for(let round=0;round<8;round++){{
  const dialog=await until(()=>cur_dialog&&cur_dialog!==last&&cur_dialog.display&&cur_dialog.fields_dict&&cur_dialog, round?6000:15000);
  if(!dialog) break; last=dialog; await sleep(500);
  for(const f of Object.values(dialog.fields_dict).filter(f=>/^c\\d+$/.test(f.df.fieldname||''))){{
    const options=(f.df.options||[]).map(o=>typeof o==='string'?o:o.value).filter(Boolean);
    asked.push({{label:f.df.label||'', options: options.slice(0,8)}});
    if(!f.get_value?.()) await dialog.set_value(f.df.fieldname, options.includes('5300')?'5300':options.includes('credit')?'credit':options[0]);
    await sleep(200);}}
  dialog.get_primary_btn().click(); await sleep(900);
}}
await until(()=>!document.querySelector('.freeze-message-container'), 20000); await idle(); await sleep(600);
const detail=await read(); push={{status:detail.last_push_status, reason:detail.last_push_reason}};
return {{said, via, asked, push, open: !!(cur_dialog&&cur_dialog.display)}};"""


def steps(params, camera_code=None):
    return [{"name": key, "shot": True, "file": f"{index}-{key}", "js": _fill_and_submit(params, key)} for index, key in enumerate(CASES, 1)]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    out = []
    for key, (direction, _tax, _lacks, said) in CASES.items():
        card = params["cards"][key]
        message = (card.get("messages") or [{}])[0]
        out.append({"case": f"LINE（{key}）：不问题，一张卡，卡底「{said}」，只有编辑、取消", "seen": card,
                    "ok": not card.get("asking") and len(card.get("messages") or []) == 1 and message.get("last") == said
                    and [label for label, _data in message.get("buttons") or []] == ["编辑", "取消"]})
        page = by.get(key) or {}
        asked = [option for item in page.get("asked") or [] for option in item.get("options") or []]
        out.append({"case": f"页面（{key}）：从【编辑】补齐、点提交，该问的题和一开始就完整的票一样，答完推出去", "seen": {**page, "whole": params["whole"][direction]},
                    "ok": bool(page.get("via")) and len(page.get("asked") or []) == len(params["whole"][direction]) and not page.get("open")
                    and (direction == "sales" or {"credit", "5300"} <= set(asked))
                    and (page.get("push") or {}).get("status") == "pending"})
    out.append({"case": "LINE：没有缺项的票照常先问题", "seen": params["filled"], "ok": bool(params["filled"].get("asking"))})
    return out


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
import sys; sys.path.insert(0, "/workspace/scripts/regression")
import cowork_receipt
from pearnly_cowork.companion import credentials, receipt_auth, transport
from pearnly_cowork.line import save
frappe.set_user({A!r}); frappe.local.lang = "zh"
frappe.conf.pearnly_cowork_erp_push_enabled = True
docs, token = {params['docs']!r}, {params['token']!r}
machine = credentials.authenticate(token)
out = {{}}
for turn in range(len(docs)):
    jobs = transport.lease(machine, {{}}).get("jobs") or []
    frappe.db.commit()
    for job in jobs:
        transport.acknowledge(receipt_auth.authenticate(token, job["log_id"]), cowork_receipt.body(job["log_id"], "RR-MF-%d" % (turn + 1)))
        frappe.db.commit()
for key, name in docs.items():
    rows = frappe.get_all("Cowork Push Record", filters={{"history": name}}, fields=["status", "payload_json"], limit_page_length=5)
    body = json.loads(rows[-1].payload_json or "{{}}") if rows else {{}}
    out[key] = {{"records": len(rows), "party": (body.get("supplier") or body.get("customer") or {{}}).get("name"), "number": body.get("ref_no"),
                "said": (save._outcome(name) or {{}}).get("text")}}
print(json.dumps(out, default=str, ensure_ascii=False))
""")
    checks = []
    for key, (_direction, _tax, lacks, _said) in CASES.items():
        row, typed = got.get(key) or {}, _values(params, key)
        checks.append({"case": f"库里（{key}）：一条推送，对方与单号是补上的，电脑写成、LINE 查到「成功 · 单号」", "saved": row,
                       "ok": row.get("records") == 1 and row.get("party") == typed.get("party_name", f"Flow named {key}")
                       and row.get("number") == typed.get("invoice_number", f"FLOW-MF-{params['tag']}-{key}")
                       and str(row.get("said") or "").startswith("成功 · RR-MF-")})
    return checks
