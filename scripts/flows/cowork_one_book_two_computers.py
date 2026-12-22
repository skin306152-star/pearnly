"""流程用例：Cowork 同一本账经两台电脑（各配一条自己的连接）报上来，选账套处只列一本；选它以后直写与代录都写到自己那台电脑
（12-22 cc-models-2 发现列成两本、选到同事那条的代录说没有能写的电脑；12-23 修，`connections.service.FACT_KEYS` 漏放行文件号）。

实验栈里没有真的 CC 桌面版：电脑沿用 `cowork_office_writer.py` 的造法（按心跳真实入口报、按正式入口领单与回执）。同事 B 的电脑在
第一条连接上报 ``FLOWOP``，本人 A 的在第二条连接上报同一个文件号的 ``FLOWOPB``（两种写法）。

1. 造数据时核：公司账套只有一本、带两处；按连接看仍各有一行（定时任务、自动推按自己那条找得到）；以前存下的三种编号（两处按路径算的、
   「连接|键」）读时都认回这一本，会话里存着旧编号的照样是「已选」。
2. 代录：A 的电脑关着、B 的在线，票上原来指着 B 那条连接；A 开代录对话（默认就是这一本）交单 → 钉在 A 自己那台、写进第二条连接，
   B 那台领不到；A 的上线就领到、录成。
3. 页面直写：新建页选这家，账套胶囊只有一本、已默认选好；建计划、点「写入」、按计划开始、推送；两台都在线、B 那条
   连接排在前面 → 交在 A 自己那台的连接上，那台领到、B 那台领不到。
不连 Express、不调模型（假智能体 `lab_agents.py` 照 [lab-tool] 调工具）。cleanup 删会话与造的数据。
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cc_conversation_ledger import CHIP, READY, RESULT  # noqa: E402
from cc_lib import JS, user_month  # noqa: E402
from cowork_office_writer import A, B, DEVICES, SEED  # noqa: E402
from cowork_operator_lib import CLEANUP, LABEL  # noqa: E402

TITLE = "Cowork 同一本账两台电脑各配一条连接：选账套只列一本，选它以后直写、代录都写到自己那台电脑，以前存下的编号照样认得"
COMPANY = "Flow Operator Co"

DROP = f'''
def drop():
    from pearnly_core.assistant import sessions
    from pearnly_core.express_operator import tasks
    frappe.set_user({A!r})
    named = frappe.get_all("Cowork Company", filters={{"title": {COMPANY!r}}}, pluck="name", limit_page_length=20)
    for name in frappe.get_all(tasks.DOCTYPE, filters={{"owner": {A!r}, "company_title": {COMPANY!r}}}, pluck="name", limit_page_length=50):
        frappe.db.set_value(tasks.DOCTYPE, name, "status", "stopped")
    for sid in frappe.get_all("Pearnly Assistant Session", filters={{"user": {A!r}, "project": ["in", named or ["-"]]}},
                              pluck="session_id", limit_page_length=50):
        sessions.delete(sid)
    frappe.db.commit()
'''
TAKE = '''
from datetime import datetime, timedelta, timezone
from pearnly_cowork.companion import credentials, receipt_auth, transport
def seen(machine, online):
    frappe.db.set_value(credentials.DOCTYPE, machine.credential_id, "last_seen_at",
                        datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=0 if online else 1), update_modified=False)
    frappe.db.commit()
def take(token, finish=True):
    """按正式领单入口领一次，领到就照写完回执；回领到的单据。"""
    got = transport.lease(credentials.authenticate(token), {})
    frappe.db.commit()
    jobs = got.get("jobs") or []
    for job in jobs if finish else []:
        transport.acknowledge(receipt_auth.authenticate(token, job["log_id"]), {"log_id": job["log_id"], "result": "success"})
        frappe.db.commit()
    return [job.get("history_id") for job in jobs]
'''


def prepare(lab, manifest):
    site, tag = manifest["site"], uuid.uuid4().hex[:6].upper()
    lab.python(site, f'frappe.db.set_value("User", {A!r}, "language", "zh")\nfrappe.db.commit()\nprint("{{}}")')
    # 同一段造电脑的代码，写法（路径与根目录）换成变量：两台电脑对同一本账各有各的写法
    seed = SEED.replace('"path": "FLOWOP", "root": "D:\\\\FLOWOP"', '"path": spelled[0], "root": spelled[1]')
    if seed == SEED:
        raise RuntimeError("cowork_office_writer.SEED changed: the spelling was not replaced")
    out = lab.python(site, CLEANUP + DROP + "drop()\ntokens = {}\nspelled = ('FLOWOP', 'D:\\\\FLOWOP')\n" + seed + TAKE + f"""
from pearnly_core.assistant import ledger as conversation_ledger, sessions
from pearnly_core.express_operator import api, tasks
from pearnly_cowork.companies import identity, provider, service as company_service, tasks as company_tasks
frappe.db.set_value("Cowork ERP Connection", conn["name"], "allowed_users", frappe.as_json([{A!r}, {B!r}]))
theirs = computer([{B!r}])
first, spelled = conn, ("FLOWOPB", "E:\\\\FLOWOPB")
frappe.set_user({A!r})
conn = connections.configure(ws, "express", uuid4().hex, {LABEL!r}, {{**conf, "account_set": "FLOWOPB", "express_root": "E:\\\\FLOWOPB"}},
                             users=[{A!r}, {B!r}])
refresh = connections.request_refresh(conn["name"], uuid4().hex)
listed = {{**observation["account_sets"][0], "source_id": "FLOWOPB"}}
listed["attributes"] = {{**listed["attributes"], "root": "E:\\\\FLOWOPB"}}
connections.install_snapshot(conn["name"], {{**observation, "account_sets": [listed]}}, refresh["request_id"], conn["revision"],
    {{"complete": True, "account_set": "FLOWOPB", "root_key": "E:\\\\FLOWOPB", "mappings": {{"accounts": [], "clients": []}},
     "supplier_profiles": {{}}, "bank_index": [], "reported_config": {{}}}})
frappe.db.commit()
mine = computer([{A!r}])
second, conn = conn, first
own_key = "flowopb"
pool.put_facts(frappe.get_doc("Cowork ERP Connection", second["name"]), own_key, {{"reported_customers": [], "reported_suppliers": []}},
               device="lab", routine=False, now=frappe.utils.now_datetime())
frappe.db.commit()
def remembered(number):
    # 票上原来的去向是同事那条连接（`recognized`）；付款与科目在自己那条上也记住，推送没有要问的
    name = recognized(number)
    application.save_choices(name, second["name"], own_key, json.dumps([
        {{"kind": "payment", "subject": "purchase|0107561000013", "value": "credit", "label": "Flow seller"}},
        {{"kind": "account", "subject": "purchase|0107561000013", "value": "5300", "label": "Flow seller"}}]))
    frappe.db.commit()
    return name
company_service.forget_cache()
row = company_service.get(company["id"])
offered = provider.ledgers(company["id"], period, "", {A!r})
books = company_service.listed_books(row, None)
olds = [identity.book_id(first["name"], "flowop"), identity.book_id(second["name"], own_key), provider.ledger_id(second["name"], own_key)]
mapped = [provider.canonical_ledger(company["id"], old) for old in olds]
places = {{c["name"]: [item["key"] for item in company_tasks.listed_books_of(company["id"], c["name"]) or []] for c in (first, second)}}
# 代录：本人的关着、同事的在线
seen(mine["machine"], False)
name = remembered("FLOW-ONE-{tag}-1")
made = sessions.create(project=company["id"], period=period, mode="operator")
frappe.db.commit()
sid = frappe.db.get_value("Pearnly Assistant Session", {{"operator_task": made["task"]}}, "session_id")
frappe.db.set_value("Pearnly Assistant Session", {{"session_id": sid}}, "project_ledger", olds[0], update_modified=False)  # 升级前选的：存着旧编号
frappe.db.commit()
held = conversation_ledger.of_session(sid)
handed = api.hand_in(company["id"], made["task"], [name])
frappe.db.commit()
record = frappe.db.get_value("Cowork OCR History", name, "last_push_record")
operator = {{"doc": name, "results": handed.get("results"), "session": held and [held["status"], held["id"]],
            "record": frappe.db.get_value("Cowork Push Record", record or "", ["connection", "account_key", "route_device"], as_dict=True)}}
their_token, my_token = tokens[theirs["machine"].credential_id], tokens[mine["machine"].credential_id]
operator["theirs"] = take(their_token)
seen(mine["machine"], True)
operator["mine"] = take(my_token)
operator["end"] = frappe.db.get_value("Cowork Push Record", record or "", "status")
direct = remembered("FLOW-ONE-{tag}-2")
frappe.db.set_value("Cowork ERP Connection", first["name"], "modified", frappe.utils.now_datetime(), update_modified=False)  # 同事那条排在前面
seen(theirs["machine"], True)
seen(mine["machine"], True)
print(json.dumps({{"company": company["id"], "offered": offered, "places": places, "mapped": mapped, "olds": olds,
    "books": [[item["identity"], sorted(item["places"])] for item in books], "first": first["name"], "second": second["name"],
    "devices": {{"theirs": theirs["device"], "mine": mine["device"]}}, "tokens": [their_token, my_token], "operator": operator, "direct": direct}},
    default=str))
""")
    say = "ob" + uuid.uuid4().hex[:6]
    plan = {"name": "pearnly_write_plan", "input": {"documents": [out["direct"]]}}
    push = {"name": "cowork_push_documents", "input": {"documents": [out["direct"]]}}
    return {**out, "tag": say, "cases": [], "open_line": f"{say} 这家这个月的票",
            "plan_line": f"{say} 把这张录进 Express [lab-tool]{json.dumps(plan)}[/lab-tool]",
            "push_line": f"{say} [lab-tool]{json.dumps(push)}[/lab-tool]"}


def steps(params, camera_code=None):
    sid = "new URLSearchParams(location.search).get('c')||''"
    return [
        {"name": "新建页", "js": JS + RESULT + "const switched=await toMode('chat'); await until(()=>q('[data-slot=\"cc-chin-company\"]')); "
         f"const picked=await pickCompany({json.dumps(COMPANY)}); "
         "const chip=()=>q('[data-slot=\"cc-ledger-chip\"]'); const found=!!(await until(chip,120)); const chosen=(chip()?.innerText||'').trim(); "
         "if(found) press(chip()); await until(()=>qa('.cc-menu-item').length>0,40); const options=qa('.cc-menu-item').map(e=>e.innerText.trim()); "
         "qa('.cc-menu-item')[0]?.click(); await sleep(300); "
         f"const sent=await say({json.dumps(params['open_line'])}); "
         f"const replied=await until(()=>replies().some(e=>e.innerText.includes('[lab-agent]')&&e.innerText.includes({json.dumps(params['tag'])})),240); "
         f"await until(()=>!q('[data-slot=\"cc-run-indicator\"]'),80); await until(()=>!!({sid}),80); const session={sid}; "
         "const read=session?((await call('pearnly_core.assistant.api.ledgers',{session_id:session}))||{}):{}; "
         "return {switched, picked, found, chosen, options, sent, replied, current: read.current||'', asked: asked()};"},
        {"name": "建写入计划", "js": JS + RESULT + f"const turn=await toolTurn({json.dumps(params['plan_line'])},'pearnly_write_plan'); "
         f"const r=turn.result||{{}}; window.__plan=r.plan||''; const chip=await until(()=>!!q({json.dumps(CHIP)}),80); "
         f"const label=q({json.dumps(CHIP)})?.innerText.trim()||''; q({json.dumps(CHIP)})?.click(); "
         "const replied=chip&&await until(()=>replies().some(e=>e.innerText.includes('[lab-agent] '+label)),240); "
         "await until(()=>!q('[data-slot=\"cc-run-indicator\"]'),80); "
         "return {status: r.status||'', count: r.count, skipped: r.skipped||[], chip, replied, asked: asked(), raw: r.unparsed||''};"},
        {"name": "按计划推送", "js": JS + RESULT + "const plan=window.__plan||''; "
         f"const line={json.dumps(params['tag'] + ' [lab-tool]')}+JSON.stringify({{name:'pearnly_write_start', input:{{plan}}}})+'[/lab-tool]'; "
         "const started=(await toolTurn(line,'pearnly_write_start')).result||{}; "
         f"const turn=await toolTurn({json.dumps(params['push_line'])},'cowork_push_documents'); const r=((turn.result||{{}}).results||[])[0]||{{}}; "
         "return {started: started.status||'', status: r.status||'', reason: r.reason||'', asked: asked(), raw: (turn.result||{}).unparsed||''};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    opened, plan, pushed = (by.get(name) or {} for name in ("新建页", "建写入计划", "按计划推送"))
    label = params["offered"]["options"][0]["label"] if params["offered"]["options"] else ""
    return [
        {"case": "新建页选了公司：账套已默认选好，点开只有一本", "seen": opened,
         "ok": bool(opened.get("picked")) and bool(label) and opened.get("chosen") == label and opened.get("options") == [label]
         and opened.get("current") == params["offered"]["default"] and opened.get("asked") == 0},
        {"case": "建计划不问账套，点「写入」", "seen": plan,
         "ok": plan.get("status") == "ready" and plan.get("count") == 1 and bool(plan.get("replied")) and plan.get("asked") == 0},
        {"case": "按计划开始、推送交出去了", "seen": pushed, "ok": pushed.get("started") == "started" and pushed.get("status") in ("sent", "queued")},
    ]


def verify(lab, manifest, params, camera_code=None):
    theirs, mine = params["tokens"]
    got = lab.python(manifest["site"], TAKE + f"""
record = frappe.db.get_value("Cowork OCR History", {params['direct']!r}, "last_push_record")
row = frappe.db.get_value("Cowork Push Record", record or "", ["connection", "account_key"], as_dict=True) or {{}}
seen(credentials.authenticate({theirs!r}), True)
seen(credentials.authenticate({mine!r}), True)
out = {{**row, "records": frappe.db.count("Cowork Push Record", {{"history": {params['direct']!r}}}), "theirs": take({theirs!r}), "mine": take({mine!r})}}
out["end"] = frappe.db.get_value("Cowork Push Record", record or "", "status")
print(json.dumps(out, default=str))
""")
    one = params["offered"]["default"]
    both = sorted([[params["first"], "flowop"], [params["second"], "flowopb"]])
    op, own = params["operator"], {"connection": params["second"], "account_key": "flowopb"}
    return [
        {"case": "公司账套只有一本、带两条连接各一处，默认就是它；按连接看各自找得到", "seen": {k: params[k] for k in ("offered", "books", "places")},
         "ok": bool(one) and len(params["offered"]["options"]) == 1 and params["books"] == [[one, both]]
         and params["places"] == {params["first"]: ["flowop"], params["second"]: ["flowopb"]}},
        {"case": "以前存下的编号（两处按路径算的、连接|键）都认回这一本，会话存着旧的仍是已选", "seen": [params["mapped"], op["session"]],
         "ok": params["mapped"] == [one] * 3 and one not in params["olds"] and op["session"] == ["set", one]},
        {"case": "代录：本人的关着、同事的在线，钉在本人那台、写进他那条连接；同事领不到，本人上线领到录成", "seen": op,
         "ok": op["record"] == {**own, "route_device": params["devices"]["mine"]} and op["theirs"] == [] and op["mine"] == [op["doc"]]
         and op["end"] == "success"},
        {"case": "直写：两台都在线、同事那条连接排在前面，交在本人那台的连接上，只有一条推送记录，同事领不到、本人领到录成", "seen": got,
         "ok": {k: got.get(k) for k in own} == own and got.get("records") == 1 and got.get("theirs") == [] and got.get("mine") == [params["direct"]]
         and got.get("end") == "success"},
    ]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], CLEANUP + DROP + f"""
drop()
cleanup()
frappe.db.delete({DEVICES!r}, {{"label": {LABEL!r}}})
frappe.db.commit()
print("{{}}")
""")
