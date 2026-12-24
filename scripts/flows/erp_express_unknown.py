"""流程用例：ERP 直写结果不明（电脑领走后没了回执）——先让原来那台电脑自己去核，核不了才问人「没有入账 / 已入账」（用户 12-24）。

造数与清理借 ``erp_express_withdraw``（销售员自己的一台电脑、几张排着的销售单）。

页面（销售员，单据的 Express 弹窗）：

- 第一张：那台在线、人点过停止 → 「结果不明」+「重试」，不叫人先去 Express 看；点了变「录入中」，还是原来那一件。
- 第二张：那台已移除 → 问结果，选「没有入账」→「失败」、能从头重试；点了另排一件。
- 第三张：同样问，选「已入账」填单号 → 「成功」带单号。

站点级：只有一台电脑、领走后关机 → 每分钟那一轮收回、改成问人；它回来自己领走去核，回原单号，前后只有一件。人答「没有入账」后它才
报写成了：单号照实记下；人已经又推了一次的，新的那件不再派，单据停在「已写进、需人工处理」。
"""
from __future__ import annotations

import erp_express_withdraw as base
from desk_list import ACTION, IDLE

TITLE = "ERP 直写结果不明：原来那台电脑能核的给重试，核不了的问没有入账 / 已入账；只有一台且关机也收得回；迟到的回执不丢（12-24）"
USER = base.USER
NUMBER = "IV-TYPED-1"


def prepare(lab, manifest):
    params = base.prepare(lab, manifest)
    names = [row["doc"] for row in params["docs"]]
    lab.python(manifest["site"], f"""
from pearnly_core.cc_desktop import devices, documents, jobs
import time
frappe.set_user({USER!r})
for _ in range(120):  # 提交后在后台排写账件：都排上了再动
    frappe.db.rollback()
    if all(frappe.db.get_value("ERP Sales Document", name, "ledger_job") for name in {names!r}):
        break
    time.sleep(1)
else:
    raise RuntimeError("not queued: " + json.dumps([frappe.db.get_value("ERP Sales Document", name, ["ledger_state", "ledger_reason", "ledger_job", "ledger_needed"]) for name in {names!r}], default=str))
gone = devices.register(device_key="flow-unknown-gone-" + frappe.generate_hash(length=32), device_name="flow gone")["device"]
frappe.db.set_value(documents.DEVICE, gone, {{"retired_at": frappe.utils.now_datetime(), "token_digest": None}}, update_modified=False)
frappe.db.set_value(documents.DEVICE, {params["own"]!r}, {{"last_seen_at": devices.now(), "max_payload_version": 99}}, update_modified=False)
for name, device, stopped in zip({names[:3]!r}, ({params["own"]!r}, gone, gone), ("[OPERATOR_STOPPED]", "", "")):
    job = frappe.db.get_value("ERP Sales Document", name, "ledger_job")
    frappe.db.set_value(jobs.JOB, job, {{"status": "manual", "reason": jobs.LOST, "attempt": 3, "fence": 3, "route_device": device, "last_device": device,
                                         "cancel_requested": stopped}}, update_modified=False)
    jobs.products.job_changed(jobs.find_by_name(job))
frappe.db.commit()
print("{{}}")
""")
    return params


def cleanup(lab, manifest, params):
    base.cleanup(lab, manifest, params)


READ = ("const visible=()=>window.cur_dialog&&cur_dialog.$wrapper.is(':visible');"
        "const until=async(f)=>{for(let k=0;k<80&&!f();k++) await new Promise(r=>setTimeout(r,250)); return !!f();};"
        "const field=n=>{const f=cur_dialog?.fields_dict?.[n]; return f&&f.$wrapper.is(':visible')?f:null;};"
        "const read=()=>({state:String(field('state')?.get_value()||''), reason:String(field('reason')?.get_value()||''), docnum:String(field('docnum')?.get_value()||''),"
        " primary:(cur_dialog?.get_primary_btn().text()||'').trim(), asks:field('outcome')?[].concat(field('outcome').df.options).map(o=>String(o?.label??o).trim()).filter(Boolean):[]});"
        "const open=async()=>{if(visible()){cur_dialog.hide(); await until(()=>!visible());} if(!await action('Express')) return false; const ok=await until(visible); await idle(); return ok;};"
        "const go=async(name)=>{frappe.set_route('pearnly-sales', name); await idle(); await until(()=>document.querySelector('.page-head .page-title'));"
        " await new Promise(r=>setTimeout(r,1500)); await idle(); return open();};"
        "const press=async()=>{cur_dialog.get_primary_btn().trigger('click'); await until(()=>!visible()); await idle(); await new Promise(r=>setTimeout(r,800)); await open(); return read();};"
        "const words={unknown:__('Result unknown'), retry:__('Retry'), entering:__('Entering'), failed:__('Failed'), done:__('Succeeded'), check:__('express.unknown.check'),"
        " yes:__('mrerp.unknown.entered'), no:__('mrerp.unknown.not_entered'), first:__('express.reason.resultUnknown'), checked:__('mrerp.reason.checkedNotEntered')};")


def steps(params, camera_code=None):
    one, two, three = (row["doc"] for row in params["docs"][:3])
    head = IDLE + ACTION + READ + "await idle();"
    return [
        {"name": "能核", "shot": True, "file": "1-retry", "js": head + f"if(!await go({one!r})) return {{opened:false}}; return {{before:read(), words}};"},
        {"name": "重试", "js": head + "return {after: await press()};"},
        {"name": "核不了", "shot": True, "file": "2-ask", "js": head + f"if(!await go({two!r})) return {{opened:false}}; return {{before:read()}};"},
        {"name": "没有入账", "shot": True, "file": "3-not-entered", "js": head + "await cur_dialog.set_value('outcome','not_entered'); const after=await press(); return {after};"},
        {"name": "从头重试", "js": head + "return {after: await press()};"},
        {"name": "已入账", "shot": True, "file": "4-entered", "js": head + f"if(!await go({three!r})) return {{opened:false}}; await cur_dialog.set_value('outcome','entered'); await idle();"
         f"await cur_dialog.set_value('check_docnum',{NUMBER!r}); const after=await press(); cur_dialog?.hide(); return {{after}};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    words = (by.get("能核") or {}).get("words") or {}
    can, again, cannot, no, anew, yes = ((by.get(step) or {}).get(key) or {} for step, key in (
        ("能核", "before"), ("重试", "after"), ("核不了", "before"), ("没有入账", "after"), ("从头重试", "after"), ("已入账", "after")))
    return [
        {"case": "原来那台能核：结果不明 + 重试，不叫人先去 Express 看、不问", "seen": can,
         "ok": bool(words) and (can.get("state"), can.get("primary"), can.get("reason"), can.get("asks")) == (words["unknown"], words["retry"], "", [])},
        {"case": "点重试后是录入中", "seen": again, "ok": bool(words) and again.get("state") == words["entering"]},
        {"case": "核不了：问结果，两个选项，说先去 Express 核对，没有重试", "seen": cannot,
         "ok": bool(words) and cannot.get("state") == words["unknown"] and cannot.get("primary") == words["check"] and cannot.get("reason") == words["first"]
         and cannot.get("asks") == [words["yes"], words["no"]]},
        {"case": "答没有入账：停下、写已核对，能重试", "seen": no,
         "ok": bool(words) and (no.get("state"), no.get("reason"), no.get("primary")) == (words["failed"], words["checked"], words["retry"])},
        {"case": "再点重试：从头再写，录入中", "seen": anew, "ok": bool(words) and anew.get("state") == words["entering"]},
        {"case": "答已入账：成功、带填的单号", "seen": yes, "ok": bool(words) and (yes.get("state"), yes.get("docnum")) == (words["done"], NUMBER)},
    ]


def verify(lab, manifest, params, camera_code=None):
    names = [row["doc"] for row in params["docs"]]
    got = lab.python(manifest["site"], f"""
from datetime import timedelta
from pearnly_core.cc_desktop import books, devices, documents, jobs
from pearnly_erp_portal.express import api, push
import sys; sys.path.insert(0, "/workspace/scripts/regression")
import cowork_receipt
names, own, user = {names!r}, {params["own"]!r}, {USER!r}
frappe.set_user("Administrator")
def job_of(name):
    return [[row.status, row.reason or "", row.docnum or ""] for row in frappe.get_all("Pearnly CC Job", filters={{"source_name": name}},
                                                                                     fields=["status", "reason", "docnum"], order_by="creation asc")]
def doc_of(name):
    return list(frappe.db.get_value(push.SALES, name, ["ledger_state", "ledger_reason", "ledger_docnum"]))
def seen(minutes):
    frappe.db.set_value(documents.DEVICE, own, "last_seen_at", devices.now() - timedelta(minutes=minutes), update_modified=False)
    frappe.db.commit()
page = {{key: [doc_of(name), job_of(name)] for key, name in zip(("retry", "no", "yes"), names)}}
# 下面一张一张来：别的都先挪开，这台只会领到它
for row in frappe.get_all("Pearnly CC Job", filters={{"status": ["in", ["queued", "leased"]], "actor": user}}, fields=["name", "source_name"]):
    if row.source_name not in names[3:6]:
        frappe.db.set_value("Pearnly CC Job", row.name, {{"status": "cancelled", "writing_key": None}}, update_modified=False)
hold = {{name: frappe.db.get_value(push.SALES, name, "ledger_job") for name in names[3:6]}}
for job in hold.values():
    frappe.db.set_value("Pearnly CC Job", job, "status", "parked", update_modified=False)
frappe.db.commit()
machine = devices.Context(frappe.local.site, own, user)
def lease():
    out = [job["log_id"] for job in jobs.lease(machine, {{"max": 1, "agent_id": "c", "index_pending": []}})["jobs"]]
    frappe.db.commit()
    return out
def ack(job, docnum):
    out = jobs.acknowledge(machine, cowork_receipt.body(job, docnum))
    frappe.db.commit()
    return out["status"]
def lose(name):
    # 真领走，过了租约，电脑关机：没有别的电脑来领单，靠每分钟那一轮收回
    seen(0)
    frappe.db.set_value("Pearnly CC Job", hold[name], "status", "queued", update_modified=False)
    frappe.db.commit()
    taken = lease() == [hold[name]]
    frappe.db.set_value("Pearnly CC Job", hold[name], "lease_expires_at", devices.now() - timedelta(minutes=5), update_modified=False)
    seen(60)
    push.poll()
    frappe.db.commit()
    return taken
out = {{"page": page}}
a, b, c = names[3:6]
out["one computer"] = {{"taken": lose(a), "asks": doc_of(a), "view": {{k: api.document_express(push.SALES, a)[k] for k in ("can_check", "can_retry")}}}}
seen(0)
out["one computer"].update(back=lease() == [hold[a]], ack=ack(hold[a], "IV-A"), doc=doc_of(a), jobs=job_of(a))
taken = lose(b)
answered = api.resolve_unknown(push.SALES, b, "0")
seen(0)
out["late"] = {{"taken": taken, "said": answered["reason"], "lease": lease(), "ack": ack(hold[b], "IV-B"), "doc": doc_of(b), "jobs": job_of(b)}}
taken = lose(c)
api.resolve_unknown(push.SALES, c, "0")
api.retry(push.SALES, c)
push.send(push.SALES, c)
frappe.db.commit()
again = doc_of(c)
out["late after another push"] = {{"taken": taken, "again": again, "ack": ack(hold[c], "IV-C"), "doc": doc_of(c)}}
seen(0)
out["late after another push"].update(lease=lease(), jobs=job_of(c))
# 结果不明时单据作废了：那台在线也不再核它，弹窗里仍能记下核对结果
d = names[1]
hold[d] = frappe.db.get_value(push.SALES, d, "ledger_job")
frappe.db.set_value("Pearnly CC Job", hold[d], {{"status": "parked", "cancel_requested": ""}}, update_modified=False)
taken = lose(d)
frappe.db.set_value(push.SALES, d, "status", "void", update_modified=False)
push.void(push.SALES, d)
frappe.db.commit()
seen(0)
view = api.document_express(push.SALES, d)
out["voided"] = {{"taken": taken, "doc": doc_of(d), "view": {{k: view[k] for k in ("can_check", "can_retry")}}, "lease": lease()}}
said = api.resolve_unknown(push.SALES, d, "0")
out["voided"].update(said=[said.get("state"), said.get("reason"), said.get("can_check")], jobs=job_of(d)[-1:])
out["notes"] = frappe.get_all("Comment", filters={{"reference_doctype": push.SALES, "reference_name": names[1], "comment_type": "Info"}}, pluck="content")
print(json.dumps(out, default=str))
""")
    page, one, late, twice = got["page"], got["one computer"], got["late"], got["late after another push"]
    lost, no = "cc_desktop.result_unknown", "express.confirmed_not_entered"
    return [
        {"case": "重试还是原来那一件，等原来那台核", "saved": page["retry"], "ok": page["retry"][1] == [["queued", lost, ""]]},
        {"case": "没有入账：原来那件了结，从头重试另排一件；记了谁答的", "saved": [page["no"], got["notes"]],
         "ok": page["no"][1] == [["cancelled", no, ""], ["queued", "", ""]] and any("not entered" in note for note in got["notes"])},
        {"case": "已入账：记成功带单号，没有多一件", "saved": page["yes"], "ok": page["yes"] == [["written", "", NUMBER], [["success", "", NUMBER]]]},
        {"case": "只有一台电脑、领走后关机：收回、改成问人；它回来自己去核，回单号，前后只有一件", "saved": one,
         "ok": one["taken"] and one["asks"][:2] == ["held", lost] and one["view"] == {"can_check": True, "can_retry": False} and one["back"]
         and one["ack"] == "success" and one["doc"] == ["written", "", "IV-A"] and one["jobs"] == [["success", "", "IV-A"]]},
        {"case": "答了没有入账不再派给它；它后来报写成了，单号照实记下", "saved": late,
         "ok": late["taken"] and late["said"] == no and late["lease"] == [] and late["doc"] == ["written", "", "IV-B"] and late["jobs"] == [["success", "", "IV-B"]]},
        {"case": "结果不明时单据作废：那台在线也不再派，仍能记下核对结果", "saved": got["voided"],
         "ok": got["voided"]["taken"] and got["voided"]["view"] == {"can_check": True, "can_retry": False} and got["voided"]["lease"] == []
         and not got["voided"]["said"][2] and got["voided"]["jobs"] == [["cancelled", no, ""]]},
        {"case": "人已经又推了一次：单据停在已写进、需人工处理，新的那件不再派", "saved": twice,
         "ok": twice["taken"] and twice["again"][0] == "queued" and twice["doc"][0] == "held" and twice["doc"][1].endswith("moved_during_write")
         and twice["doc"][2] == "IV-C" and twice["lease"] == [] and [row[0] for row in twice["jobs"]] == ["success", "cancelled"]},
    ]
