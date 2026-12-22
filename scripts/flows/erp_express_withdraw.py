"""流程用例：ERP 直写在等电脑时撤回（用户 12-22「都按建议」：两个产品的直写、代录同一套）。

站点里照 CC 桌面版的样子登记一台销售员自己的电脑（先关着），按正式写入路径排几张销售单的写账件，借 ``erp_writer_at_claim`` 的
同一套资料与开单函数。

页面（销售员）：打开第一张 → 「Express」弹窗里有「撤回」→ 点了，状态「失败」、原因「已取消」、主按钮变「重试」→ 点重试，又是「录入中」。

站点级：
1. 页面重试后这张只有一件没撤的写账件。
2. 第二张撤回后电脑上线领单：领不到它；每分钟那一轮、晚到的后台准备都不再排；再撤一次结果不变。
3. 撤回与领单同时到，``ROUNDS`` 张各一遍：要么撤成（件撤掉、电脑没领到），要么电脑先领到（单上记「撤回中」），不会撤了又被领走。
4. 对话里撤的工具走同一个函数，回「已撤回」。
"""
from __future__ import annotations

import uuid

import erp_writer_at_claim as base
from desk_list import ACTION, IDLE
from erp_lib import codes, company, void_documents, warehouses

TITLE = "ERP 直写等电脑时撤回：弹窗撤回 → 已取消可重试；撤回后电脑上线领不到；撤回与领单同时到只成一边（12-22）"
USER = base.B
ROUNDS = 4


def prepare(lab, manifest):
    co, tag = company(manifest), uuid.uuid4().hex
    product = codes(manifest)["by_express"]["product"]
    house = next(row["name"] for row in warehouses(manifest) if row.get("express_code"))
    made = lab.python(manifest["site"], f"""
from datetime import timedelta
from pearnly_core.cc_desktop import books, devices
from pearnly_erp_portal.express import facts, push, target
key = target.pick(push._company({co!r}), frappe.utils.today())["book"]["key"]
book = frappe.get_all("Pearnly CC Book", filters={{"book_key": key}}, fields=["path", "company", "tax_id", "branch", "period_start",
                                                                            "period_end", "uid"], limit_page_length=1)[0]
raw = {{"path": book.path, "company": book.company, "tax_id": book.tax_id, "branch": book.branch, "writable": True,
        "period_start": str(book.period_start), "period_end": str(book.period_end), "uid": book.uid}}
seeded = facts.load(key) is None
if seeded:
    mapping = {{"fallback_acc": "51-03-00-00", "vat_input_acc": "11-06-01-00", "ap_acc": "21-01-01-00", "revenue_acc": "41-01-00-00",
               "vat_output_acc": "21-04-01-00", "ar_acc": "11-03-01-00"}}
    facts.save(key, {{"version": 2, "customers": [], "suppliers": [], "products": [{{"code": "EXP-0001", "name": "สินค้าจาก Express",
                     "kind": "stock", "unit": "ชิ้น", "prices": ["50"]}}], "warehouses": [{{"code": "01", "name": "คลัง 1"}}],
                     "settings": {{"mainloc": "01"}}, "stock": [], "departments": [],
                     "facts": {{"accounts": [{{"code": c, "name": c, "type": c[0]}} for c in mapping.values()],
                               "mapping": mapping, "catalog": {{"isacc_candidates": []}}}}}})
frappe.set_user({USER!r})
device = devices.register(device_key="flow-withdraw-{tag}", device_name="flow withdraw")["device"]
books.replace(device, [raw], devices.now())
frappe.db.set_value("Pearnly CC Device", device, "last_seen_at", devices.now() - timedelta(days=1), update_modified=False)
frappe.db.commit()
print(json.dumps({{"key": key, "seeded": seeded, "own": device}}))
""")
    docs = [base._post(lab, manifest, co, tag, n, product, house) for n in range(ROUNDS + 3)]
    return {**made, "company": co, "tag": tag, "docs": docs}


def steps(params, camera_code=None):
    name = params["docs"][0]["doc"]
    read = ("const read=()=>{const d=cur_dialog; const v=n=>d&&d.fields_dict&&d.fields_dict[n]?String(d.get_value(n)||''):'';"
            "return {state:v('state'), reason:v('reason'), primary:(d?.get_primary_btn().text()||'').trim(),"
            " second:d?.get_secondary_btn().is(':visible')?(d.get_secondary_btn().text()||'').trim():''};};"
            "const visible=()=>window.cur_dialog&&cur_dialog.$wrapper.is(':visible');"
            "const until=async(f)=>{for(let k=0;k<80&&!f();k++) await new Promise(r=>setTimeout(r,250)); return !!f();};"
            "const open=async()=>{if(!await action('Express')) return false; const ok=await until(visible); await idle(); return ok;};")
    return [
        {"name": "撤回", "shot": True, "file": "1-withdrawn", "js": IDLE + ACTION + read + "await idle();"
         f"frappe.set_route('pearnly-sales', {name!r}); await idle(); await until(()=>document.querySelector('.page-head .page-title'));"
         "await new Promise(r=>setTimeout(r,1200)); await idle(); if(!await open()) return {opened:false};"
         "const before=read(); cur_dialog.get_secondary_btn().trigger('click'); await until(()=>!visible()); await idle();"
         "await new Promise(r=>setTimeout(r,600)); await open(); const after=read();"
         "return {opened:true, before, after, words:{withdraw:__('Withdraw'), entering:__('Entering'), failed:__('Failed'),"
         " cancelled:__('Cancelled'), retry:__('Retry')}};"},
        {"name": "重试", "js": IDLE + ACTION + read + "if(!visible()) await open(); cur_dialog.get_primary_btn().trigger('click');"
         "await until(()=>!visible()); await idle(); await new Promise(r=>setTimeout(r,600)); await open(); const again=read();"
         "cur_dialog?.hide(); return {again};"},
    ]


def judge(params, results, camera_code=None):
    seen = {r.get("step"): r.get("value") or {} for r in results}
    out, words = seen.get("撤回") or {}, (seen.get("撤回") or {}).get("words") or {}
    before, after, again = out.get("before") or {}, out.get("after") or {}, (seen.get("重试") or {}).get("again") or {}
    return [
        {"case": "等电脑的单，弹窗是录入中、带「撤回」", "seen": before,
         "ok": bool(words) and before.get("state") == words["entering"] and before.get("second") == words["withdraw"]},
        {"case": "撤回后是失败 · 已取消，主按钮是重试、没有撤回", "seen": after,
         "ok": bool(words) and after.get("state") == words["failed"] and after.get("reason") == words["cancelled"]
         and after.get("primary") == words["retry"] and after.get("second") != words["withdraw"]},
        {"case": "点重试后又是录入中、能再撤回", "seen": again,
         "ok": bool(words) and again.get("state") == words["entering"] and again.get("second") == words["withdraw"]},
    ]


def verify(lab, manifest, params, camera_code=None):
    names = [row["doc"] for row in params["docs"]]
    got = lab.python(manifest["site"], f"""
import threading, time, types
from pearnly_core.cc_desktop import devices, jobs
from pearnly_erp_portal.express import api, contracts, push, withdraw
from pearnly_erp_portal.masters import company as companies
site, sites = frappe.local.site, frappe.local.sites_path
names, own, co, user = {names!r}, {params["own"]!r}, {params["company"]!r}, {USER!r}
def job_of(name):
    return [dict(row) for row in frappe.get_all("Pearnly CC Job", filters={{"source_doctype": push.SALES, "source_name": name}},
                                                fields=["name", "status", "reason", "cancel_requested", "lease_device"], order_by="creation asc")]
def doc_of(name):
    return dict(frappe.db.get_value(push.SALES, name, ["ledger_state", "ledger_reason", "ledger_job"], as_dict=True))
def act():
    frappe.set_user(user)
    companies.set_active_company(co)
page = {{"doc": doc_of(names[0]), "jobs": job_of(names[0])}}
act()
first = api.withdraw(push.SALES, names[1])
again = api.withdraw(push.SALES, names[1])
late = push.send(push.SALES, names[1])  # 提交时排的那次后台准备晚到
# 电脑上线：把别的单先放一边，只看撤回了的这张领不领得到
frappe.set_user("Administrator")
push.poll()
frappe.db.set_value("Pearnly CC Device", own, "last_seen_at", devices.now(), update_modified=False)
frappe.db.commit()
withdrawn = {{"first": first["reason"], "again": again["reason"], "late": late, "doc": doc_of(names[1]), "jobs": job_of(names[1])}}
def run(fn, results, label):
    frappe.init(site=site, sites_path=sites)
    frappe.connect()
    try:
        gate.wait()
        results[label] = fn()
        frappe.db.commit()
    except Exception as error:
        frappe.db.rollback()
        results[label] = "error: " + repr(error)[:300]
    finally:
        frappe.destroy()
real_cancel, holding = jobs.request_cancel, threading.Event()
def slow_cancel(*args, **kwargs):
    out = real_cancel(*args, **kwargs)
    holding.set()       # 撤回已锁住写账件、还没提交：电脑这时来领
    time.sleep(1)
    return out
def claim_while_held():
    holding.wait(20)
    return claim()
def claim():
    taken = [row for row in jobs._claim(types.SimpleNamespace(device=own), {{}}, devices.now())]
    return len(taken)
rounds = []
for turn, name in enumerate(names[2:2 + {ROUNDS}]):
    # 这一轮只让这一张在队里：别的单排着的件先挪开，领单只可能领到它
    frappe.db.rollback()
    current = frappe.db.get_value(push.SALES, name, "ledger_job")
    others = frappe.get_all("Pearnly CC Job", filters={{"status": "queued", "actor": user, "name": ["!=", current]}}, pluck="name")
    for other in others:
        frappe.db.set_value("Pearnly CC Job", other, "status", "cancelled", update_modified=False)
    frappe.db.set_value("Pearnly CC Device", own, "last_seen_at", devices.now(), update_modified=False)
    frappe.db.commit()
    gate, results = threading.Barrier(2, timeout=20), {{}}
    def pull(name=name):
        act()
        view = api.withdraw(push.SALES, name)
        return "withdrawing" if view.get("withdrawing") else view["reason"]
    # 单数遍两边同时起跑；双数遍让撤回先锁住写账件、停 1 秒再提交，电脑在这中间来领（两种先后都压到）
    holding.clear()
    jobs.request_cancel = slow_cancel if turn % 2 else real_cancel
    threads = [threading.Thread(target=run, args=(pull, results, "pull")),
               threading.Thread(target=run, args=(claim_while_held if turn % 2 else claim, results, "claim"))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    frappe.db.rollback()
    rounds.append({{"results": results, "doc": doc_of(name), "jobs": job_of(name)}})
    for other in others:
        frappe.db.set_value("Pearnly CC Job", other, "status", "queued", update_modified=False)
    for job in job_of(name):  # 领走的照电脑收尾：这本账套空出来
        if job["status"] == "leased":
            frappe.db.set_value("Pearnly CC Job", job["name"], {{"status": "cancelled", "writing_key": None}}, update_modified=False)
    frappe.db.commit()
act()
last = names[2 + {ROUNDS}]
from pearnly_erp_portal.express import cc_tools
cc_tools._filed = lambda: co
tool = json.loads(withdraw.withdraw_push({{"documents": ["S:" + last]}}))
print(json.dumps({{"page": page, "withdrawn": withdrawn, "rounds": rounds, "tool": tool, "tool_doc": doc_of(last)}}, default=str))
""")
    page, pulled, rounds = got.get("page") or {}, got.get("withdrawn") or {}, got.get("rounds") or []

    def one_side(row):
        done, job = (row.get("results") or {}), (row.get("jobs") or [{}])[-1]
        if done.get("pull") == "express.withdrawn":
            return done.get("claim") == 0 and job.get("status") == "cancelled" and row["doc"]["ledger_state"] == "held"
        return done.get("pull") == "withdrawing" and done.get("claim") == 1 and job.get("status") == "leased" \
            and job.get("cancel_requested") == "express.withdrawn"

    return [
        {"case": "页面重试后只有一件没撤的写账件", "saved": page,
         "ok": page.get("doc", {}).get("ledger_state") == "queued"
         and [j["status"] for j in page.get("jobs") or []].count("queued") == 1},
        {"case": "撤回后再撤、晚到的后台准备、每分钟那一轮都不再排", "saved": pulled,
         "ok": pulled.get("first") == pulled.get("again") == "express.withdrawn" and (pulled.get("late") or {}).get("status") == "held"
         and pulled["doc"] == {"ledger_state": "held", "ledger_reason": "express.withdrawn", "ledger_job": None}
         and {j["status"] for j in pulled.get("jobs") or []} == {"cancelled"}},
        {"case": "撤回与领单同时到只成一边", "saved": rounds, "ok": len(rounds) == ROUNDS and all(one_side(row) for row in rounds)
         and all((row.get("results") or {}).get("pull") == "express.withdrawn" for row in rounds[1::2])},
        {"case": "对话里的撤回工具", "saved": {"tool": got.get("tool"), "doc": got.get("tool_doc")},
         "ok": [r.get("status") for r in (got.get("tool") or {}).get("results") or []] == ["withdrawn"]
         and (got.get("tool_doc") or {}).get("ledger_reason") == "express.withdrawn"},
    ]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
import os
from frappe.utils import now_datetime
from pearnly_core.cc_desktop import books
from pearnly_erp_portal.express import facts
if {bool(params.get('seeded'))!r}:
    path = facts._path({params.get('key', '')!r})
    if os.path.exists(path):
        os.remove(path)
for name in frappe.get_all("Pearnly CC Job", filters={{"source_name": ["in", {[r["doc"] for r in params.get("docs") or []]!r}],
                                                       "status": ["in", ["queued", "leased"]]}}, pluck="name"):
    frappe.db.set_value("Pearnly CC Job", name, {{"status": "cancelled", "writing_key": None, "reason": "flow cleanup"}},
                        update_modified=False)
books.replace({params['own']!r}, [], now_datetime())
frappe.db.set_value("Pearnly CC Device", {params['own']!r}, {{"retired_at": now_datetime(), "token_digest": None}}, update_modified=False)
frappe.db.commit()
print("{{}}")
""")
    void_documents(lab, manifest["site"], [row["doc"] for row in params["docs"]], doctype="ERP Sales Document")
