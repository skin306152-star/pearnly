"""流程用例：Cowork 没有票号的票，同税号有几个客户档时各选各的档（12-22；用户 12-14：同税号几个档每批必选、不预选、不记忆）。

起因：答案按「票号 + 名称」记，没有票号的几张撞成一个键：第一张选了总店，第二张（票面印分店 2）不再出题、直接用总店；LINE 上
卡片看不出来；改一张，其他没推的一起变。同一批放开采购的收据、简式税票、付款凭证没有票号也能写账（以前一律停在「缺票号」）：
Express 的发票号栏留空。完整税票与销售照旧要票号。

造数据同 `cowork_cc_guide_docs_lib`（一条 Express 连接、一家公司、账套 T.8），客户资料换成同一税号两个档（C-HQ 总店、C-BR 分店 2）；
每个入口两张收据：对方名称相同、没有票号，票面分店原文「สาขาที่ 1」「สาขาที่ 2」。票面是照识别输出格式人工整理的，不调识别。
- 录入页：第一张选 C-HQ；页面打开第二张，「客户编号」空着、必填；在页面上选 C-BR，第一张仍是 C-HQ；
- LINE（出卡前的题，`line.ask.arrive` / ``step``，消息截住不发）：两张没有票号的采购收据各问一次，第一张选 V-HQ、第二张选 V-BR，两张卡上各写着选的档，
  都准备好写账；没有票号的销售收据写不了（销售一律要票号），不问、卡底写缺少单号、不给「保存」（12-26 D-122，原来问完一推照样停在缺单号）；
- CC 判定（`assistant.precheck_source`，直写与代录同一份）：第一张答 C-HQ 后，第二张仍出题；在复核卡上补上单号后各用各选的档、准备好写账；
- 有票号的两张各问各的；同一张票（同一个票号）再传一次照样再问，不沿用上一张选的档。
- 采购：两张没有票号的收据、同税号两个供应商档，各问各的、准备好写账、票号留空；没有票号的完整税票仍停在缺票号；
每一对都准备推送：载荷里的客户码各是各选的。实验栈没有电脑来领，不写 Express。
"""
from __future__ import annotations

import json
import uuid

import cc_conversation_ledger as ledger
import cowork_cc_guide_docs_lib as docs
from erp_lib import JS

TITLE = "Cowork 没有票号的两张票、同税号两个客户档：录入页、LINE、CC 都逐张问，写账各用各选的档；同一张票再传照样再问；采购收据没有票号照写"
USER = ledger.USER
TWINS = [{"code": "C-HQ", "name": "Flow twin HQ", "tax_id": docs.OTHER_TAX, "branch": "00000"},
         {"code": "C-BR", "name": "Flow twin BR", "tax_id": docs.OTHER_TAX, "branch": "00002"}]
SUPPLIERS = [{**row, "code": row["code"].replace("C-", "V-")} for row in TWINS]


def prepare(lab, manifest):
    site = manifest["site"]
    lab.python(site, f'frappe.db.set_value("User", {USER!r}, "language", "zh")\nfrappe.db.commit()\nprint("{{}}")')
    tag = uuid.uuid4().hex[:6].upper()
    out = lab.python(site, docs._seed_code() + f"""
from urllib.parse import parse_qs
from pearnly_core.write_precheck import contracts as card
from pearnly_cowork.assistant import precheck_source
from pearnly_cowork.line import ask, flow
frappe.set_user({USER!r})
row = frappe.get_doc("Cowork ERP Connection", conn["name"])
pool.put_facts(row, "flowt8", {{"reported_accounts": [{{"code": code, "name": code}} for code in ("A", "V", "P", "S", "O", "R", "5300")],
                               "reported_customers": {TWINS!r}, "reported_suppliers": {SUPPLIERS!r}}},
               device="lab", routine=False, now=frappe.utils.now_datetime())
frappe.db.commit()

def receipt(pair, branch, number="", direction="sales", kind="receipt"):
    fields = {{"direction": direction, "document_type": kind, "invoice_number": number, "date": "2026-06-09",
              "seller_name": "Flow Ledger Co", "seller_tax": {ledger.MY_TAX!r}, "buyer_name": "Flow twin " + pair + " {tag}",
              "buyer_tax": {docs.OTHER_TAX!r}, "buyer_branch": "0000" + str(branch), "buyer_branch_text": "สาขาที่ " + str(branch),
              "subtotal": "107", "vat": "0", "total_amount": "107", "posting_payment_manual": "credit",
              "items": [{{"name": "Flow service", "qty": "1", "price": "107", "subtotal": "107"}}]}}
    if direction == "purchase":
        swap = {{"seller": "buyer", "buyer": "seller"}}
        fields = {{(swap[key.split("_")[0]] + key[len(key.split("_")[0]):] if key.split("_")[0] in swap else key): value
                  for key, value in fields.items()}}
    pages = [{{"page_index": 1, "fields": fields}}]
    made = storage.create_recognized(ws, pages, uuid4().hex, source="manual", confidence="high", ai_raw=pages)
    frappe.db.set_value("Cowork OCR History", made["name"], {{"push_connection": conn["name"], "intake_target": "express",
        "push_account_set": frappe.db.get_value("Cowork Company", company["id"], "seed_account_set")}})
    frappe.db.commit()
    return made["name"]

def view(name):
    found = application.choices_view(name, conn["name"], "FLOWT8")
    frappe.db.commit()
    return found

def party(name):
    found = view(name)
    return {{"asked": any(item["kind"] == "party" for item in found["needed"]), "value": (found.get("party") or {{}}).get("value")}}

def pick(name, code):
    found = view(name)
    application.apply_party(json.dumps([name]), conn["name"], "FLOWT8", found["party"]["subject"], code)
    frappe.db.commit()

kinds = {{}}
def payload_code(name):
    # 除了对方，其余题照预选 / 第一项答完，准备推送，看载荷带哪个客户码（没有写得了的电脑，只准备不写）
    for _ in range(4):
        found = view(name)
        items = [item for item in found["needed"] if item["kind"] != "party"]
        if not items:
            break
        application.save_choices(name, conn["name"], "FLOWT8", json.dumps([{{"kind": item["kind"], "subject": item["subject"],
            "value": (item.get("preselect") or {{}}).get("value") or {{"account": "P" if kinds.get(name) == "purchase" else "S", "vat": "no", "item": "__expense__"}}.get(item["kind"])
                     or ((item.get("options") or [{{}}])[0].get("code") or ""), "label": ""}} for item in items]))
        frappe.db.commit()
    doc = storage.read(name)
    from pearnly_cowork.connections import service as connections
    made = application.prepare(name, conn["name"], uuid4().hex, doc.record_version, connections.detail(conn["name"])["revision"], "FLOWT8")
    frappe.db.commit()
    body, target = (json.loads(value or "{{}}") for value in frappe.db.get_value("Cowork Push Record", made["name"],
                                                                                ["payload_json", "target_json"]))
    return {{"status": made.get("status"), "reason": made.get("reason") or "", "code": (body.get("customer") or body.get("supplier") or {{}}).get("code") or "",
            "branch": (body.get("customer") or {{}}).get("branch"), "checked": (target.get("party_face") or {{}}).get("branch"),
            "ref_no": body.get("ref_no")}}

out = {{}}
web, line, chat, numbered = [[receipt(pair, 1, number, way), receipt(pair, 2, other, way)] for pair, number, other, way in (
    ("WEB", "", "", "sales"), ("LINE", "", "", "purchase"), ("CC", "", "", "sales"), ("NO", "FLOW-NN-{tag}-1", "FLOW-NN-{tag}-2", "sales"))]
kinds.update(dict.fromkeys(line, "purchase"))
pick(web[0], "C-HQ")
out["web_second"] = party(web[1])

# LINE：识别完两张一起来；题上的按钮照点，消息截住不发
who, sent = "U-flow-no-number-{tag}", []
ask.send = lambda line_user_id, messages, reply_token="": sent.extend(messages or [])
wanted, asked = {{line[0]: "Flow twin HQ", line[1]: "Flow twin BR"}}, []
messages = ask.arrive(who, line, {{"direction": "purchase", "target": "Express", "push": True}})
frappe.db.commit()
cards = []
def cards_in(found):
    return [message for message in found if isinstance(message, dict) and message.get("type") == "flex"]
for _ in range(16):
    cards.extend(cards_in(messages))
    current = ((flow.choices(who).get(ask.TICKETS) or {{}}).get("current") or {{}}).get("name")
    prompt = next((m for m in reversed(messages) if isinstance(m, dict) and m.get("quickReply")), None)
    if not current or not prompt:
        break
    buttons = [(b["action"].get("label") or b["action"].get("displayText") or "", b["action"]["data"]) for b in prompt["quickReply"]["items"]
               if b["action"].get("data")]
    text = prompt.get("text") or ""
    twins = [part for part in text.splitlines() if "Flow twin HQ" in part or "Flow twin BR" in part]
    named = next((data for label, data in buttons if wanted[current] in label), "")
    if named or twins:
        asked.append([line.index(current) + 1, "party"])
        data = named or buttons[next(i for i, part in enumerate(twins) if wanted[current] in part)][1]
    else:
        data = buttons[0][1]
        asked.append([line.index(current) + 1, text.splitlines()[0][:40] if text else ""])
    sent.clear()
    ask.step(who, data, "")
    frappe.db.commit()
    messages = list(sent)
out["line_asked"], out["line_cards"] = asked, [[code for code in ("V-HQ", "V-BR") if code in json.dumps(message, ensure_ascii=False)] for message in cards]
out["line_last"] = [str(m.get("text") or m.get("altText") or m.get("type"))[:200] for m in messages if isinstance(m, dict)][:4]

# 没有票号的销售收据：写不了，LINE 不问题，直接出写着原因的卡
stopped = receipt("LS", 1)
speaking, frappe.local.lang = frappe.local.lang, "zh"
found = ask.arrive("U-flow-no-number-s-{tag}", [stopped], {{"direction": "sales", "target": "Express", "push": True}})
frappe.db.commit()
out["line_sales"] = {{"asking": bool((flow.choices("U-flow-no-number-s-{tag}").get(ask.TICKETS) or {{}}).get("current")),
                     "last": [((m.get("contents") or {{}}).get("body") or {{}}).get("contents", [{{}}])[-1].get("text") for m in found if isinstance(m, dict)],
                     "save": "cowork_save" in json.dumps(found)}}
frappe.local.lang = speaking

def judged(name):
    return [item["kind"] for item in precheck_source.document(name).get("items") or [] if item.get("source") != card.REMEMBERED]
pick(chat[0], "C-HQ")
out["cc_second"] = judged(chat[1])
pick(chat[1], "C-BR") if "party" in out["cc_second"] else None
# 销售没有票号写不了：照人在 CC 复核卡上那样补上单号（同一个函数），各自选过的档要留着、真能准备好写账（D-122）
from pearnly_cowork.assistant import guide_documents
for index, name in enumerate(chat, 1):
    guide_documents.edit({{"business": "sales"}}, name, "doc_no", "FLOW-NN-{tag}-CC%d" % index)
frappe.db.commit()
pick(numbered[0], "C-HQ")
out["numbered_second"] = party(numbered[1])
pick(numbered[1], "C-BR")
again = receipt("NO", 1, "FLOW-NN-{tag}-1")
out["again"] = party(again)
out["line_codes"], out["cc_codes"], out["numbered_codes"] = ([payload_code(name) for name in pair] for pair in (line, chat, numbered))
buys = [receipt("BUY", 1, direction="purchase"), receipt("BUY", 2, direction="purchase")]
full = receipt("FULL", 1, direction="purchase", kind="tax_invoice")
kinds.update(dict.fromkeys([*buys, full], "purchase"))
pick(buys[0], "V-HQ")
out["buy_second"] = party(buys[1])
pick(buys[1], "V-BR")
pick(full, "V-HQ")
out["buy_codes"], out["full"] = [payload_code(name) for name in buys], payload_code(full)
print(json.dumps({{"company": company["id"], "connection": conn["name"], "web": web, "docs": [*web, *line, *chat, *numbered, again, *buys, full, stopped], **out}},
                 default=str, ensure_ascii=False))
""")
    return {**out, "cases": []}


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], ledger._mine(ledger.CLEANUP) + ledger.EXTRA_CLEANUP + docs.SALES_CLEANUP + "\nprint(json.dumps(cleanup()))")


def steps(params, camera_code=None):
    capture = ("window.__fgs=window.__fgs||[];if(!frappe.ui.FieldGroup.prototype.__cap){const o=frappe.ui.FieldGroup.prototype.make;"
               "frappe.ui.FieldGroup.prototype.make=function(){window.__fgs.push(this);return o.apply(this,arguments)};"
               "frappe.ui.FieldGroup.prototype.__cap=1;}")
    second = json.dumps(params["web"][1])
    return [{"name": "打开第二张", "shot": True, "file": "1-second", "js": JS + capture + f"""
frappe.set_route('pearnly-intake', 'new', {second});
const form=await until(()=>(window.__fgs||[]).find(f=>f.fields_dict&&f.fields_dict.party_code&&!f.fields_dict.party_code.df.hidden
  &&(f.wrapper.jquery?f.wrapper[0]:f.wrapper).isConnected), 40000);
if(!form) return {{error: 'no customer cell'}};
await idle(); await sleep(1000); window.__form=form; const field=form.fields_dict.party_code;
return {{value: form.get_value('party_code')||'', reqd: Number(field.df.reqd||0), label: field.df.label||'',
  options: (field.df.options||[]).map(o=>typeof o==='string'?o:o.value).filter(Boolean)}};"""},
            {"name": "页面上选分店", "shot": True, "file": "2-picked", "js": JS + """
const form=window.__form; if(!form) return {error: 'no form'};
await form.set_value('party_code', 'C-BR'); await idle(); await sleep(1500);
return {value: form.get_value('party_code')||''};"""}]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    shown, picked = by.get("打开第二张") or {}, by.get("页面上选分店") or {}
    codes = lambda key: [row.get("code") for row in params.get(key) or []]
    parties = [number for number, kind in params.get("line_asked") or [] if kind == "party"]
    written = [row for value in params.values() if isinstance(value, list) for row in value if isinstance(row, dict) and row.get("code") in ("C-HQ", "C-BR")]
    record = {"C-HQ": "00000", "C-BR": "00002"}
    return [
        # 写进税表的分店跟所选的档，写完拿载荷和冻结的那份核：票面写的是分店 1、2，选哪个档就按哪个档（12-23 夜班真机）
        {"case": "载荷里的分店与推后核对用的分店，都是所选那个档的", "seen": written,
         "ok": bool(written) and all(row["branch"] == row["checked"] == record[row["code"]] for row in written)},
        {"case": "录入页：第二张出题、没有带第一张选的档", "seen": params.get("web_second"),
         "ok": params.get("web_second") == {"asked": True, "value": ""}},
        {"case": "录入页打开第二张：客户编号空着、必填、两个档都在", "seen": shown,
         "ok": shown.get("value") == "" and shown.get("reqd") == 1 and set(shown.get("options") or []) >= {"C-HQ", "C-BR"}},
        {"case": "页面上选了分店", "seen": picked, "ok": picked.get("value") == "C-BR"},
        {"case": "LINE：两张没有票号的采购收据各问一次供应商", "seen": {"asked": params.get("line_asked"), "last": params.get("line_last")},
         "ok": sorted(parties) == [1, 2]},
        {"case": "LINE：两张卡上各写着用的是哪个档", "seen": params.get("line_cards"), "ok": params.get("line_cards") == [["V-HQ"], ["V-BR"]]},
        {"case": "LINE 那两张：写账各用各选的档", "seen": params.get("line_codes"),
         "ok": [(row.get("status"), row.get("code"), row.get("ref_no")) for row in params.get("line_codes") or []]
               == [("prepared", "V-HQ", ""), ("prepared", "V-BR", "")]},
        {"case": "LINE 没有票号的销售收据：不问客户，卡底写缺少单号，没有「保存」", "seen": params.get("line_sales"),
         "ok": params.get("line_sales") == {"asking": False, "last": ["缺少单号，请补充后重新提交"], "save": False}},
        {"case": "CC 判定（直写、代录同一份）：第二张仍出题", "seen": params.get("cc_second"), "ok": "party" in (params.get("cc_second") or [])},
        {"case": "CC 那两张：补上单号后准备好写账，各用各选的档", "seen": params.get("cc_codes"),
         "ok": codes("cc_codes") == ["C-HQ", "C-BR"] and [row.get("status") for row in params.get("cc_codes") or []] == ["prepared"] * 2},
        {"case": "同一张票再传一次：照样再问，不沿用上一张选的档", "seen": params.get("again"), "ok": params.get("again") == {"asked": True, "value": ""}},
        {"case": "采购收据没有票号：第二张仍出题", "seen": params.get("buy_second"), "ok": params.get("buy_second") == {"asked": True, "value": ""}},
        {"case": "采购收据没有票号：准备好写账、各用各选的供应商、票号留空", "seen": params.get("buy_codes"),
         "ok": [(row.get("status"), row.get("code"), row.get("ref_no")) for row in params.get("buy_codes") or []]
               == [("prepared", "V-HQ", ""), ("prepared", "V-BR", "")]},
        {"case": "采购完整税票没有票号：仍停在缺票号", "seen": params.get("full"),
         "ok": [(params.get("full") or {}).get(key) for key in ("status", "reason")] == ["manual", "low_confidence:invoice_no_missing"]},
        {"case": "有票号的各问各的、各写各的", "seen": [params.get("numbered_second"), params.get("numbered_codes")],
         "ok": params.get("numbered_second") == {"asked": True, "value": ""} and codes("numbered_codes") == ["C-HQ", "C-BR"]},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from pearnly_cowork.push.application import service as application
frappe.set_user({USER!r})
print(json.dumps([(application.choices_view(name, {params['connection']!r}, "FLOWT8").get("party") or {{}}).get("value") for name in {params['web']!r}]))
""")
    return [{"case": "页面上改了第二张，第一张没跟着变", "seen": got, "ok": got == ["C-HQ", "C-BR"]}]
