"""流程用例：接 Express 的单停在「要人选」，答完重写时的真实并发（12-28；12-27 `push.requeue_answered` 那两笔原来只有替身用例）。

每一方是一个独立进程、自己的数据库连接（`erp_express_answer_worker`），等齐了一起动手，走产品真入口：单据页「选一次」、网页待处理、LINE 答完重写、
每分钟巡检、作废。
0. 页面（D-186）：单据页弹窗里选好了还没点「保存」，别处先答掉；再点「保存」→ 弹窗收起、写这张此刻的状态，不说「没有权限」，也不说「已保存」；
1. 同一张两处同时答：只排一件写账件，不留下要问的，后到的不报「记录已存在」；
2. 三个人各连着答同样 8 张、巡检同时在跑：每张只有一件；
3. 答完、重写之前被别的连接锁住：锁 10 秒（等锁超时 1205 一次）自己重来写成；锁到重来用尽，不报错、单留在「排队中」，巡检接着写、只有一件；
4. 重写成了死锁的牺牲者（1213）：待处理、LINE 都自己重来写成；
5. 答题与作废同时：作废了的单没有还能写的件。
备数同 `erp_express_send_concurrency`：主档放种子，cleanup 先删种子、撤写账件、作废单据。
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from desk_list import ACTION, IDLE  # noqa: E402
from erp_lib import company, void_documents, warehouses  # noqa: E402

TITLE = "ERP 答完题重写的真实并发：几处同时答、巡检同时跑、等锁超时、死锁、同时作废，都只写一件、不停在没有原因的「停下」上"
ADMIN = "admin@erp.regression"
# 每一段用哪几张
DOCS = {"page": 1, "twice": 6, "crowd": 8, "timeout_web": 1, "timeout_line": 1, "deadlock_web": 1, "deadlock_line": 1, "void": 6}


def prepare(lab, manifest):
    co, tag = company(manifest), uuid.uuid4().hex[:8]
    warehouses(manifest)
    return {**lab.python(manifest["site"], f"""
from pearnly_core.write_precheck import api as precheck_api, contracts as rules
from pearnly_erp_portal.express import api as express_api, facts, push, target
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.purchasing import entry as purchase, suppliers
frappe.set_user({ADMIN!r})
co, tag = {co!r}, {tag!r}
companies.set_active_company(co)
key = target.pick(push._company(co), frappe.utils.today())["book"]["key"]
seeded = facts.load(key) is None
if seeded:
    mapping = {{"fallback_acc": "51-03-00-00", "vat_input_acc": "11-06-01-00", "ap_acc": "21-01-01-00", "revenue_acc": "41-01-00-00",
               "vat_output_acc": "21-04-01-00", "ar_acc": "11-03-01-00"}}
    facts.save(key, {{"version": 2, "customers": [], "suppliers": [], "products": [], "warehouses": [{{"code": "01", "name": "W"}}],
                     "settings": {{"mainloc": "01"}}, "stock": [], "departments": [],
                     "facts": {{"accounts": [{{"code": c, "name": c, "type": c[0]}} for c in mapping.values()],
                               "mapping": mapping, "catalog": {{"isacc_candidates": []}}}}}})
queue, push.queue = push.queue, lambda doctype, name: None  # 后台准备在下面照做（只在这个进程里）
data, made = facts.load(key), {{}}
try:
    for part, count in {DOCS!r}.items():
        made[part] = []
        for n in range(count):
            no = f"ANS-{{tag}}-{{part}}-{{n}}"
            supplier = suppliers.create_supplier(supplier_name="flow answer " + no)["name"]
            name = purchase.post({{"company": co, "supplier": supplier, "doc_date": frappe.utils.today(), "currency": "THB", "fx_rate": 1,
                                  "has_vat": 1, "price_mode": "exclusive", "doc_kind": "purchase_invoice", "update_stock": 0, "doc_no": no,
                                  "printed_total": 107, "lines": [{{"item_type": "service", "description": "flow answer", "qty": 1,
                                  "unit_price": 100, "vat_rate": 7}}]}}, request_id="flow-" + no)["name"]
            frappe.db.set_value(push.PURCHASE, name, {{"ledger_state": "queued", "ledger_reason": "", "ledger_target": "express"}}, update_modified=False)  # 同 `push.queue` 记的
            frappe.db.commit()
            push.send(push.PURCHASE, name)
            frappe.db.commit()
            row = frappe.db.get_value(push.PURCHASE, name, ["ledger_state", "ledger_reason", "ledger_needed", "ledger_job"], as_dict=True)
            answers = []
            for item in json.loads(row.ledger_needed or "[]"):
                options = [one for one in express_api._options(item, data) if one.get("code")]
                if options:
                    answers.append({{"kind": item["kind"], "subject": item["subject"], "value": options[0]["code"]}})
            card = precheck_api.card(co, ["P:" + name])
            keyed = [{{"key": item["key"], "value": next(str(one["code"]) for one in item["options"] if one.get("code"))}}
                     for item in rules.items_of(card) if item.get("options") and any(one.get("code") for one in item["options"])]
            made[part].append({{"doc": name, "state": row.ledger_state, "reason": row.ledger_reason, "job": row.ledger_job, "answers": answers, "keyed": keyed}})
finally:
    push.queue = queue
frappe.db.commit()
print(json.dumps({{"key": key, "seeded": seeded, "made": made}}))
"""), "company": co, "tag": tag, "cases": []}


# 容器里：一段里的几个进程等齐了一起动手；读完回每一方的结果
RUN = '''
import os, subprocess, tempfile, time
WORKER = "/workspace/scripts/flows/erp_express_answer_worker.py"
def together(*jobs):
    folder = tempfile.mkdtemp()
    go = os.path.join(folder, "go")
    running = [subprocess.Popen([os.path.abspath("../env/bin/python"), "-W", "ignore", WORKER, frappe.local.site, what, json.dumps(args),
                                 os.path.join(folder, str(at)), go], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for at, (what, args) in enumerate(jobs)]
    until = time.time() + 120
    while time.time() < until and not all(os.path.exists(os.path.join(folder, str(at))) for at in range(len(jobs))):
        time.sleep(0.05)
    open(go, "w").close()
    out = []
    for (what, _args), one in zip(jobs, running):
        said, wrong = one.communicate(timeout=240)
        line = next((row for row in said.splitlines() if row.startswith("RESULT ")), "")
        out.append({"who": what, **(json.loads(line[7:]) if line else {"ok": False, "error": "no result", "text": wrong[-600:]})})
    return out
def state(name):
    frappe.db.rollback()
    row = frappe.db.get_value("Purchase Document", name, ["status", "ledger_state", "ledger_reason", "ledger_job", "ledger_needed"], as_dict=True)
    live = frappe.get_all("Pearnly CC Job", filters={"source_doctype": "Purchase Document", "source_name": name, "status": ["!=", "cancelled"]}, pluck="name")
    return {"doc": name, "status": row.status, "state": row.ledger_state, "reason": row.ledger_reason or "", "needed": row.ledger_needed or "", "job": row.ledger_job or "", "live": live}
def request_key(name):
    from pearnly_erp_portal.express import push
    return "erp:" + push.DIRECTIONS["Purchase Document"] + ":" + push.document("Purchase Document", name)["ref"]
def counters():
    return {name: int(value) for name, value in frappe.db.sql("SHOW GLOBAL STATUS WHERE Variable_name IN ('Innodb_deadlocks')")}
'''


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], RUN + f"""
made, co = json.loads({json.dumps(json.dumps(params['made']))}), {params['company']!r}
def of(item):
    return {{"doc": item["doc"], "answers": item["answers"], "keyed": item["keyed"], "company": co}}
out = {{"before": counters()}}
out["page"] = state(made["page"][0]["doc"])
out["twice"] = [[together(("web_answer", of(item)), ("pending_answer" if n % 2 else "line_answer", of(item))), state(item["doc"])] for n, item in enumerate(made["twice"])]
crowd = {{"docs": [{{key: item[key] for key in ("doc", "answers", "keyed")}} for item in made["crowd"]], "company": co}}
out["crowd"] = [together(*[("several", {{**crowd, "seed": seed}}) for seed in range(3)], ("poll", {{"rounds": 4}})), [state(item["doc"]) for item in made["crowd"]]]
for part, blocker in (("timeout", "hold_rewrite"), ("deadlock", "deadlock_rewrite")):
    for who in ("web", "line"):
        item = made[part + "_" + who][0]
        args = {{"doc": item["doc"], **({{"seconds": 45 if who == "web" else 10}} if part == "timeout" else {{"request_key": request_key(item["doc"])}})}}
        what = "line_answer" if who == "line" else "web_answer" if part == "timeout" else "pending_answer"
        ran = together((blocker, args), (what, {{**of(item)}}))
        after = state(item["doc"])
        patrol = together(("poll", {{}}))
        out[part + "_" + who] = [ran, after, patrol, state(item["doc"])]
out["void"] = [[together(("web_answer" if n % 2 else "line_answer", of(item)), ("void", {{"doc": item["doc"]}})), state(item["doc"])] for n, item in enumerate(made["void"])]
out["after"] = counters()
print(json.dumps(out, default=str))
""")

    def written_once(seen):
        return seen["state"] == "queued" and len(seen["live"]) == 1 and seen["job"] == seen["live"][0] and not seen["needed"]

    def said(rows):  # 后到的看单据此刻的样子：没有权限、数据库的话都不许出现（D-186）
        errors = [row.get("error") for row in rows] + [one[1] for row in rows if isinstance(row.get("out"), list) for one in row["out"]]
        return [error for error in errors if error not in (None, "ok")]

    def brief(rows):
        return [{key: row.get(key) for key in ("who", "ok", "error", "seconds", "out")} for row in rows]

    everything = [item for part in params["made"].values() for item in part]
    checks = [{"case": "every document stops on a choice first (the setup is real)", "saved": [[item["state"], item["reason"], len(item["answers"]), len(item["keyed"])] for item in everything],
               "ok": all(item["state"] == "held" and str(item["reason"]).startswith("choice_needed") and item["answers"] and item["keyed"] and not item["job"] for item in everything)},
              {"case": "answered elsewhere while the dialog was open: one write job", "saved": got["page"], "ok": written_once(got["page"])},
              {"case": "answered in two places at once: one write job each, nothing asked any more", "saved": [[brief(ran), seen] for ran, seen in got["twice"]],
               "ok": all(written_once(seen) and not said(ran) for ran, seen in got["twice"])},
              {"case": "three people answer the same documents while the minute check runs: one write job each", "saved": [brief(got["crowd"][0]), got["crowd"][1]],
               "ok": all(written_once(seen) for seen in got["crowd"][1]) and not said([{"out": row["out"]} for row in got["crowd"][0]])}]
    ran, after, patrol, final = got["timeout_web"]
    checks.append({"case": "locked until the retries run out: no error, the document stays queued without a reason", "saved": [ran, after],
                   "ok": ran[1]["ok"] is True and ran[1]["seconds"] > 20 and after["state"] == "queued" and not after["reason"] and not after["job"] and not after["live"]})
    checks.append({"case": "the minute check then writes it, once", "saved": [patrol, final], "ok": patrol[0]["ok"] and written_once(final)})
    for name in ("timeout_line", "deadlock_web", "deadlock_line"):
        ran, after, _patrol, final = got[name]
        checks.append({"case": f"{name}: the rewrite starts over by itself and writes once", "saved": [ran, after, final],
                       "ok": ran[1]["ok"] is True and written_once(after) and final["live"] == after["live"] and (name != "timeout_line" or ran[1]["seconds"] > 7)})
    checks.append({"case": "the database counted the deadlocks", "saved": [got["before"], got["after"]],
                   "ok": got["after"].get("Innodb_deadlocks", 0) - got["before"].get("Innodb_deadlocks", 0) >= 2})
    checks.append({"case": "answered and voided at once: a voided document has nothing left to write, one not voided is written once", "saved": [[brief(ran), seen] for ran, seen in got["void"]],
                   "ok": all((not seen["live"] and seen["state"] != "queued") if seen["status"] == "void" else written_once(seen) for _ran, seen in got["void"])
                   and any(seen["status"] == "void" for _ran, seen in got["void"])})
    return checks


def steps(params, camera_code=None):
    item = params["made"]["page"][0]
    return [{"name": "晚一步点保存", "shot": True, "js": (
        IDLE + ACTION + "const wait=async(f,n=80)=>{for(let k=0;k<n;k++){const v=f();if(v)return v;await new Promise(r=>setTimeout(r,250));}return null;};"
        f"const name={json.dumps(item['doc'])}, answers={json.dumps(json.dumps(item['answers']))}; await idle();"
        "frappe.set_route('pearnly-purchase', name); await idle(); await wait(()=>document.querySelector('.page-head .page-title')); await new Promise(r=>setTimeout(r,1200)); await idle();"
        "if(!await action('Express')) return {button:false};"
        "const shown=()=>window.cur_dialog&&cur_dialog.$wrapper.is(':visible'); await wait(shown); await idle(); const d=cur_dialog;"
        "for(const f of Object.values(d.fields_dict).filter(f=>/^pick_\\d+$/.test(f.df.fieldname||'')&&!f.get_value())){"
        "const o=(f.df.options||[]).map(x=>typeof x==='string'?x:x.value).filter(Boolean); if(o.length) await d.set_value(f.df.fieldname,o[0]);} await idle();"
        "const asked=Object.keys(d.fields_dict).filter(n=>/^pick_\\d+$/.test(n)).length;"
        "const api='pearnly_erp_portal.express.api.answer';"
        "const other=await frappe.call({method:api,type:'POST',args:{doctype:'Purchase Document',name,answers}}); await idle();"
        "const codes=[]; $(document).on('ajaxComplete.late',(e,x,s)=>{if(String(s.url).includes('express.api.answer')) codes.push(x.status);});"
        "d.get_primary_btn().click(); const said=await wait(()=>[...document.querySelectorAll('.desk-alert')].map(e=>e.innerText.trim()).filter(Boolean).pop(),40);"
        "await idle(); await new Promise(r=>setTimeout(r,800)); $(document).off('ajaxComplete.late');"
        "return {button:true, asked, other:(other.message||{}).state, codes, said, want:frappe.pearnly.ledger_word('queued',''), saved:__('Saved'), open:!!shown(),"
        " refused:[...document.querySelectorAll('.modal.show')].map(e=>e.innerText.trim().slice(0,200))};")}]


def judge(params, results, camera_code=None):
    seen = next((row.get("value") or {} for row in results if row.get("step") == "晚一步点保存"), {})
    return [{"case": "saving a moment after someone else answered closes the dialog and shows where the document is", "seen": seen,
             "ok": bool(seen.get("asked")) and seen.get("codes") == [200] and not seen.get("open") and not seen.get("refused")
             and bool(seen.get("want")) and seen.get("want") in (seen.get("said") or "") and seen.get("saved") not in (seen.get("said") or "")}]


def cleanup(lab, manifest, params):
    names = [item["doc"] for part in params["made"].values() for item in part]
    lab.python(manifest["site"], f"""
import os
from pearnly_core.cc_desktop import jobs
from pearnly_erp_portal.express import facts
if {bool(params.get('seeded'))!r} and os.path.exists(facts._path({params['key']!r})):
    os.remove(facts._path({params['key']!r}))
for job in frappe.get_all("Pearnly CC Job", filters={{"source_name": ["in", {names!r}], "status": ["in", ["queued", "manual"]]}}, pluck="name", limit_page_length=0):
    jobs.cancel(job, "flow cleanup")
frappe.db.commit()
print("{{}}")
""")
    void_documents(lab, manifest["site"], names)
