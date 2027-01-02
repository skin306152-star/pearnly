"""流程用例：公司用的那本账套不见了、连接上只剩同名的另一本，选账套的地方都不替人选剩下的那本（D-222，12-31 真机：LINE 打税号
只对上剩下的那本就直接选上，单写进了另一本）。

造数据：一台电脑按心跳报三本——同一家公司两本同名的（``SRVA\\69EXP\\TEST`` 与 ``LOCB\\69EXP\\TEST``）、别家一本。公司用的是 SRVA 那本，两种依据
各走一遍：公司选过（`current_book.answer` → `document_policy.record`，产品自己的记录函数）；没选过、但一直写的是它（`pool.note_written`，
写成回执时记的）。再报一次名单去掉 SRVA。

1. LINE「采购销售录入 → 本地 Express」打税号：列出来、带位置，点了才选；那本还在时、没有依据时照旧（列两本 / 直接选上）。
   在站点里照 LINE 回调调的函数走，回复在脚本里截下，不连 LINE。
2. 网页「新建录入」、录入规则（文件夹任务）新建、网页与 CC 里打开以前按那本建的任务：选了那个文件夹，账套空着，选项带位置；
   这台浏览器上次选的是不见了的那本、或剩下的那本，都一样；CC 按公司新建任务也不预填。
3. 停在「那本不见了」的票可换的账套、CC 新对话选了这家公司以后的账套下拉：只剩一项，名字带位置（D-297）；在对话里选它只管这段对话、不改公司记住的选择，所以照旧带。
不连 Express、不调模型。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cc_lib import JS as CC  # noqa: E402
from cowork_operator_lib import BASE, CLEANUP, LABEL, TAX  # noqa: E402
from erp_lib import JS, js_value  # noqa: E402

TITLE = "Cowork 公司用的账套不见了、只剩同名的另一本：LINE 打税号、网页新建录入、录入规则、CC 定时任务都不替人选，列出来带位置（D-222）"
MY_LABEL, MY_TAX = "Flow book left over", "0994000777086"
LEFT = "locb"


def _mine(snippet: str) -> str:
    return snippet.replace(LABEL, MY_LABEL).replace("FLOWOP", "FLOWLO").replace("flowop", "flowlo").replace(TAX, MY_TAX)


SEED = '''
from unittest import mock
from pearnly_core import line, line_session
from pearnly_cowork.companies import current_book
from pearnly_cowork.companion import credentials, heartbeat
from pearnly_cowork.history import document_policy
from pearnly_cowork.line import flow
made = credentials._register_device(conn["name"], "express", "admin@cowork.regression", uuid4().hex, uuid4().hex, "flow left " + uuid4().hex[:6], False)
frappe.db.commit()
machine = credentials.authenticate(made["token"])
mapping = {k: conf[k] for k in ("fallback_acc", "vat_input_acc", "ap_acc", "revenue_acc", "vat_output_acc", "ar_acc")}
year = frappe.utils.today()[:4]
def book(root, code, name, tax, uid):
    return {"code": code, "name": name, "path": root + "\\\\" + code, "root": root, "uid": uid, "writable": True, "mapping": mapping, "company": name,
            "tax_id": tax, "branch": "00000", "period_start": year + "-01-01", "period_end": year + "-12-31"}
USED = book("D:\\\\SRVA\\\\69EXP", "TEST", "Flow Left Co", MY_TAX, "f10f0069-000000a1")
LEFT = book("D:\\\\LOCB\\\\69EXP", "TEST", "Flow Left Co", MY_TAX, "f10f0069-000000b1")
OTHER = book("D:\\\\LOCB\\\\68EXP", "OTHER", "Flow Other Co", "0994000777094", "f10f0069-000000c1")
def report(*books):
    heartbeat._receive(machine, {"account_set": books[0]["path"], "express_root": books[0]["root"], "account_sets": list(books),
        "accounts": [{"code": code} for code in ("A", "V", "P", "S", "O", "R", "5300")],
        "catalog": {"products": [], "customers": [], "suppliers": []}, "max_payload_version": 99})
    frappe.db.commit()
    companies.forget_cache()
def key(code):
    return next(row["source_id"] for row in connections.account_set_facts(conn["name"])["account_sets"] if code in row["source_id"].lower())
def line_says(typed):
    """从菜单起走到选账套、打 ``typed``：回最后一句话、按钮、已经选上的账套键。"""
    replies = []
    with mock.patch.object(line, "reply", side_effect=lambda token, messages: replies.append(messages[-1])), \\
            mock.patch.object(flow, "_connections", return_value={"express": conn}):
        line_session.clear_session("U-flow-left")
        flow.start("U-flow-left", "tok")
        def tap(want):
            items = replies[-1]["quickReply"]["items"]
            flow.answer("U-flow-left", next(i["action"]["data"] for i in items if i["action"]["label"] == str(want)[:20]), "tok")
        tap(flow._target_word("express"))
        flow.search("U-flow-left", typed, "tok")
        said = {"text": replies[-1]["text"], "picked": flow.choices("U-flow-left").get("account_set_key") or ""}
        if not said["picked"]:
            tap("1")
            said["after_tap"] = flow.choices("U-flow-left").get("account_set_key") or ""
        line_session.clear_session("U-flow-left")
        frappe.db.commit()
    return said
line_seen = {}
frappe.local.lang = "en"
report(USED, LEFT, OTHER)
used_key, left_key = key("srva"), key("locb\\\\69exp")
row = frappe.db.get_value("Cowork Company", {"name": company["id"]}, ["name", "identity", "workspace"], as_dict=True)
def forget():
    frappe.db.set_value("Cowork Workspace", ws, "document_policy", kept, update_modified=False)
    frappe.db.commit()
kept = frappe.db.get_value("Cowork Workspace", ws, "document_policy")
line_seen["both"] = line_says(MY_TAX)
report(LEFT, OTHER)
line_seen["nothing_known"] = line_says(MY_TAX)
report(USED, LEFT, OTHER)
company_row = companies.get(row.name)
books = [item for item in companies.listed_books(company_row, None, each_place=True) if item["connection"] == conn["name"] and "69exp" in item["key"]]
said = current_book.answer(ws, row.identity, frappe.utils.today(), books, used_key, current_book.listed_of(books), books)
document_policy.record(said["workspace"], said["key"], said["value"], seen=said["seen"], years=said["years"], drop=said["drop"])
frappe.db.commit()
report(LEFT, OTHER)
line_seen["chosen"] = line_says(MY_TAX)
forget()
report(USED, LEFT, OTHER)
pool.note_written(conn["name"], used_key, credentials.device_id(machine.credential_id), datetime.now(timezone.utc).replace(tzinfo=None))
frappe.db.commit()
report(LEFT, OTHER)
line_seen["written"] = line_says(MY_TAX)
# 以前按固定账套建的任务（没记公司），用的就是不见了的那本
rule = frappe.new_doc("Cowork Folder Intake Rule")
rule.update({"name": "CWFR-flow-left", "workspace": ws, "connection": conn["name"], "title": "Flow left task", "account_set_key": used_key,
             "account_label": "69EXP · Flow Left Co", "direction": "purchase", "posting_kind": "service", "run_day": 1, "run_time": "22:00",
             "owner": "admin@cowork.regression", "enabled": 0, "adapter": "express"})
frappe.db.delete("Cowork Folder Intake Rule", {"name": rule.name})
rule.db_insert(ignore_if_duplicate=True)
frappe.db.commit()
# 没人在场：同一家公司的任务到点（真库、按单据日期选账套）。没选过、一直写的那本不见了 → 停；在待处理选一次 → 记住、照写
from pearnly_cowork.companies import pending
from pearnly_cowork.folder_intake import follow
pages = [{"page_index": 1, "fields": {"direction": "purchase", "seller_name": "Flow seller", "buyer_name": "Flow Left Co", "buyer_tax": MY_TAX, "date": frappe.utils.today(), "total_amount": "107",
                                     "document_type": "tax_invoice", "invoice_number": "FLOW-LEFT-" + uuid4().hex[:6]}}]
ticket = storage.create_recognized(ws, pages, uuid4().hex, source="manual", confidence="high", ai_raw=pages)["name"]
frappe.db.set_value("Cowork OCR History", ticket, {"push_connection": conn["name"], "push_account_set": used_key, "last_push_reason": "", "last_push_status": ""}, update_modified=False)
task = frappe._dict(name="flow", connection=conn["name"], company=row.name, company_branch="00000", account_set_key=left_key, reader_device="")
frappe.db.commit()
unattended = {"stopped": follow.choose(task, ticket)}
frappe.db.set_value("Cowork OCR History", ticket, {"last_push_reason": follow.AWAY}, update_modified=False)
stopped = frappe.db.get_value("Cowork OCR History", ticket, "*", as_dict=True)
said = pending.current_book_choice(stopped, left_key)
unattended["remembered"] = bool(said)
if said:
    document_policy.record(said["workspace"], said["key"], said.get("stored") or said["value"], drop=said.get("drop") or ())
frappe.db.commit()
unattended["after"] = follow.choose(task, ticket)
forget()
print(json.dumps({"unattended": unattended, "connection": conn["name"], "used": used_key, "left": left_key, "ticket": ticket, "company": company["title"], "line": line_seen}, ensure_ascii=False, default=str))
'''


def prepare(lab, manifest):
    lab.python(manifest["site"], 'frappe.db.set_value("User", "admin@cowork.regression", "language", "zh")\nfrappe.db.commit()\nprint("{}")')
    # 造数据里记、再删「公司选过哪本」：先登记原值，格结束时还原
    home = lab.python(manifest["site"], """
from pearnly_cowork.access import scope
frappe.set_user("admin@cowork.regression")
print(json.dumps({"workspace": scope.existing_workspace()}))
""")["workspace"]
    lab.keep_fields(manifest["site"], "Cowork Workspace", home, ["document_policy"])
    return {**lab.python(manifest["site"], _mine(CLEANUP) + _mine(BASE) + f"MY_TAX = {MY_TAX!r}\n" + SEED), "cases": []}


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], _mine(CLEANUP) + f"""
from pearnly_core.assistant import sessions
frappe.set_user("admin@cowork.regression")
for name in frappe.get_all("Cowork Company", filters={{"tax_id": {MY_TAX!r}}}, pluck="name", limit_page_length=5):
    for sid in frappe.get_all("Pearnly Assistant Session", filters={{"project": name}}, pluck="session_id", limit_page_length=20):
        sessions.delete(sid)
print(json.dumps(cleanup()))""")


def _mine_only(params):
    """实验站点可能有别的连接：这一页的「主连接」指到本流程的（只改页面里的取数）；这台浏览器上次在这条连接选的是不见了的那本。"""
    return f"""
await until(()=>window.frappe&&frappe.pearnly&&frappe.pearnly.intake_targets&&frappe.pearnly.intake_create, 40000); await idle();
const conn=(await call('pearnly_cowork.connections.api.records', {{limit: 100}}, 'GET')).find(r=>r.name==={js_value(params["connection"])});
frappe.pearnly.intake_targets.state=async()=>({{connections:{{express:conn}},agent:{{online:true,computers:1,writers_known:1}}}});
"""


# 选「69EXP」那个文件夹后账套那一格的样子；再点上剩下的那本，看能不能选
READ = """
const read=async(d,folder,account)=>{
  await until(()=>(d.fields_dict[folder].df.options||[]).some(o=>/69EXP/i.test(o.label||o)), 30000); await sleep(800);
  const before=d.get_value(account)||'';
  const hit=d.fields_dict[folder].df.options.find(o=>/69EXP/i.test(o.label||o)); await d.set_value(folder, hit.value||hit); await sleep(1500);
  const options=(d.fields_dict[account].df.options||[]).filter(o=>o&&(o.value||o)).map(o=>({value:o.value||o,label:o.label||o}));
  const picked=d.get_value(account)||''; await d.set_value(account, options[0]&&options[0].value); await sleep(500);
  return {before, picked, options, chosen: d.get_value(account)||''}; };
"""


def steps(params, camera_code=None):
    stored = f"localStorage.setItem('pearnly.intake.account_set.'+{js_value(params['connection'])}, "
    dialog = lambda last: JS + READ + _mine_only(params) + f"""
{stored}{js_value(last)});
const d=await frappe.pearnly.intake_create(k=>__(k), ()=>{{}});
d.fields_dict.target.$wrapper.find('.pearnly-choice-card[data-value="express"]').trigger('click');
const seen=await read(d,'company','year');"""
    return [
        {"name": "网页新建录入", "shot": True, "file": "1-upload", "js": dialog("") + "return seen;"},
        {"name": "网页新建录入：上次选的是不见了的那本", "file": "2-upload-last", "js": dialog(params["used"]).replace("const d=await", "cur_dialog&&cur_dialog.hide(); const d=await")
         + "d.hide(); return seen;"},
        {"name": "录入规则新建", "shot": True, "file": "3-rule", "js": JS + READ + _mine_only(params) + f"""
{stored}''); frappe.set_route('pearnly-intake','folders');
await until(()=>frappe.get_route()[1]==='folders'&&all('.page-head .primary-action')[0], 25000); await idle(); await sleep(800);
all('.page-head .primary-action')[0].click();
await until(()=>window.cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict.account_set_key, 20000); await sleep(800);
const d=cur_dialog; d.fields_dict.target.$wrapper.find('.pearnly-choice-card[data-value="express"]').trigger('click');
const seen=await read(d,'year','account_set_key'); return seen;"""},
        {"name": "录入规则：打开原有任务", "shot": True, "file": "4-rule-edit", "js": JS + READ + _mine_only(params) + f"""
{stored}{js_value(params["left"])}); window.cur_dialog&&cur_dialog.hide(); await sleep(600);
const row=await until(()=>all('.result .list-row-container a, .result .list-row-container .list-subject').find(e=>/Flow left task/.test(e.textContent)), 15000);
if(!row) return {{error:'no task row'}}; row.click();
await until(()=>window.cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict.account_set_key, 20000); await sleep(1500);
const seen=await read(cur_dialog,'year','account_set_key'); cur_dialog.hide(); return seen;"""},
        {"name": "待处理可换的账套", "js": JS + f"""
const found=await call('pearnly_cowork.assistant.pending_api.account_sets', {{document: {js_value(params["ticket"])}}}, 'GET');
return {{current: found.current, options: (found.account_sets||[]).map(o=>({{value:o.key,label:o.label}}))}};"""},
        {"name": "转到 CC", "js": "setTimeout(()=>{location.href='/assistant?view=tasks';}, 50); return {};", "wait_ms": 8000},
        {"name": "CC 定时任务：打开原有任务", "shot": True, "file": "5-task-edit", "js": JS.replace("$.active===0", "true") + """
const task=await until(()=>all('[data-task="CWFR-flow-left"] button')[0], 30000); if(!task) return {error:'no task', text: document.body.innerText.slice(0,600)};
task.click(); await sleep(1500);
const pickOf=test=>all('select.cc-input').find(s=>[...s.options].some(o=>test(o.textContent)));
const set=(s,v)=>{Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype,'value').set.call(s,v);s.dispatchEvent(new Event('change',{bubbles:true}));};
const folder=await until(()=>pickOf(t=>/69EXP$/i.test(t)), 15000); if(!folder) return {error:'no folder', options: all('select.cc-input').map(s=>[...s.options].map(o=>o.textContent))};
const save=()=>all('[role=dialog] button[data-primary], .cc-modal button[data-primary]').pop(); const before=folder.value, saveable=save()?!save().disabled:null;
set(folder,[...folder.options].find(o=>/69EXP$/i.test(o.textContent)).value); await sleep(1500);
const book=await until(()=>pickOf(t=>/Flow Left Co/.test(t)), 10000); if(!book) return {error:'no account set', options: all('select.cc-input').map(s=>[...s.options].map(o=>o.textContent))};
const picked=book.value; const options=[...book.options].filter(o=>o.value).map(o=>({value:o.value,label:o.textContent}));
set(book, options[0].value); await sleep(500);
const out={before, saveable, picked, options, chosen: book.value};
all('[role=dialog] button, .cc-modal button').find(b=>/^取消$/.test(b.textContent.trim()))?.click(); return out;"""},
        {"name": "CC 定时任务：按公司新建", "shot": True, "file": "6-task-company", "js": JS.replace("$.active===0", "true") + """
const opener=()=>all('button').find(b=>/新建定时任务/.test(b.textContent)); await until(opener, 20000); opener().click();
const company=await until(()=>all('[role=dialog] button, .cc-modal button, [role=option]').find(b=>b.textContent.includes('0994000777086')), 20000);
if(!company) return {error:'no company', text: document.body.innerText.slice(0,600)}; company.click(); await sleep(2500);
const set=(s,v)=>{Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype,'value').set.call(s,v);s.dispatchEvent(new Event('change',{bubbles:true}));};
const book=await until(()=>all('select.cc-input').find(s=>[...s.options].some(o=>/locb/i.test(o.textContent))), 15000);
if(!book) return {error:'no account set', options: all('select.cc-input').map(s=>[...s.options].map(o=>o.textContent)), text: document.body.innerText.slice(0,900)};
const picked=book.value; const options=[...book.options].filter(o=>o.value).map(o=>({value:o.value,label:o.textContent}));
set(book, options[0].value); await sleep(500); return {picked, options, chosen: book.value};"""},
        {"name": "到 CC 新对话", "js": "setTimeout(()=>{location.href='/assistant';}, 50); return {};", "wait_ms": 8000},
        {"name": "CC 新对话的账套", "shot": True, "file": "7-new-chat", "js": CC + f"""
await toMode('chat'); await until(()=>q('[data-slot="cc-chin-company"]')); const company=await pickCompany({js_value(params["company"])});
const chip=()=>q('[data-slot="cc-ledger-chip"]'); if(!(await until(chip,120))) return {{error:'no account set chip', company}}; await sleep(800);
const before=chip().innerText.trim(); press(chip()); await until(()=>qa('.cc-menu-item').length>0,40);
const options=qa('.cc-menu-item').map(e=>e.innerText.trim()); qa('.cc-menu-item')[0]?.click(); await sleep(600);
const sent=await say('flow left over'); const sid=()=>new URLSearchParams(location.search).get('c')||''; await until(()=>!!sid(),80);
const read=sid()?((await call('pearnly_core.assistant.api.ledgers',{{session_id:sid()}}))||{{}}):{{}};
return {{company, before, options, sent, current: read.current||'', after: (read.options||[]).map(o=>o.label)}};"""},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    out = []
    for name in ("网页新建录入", "网页新建录入：上次选的是不见了的那本", "录入规则新建", "录入规则：打开原有任务", "CC 定时任务：打开原有任务", "CC 定时任务：按公司新建"):
        seen = by.get(name) or {}
        options = seen.get("options") or []
        out.append({"case": f"{name}：剩下的那本不自动选上，选项带位置，点了照选", "seen": seen,
                    "ok": seen.get("picked") == "" and not seen.get("before") and len(options) == 1 and params["left"] in options[0]["label"].lower()
                    and (seen.get("chosen") or "").lower() == params["left"] and not seen.get("saveable")})
    ticket, chat, left = by.get("待处理可换的账套") or {}, by.get("CC 新对话的账套") or {}, params["left"]
    out.append({"case": "待处理可换的账套：只剩的那本名字带位置、不替人选", "seen": ticket,
                "ok": not ticket.get("current") and [left in o["label"].lower() for o in ticket.get("options") or []] == [True]})
    out.append({"case": "CC 新对话的账套下拉：只剩的那本名字带位置、不替人选", "seen": chat,
                "ok": "Flow Left Co" not in (chat.get("before") or "Flow Left Co") and [left in o.lower() for o in chat.get("options") or []] == [True]})
    out.append({"case": "选它开了对话：这段对话就用它，公司记住的选择没动、名字照旧带位置", "seen": chat,
                "ok": bool(chat.get("current")) and [left in o.lower() for o in chat.get("after") or []] == [True]})
    return out


def verify(lab, manifest, params, camera_code=None):
    seen, left, used = params["line"], params["left"], params["used"]
    listed = lambda name: (not seen[name]["picked"] and left in seen[name]["text"] and seen[name].get("after_tap") == left)
    alone = params["unattended"]
    return [
        {"case": "定时任务到点：没选过、一直写的那本不见了 → 停，不选剩下的", "seen": alone["stopped"],
         "ok": (alone["stopped"] or {}).get("stop") == "cowork.folder.account_set_away" and not alone["stopped"].get("key")},
        {"case": "定时任务：人在待处理选了剩下那本 → 记住，之后不再因为那本不见了停", "seen": alone,
         "ok": alone["remembered"] and (alone["after"] or {}).get("stop") != "cowork.folder.account_set_away"},
        {"case": "LINE 打税号：公司选过的那本不见了，列出剩下的、带位置，点了才选", "seen": seen["chosen"], "ok": listed("chosen")},
        {"case": "LINE 打税号：没选过、一直写的那本不见了，同样列出来", "seen": seen["written"], "ok": listed("written")},
        {"case": "LINE 打税号：两本都在，两本都列、带位置", "seen": seen["both"],
         "ok": not seen["both"]["picked"] and left in seen["both"]["text"] and used in seen["both"]["text"]},
        {"case": "LINE 打税号：说不出用的是另一本（没选过、没写过），只对上一本照旧直接选上（用户 12-22）", "seen": seen["nothing_known"],
         "ok": seen["nothing_known"]["picked"] == left},
    ]
