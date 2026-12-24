"""流程用例：Cowork 推送结果不明——先让原来那台电脑自己去核，核不了才问人（用户 12-24，与 ERP 一个做法）。

造数借 ``cowork_office_writer``（按 CC 桌面版的样子登记电脑、报账套，走正式领单与回执入口）。同一份账套同时只写一件，所以一张一张来。

页面（录入复核页）：原来那台在线、人点过撤回 → 黄条只写「结果不明」+「重试」；点了以后没有「已在 ERP 核对」。那台关机后刷新 → 说先去核对、
给「已在 ERP 核对」。站点级：只有一台电脑、领走后关机 → 定时巡检收回；它回来重发给它、回原单号；答「没有入账」后它才报写成了 → 照实记成功，
人又推的那次撤掉。
"""
from __future__ import annotations

import json
import uuid

from cowork_office_writer import A, SEED
from cowork_operator_lib import CLEANUP

TITLE = "Cowork 推送结果不明：原来那台电脑能核的给重试，核不了的问人；只有一台且关机也收得回；迟到的回执不丢（12-24）"
IDLE = "const idle=async()=>{let q=0;for(let k=0;k<80&&q<2;k++){await new Promise(r=>setTimeout(r,250));q=($.active===0)?q+1:0;}};"

TOOLS = f'''
from datetime import timedelta
from pearnly_cowork.companion import receipt_auth, transport
from pearnly_cowork.push import recheck
from pearnly_cowork.push.application import service as pushes
from pearnly_cowork.push.mrerp import runner
handles = {{}}
def seen(hours):
    frappe.db.set_value(credentials.DOCTYPE, machine.credential_id, "last_seen_at", (datetime.now(timezone.utc) - timedelta(hours=hours)).replace(tzinfo=None),
                        update_modified=False)
    frappe.db.commit()
def lease():
    got = transport.lease(machine, {{}})
    frappe.db.commit()
    for job in got.get("jobs") or []:
        handles[job["history_id"]] = job["log_id"]
    return [job["history_id"] for job in got.get("jobs") or []]
def ack(name, docnum):
    context = receipt_auth.authenticate(tokens[machine.credential_id], handles[name])
    out = transport.acknowledge(context, {{"log_id": handles[name], "result": "success", "express_docnum": docnum}})
    frappe.db.commit()
    return out.get("status")
def lose(name):
    seen(0)
    taken = lease() == [name]
    record = frappe.db.get_value("Cowork OCR History", name, "last_push_record")
    frappe.db.set_value("Cowork Push Record", record, "lease_expires_at", (datetime.now(timezone.utc) - timedelta(hours=1)).replace(tzinfo=None), update_modified=False)
    seen(2)
    runner.sweep()
    frappe.db.commit()
    return taken
def ticket(name):
    return list(frappe.db.get_value("Cowork OCR History", name, ["last_push_status", "last_push_reason"]))
def records(name):
    return [[r.status, r.external_docnum or ""] for r in frappe.get_all("Cowork Push Record", filters={{"history": name}}, fields=["status", "external_docnum"],
                                                                      order_by="created_at asc")]
'''


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    out = lab.python(manifest["site"], CLEANUP + "cleanup()\ntokens = {}\n" + SEED + f"""
office = computer([{A!r}])
machine = office["machine"]
frappe.db.set_value("Cowork CC Desktop Device", office["device"], "companion_version", "1.12.49", update_modified=False)
""" + TOOLS + f"""
def push_one(number):
    frappe.set_user({A!r})
    return pushed(number)["doc"]
a, b, c = (push_one("FLOW-UN-{tag}-" + str(n)) for n in (1, 2, 3))
frappe.set_user({A!r})
out = {{}}
out["one"] = {{"taken": lose(a), "asks": ticket(a), "outlet": recheck.of_document(a)}}
seen(0)
out["one"].update(online=recheck.of_document(a), back=lease() == [a], ack=ack(a, "IV-A"), ticket=ticket(a), records=records(a))
out["late"] = {{"taken": lose(b)}}
pushes.resolve_unknown(frappe.db.get_value("Cowork OCR History", b, "last_push_record"), False)
frappe.db.commit()
said = ticket(b)
doc = storage.read(b)
again = app_service.submit(b, conn["name"], uuid4().hex, doc.record_version, connections.detail(conn["name"])["revision"], "FLOWOP", manual=True)
frappe.db.commit()
out["late"].update(said=said, again=again.get("status"), before=len(records(b)), ack=ack(b, "IV-B"), ticket=ticket(b), records=records(b))
# 又推的那次已经写成了：撤不了，票上照后一次，前一条记下单号，不报错
d = push_one("FLOW-UN-{tag}-4")
frappe.set_user({A!r})
hold = frappe.db.get_value("Cowork OCR History", c, "last_push_record")
frappe.db.set_value("Cowork Push Record", hold, "status", "manual", update_modified=False)  # 先挪开，这台只会领到 d
out["twice"] = {{"taken": lose(d)}}
pushes.resolve_unknown(frappe.db.get_value("Cowork OCR History", d, "last_push_record"), False)
frappe.db.commit()
first_handle = handles[d]
doc = storage.read(d)
made = app_service.submit(d, conn["name"], uuid4().hex, doc.record_version, connections.detail(conn["name"])["revision"], "FLOWOP", manual=True)
frappe.db.commit()
from pearnly_cowork.companion import submission
submission.confirm(made["name"], made["revision"], "confirm:" + uuid4().hex)
frappe.db.commit()
seen(0)
second = lease() == [d]
ack(d, "IV-D2")
handles[d] = first_handle
out["twice"].update(second=second, ack=ack(d, "IV-D1"), ticket=ticket(d), records=records(d))
frappe.db.set_value("Cowork Push Record", hold, "status", "pending", update_modified=False)
frappe.db.commit()
taken = lose(c)
record = frappe.db.get_value("Cowork OCR History", c, "last_push_record")
frappe.db.set_value("Cowork Push Record", record, "withdraw_requested", 1, update_modified=False)
seen(0)
out["page"] = {{"taken": taken, "outlet": recheck.of_document(c)}}
print(json.dumps({{**out, "record": c, "push": record, "credential": machine.credential_id, "table": credentials.DOCTYPE}}, default=str))
""")
    return out


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], CLEANUP + "\ncleanup()\nprint('{}')\n")


def steps(params, camera_code=None):
    read = (IDLE + "const bar=()=>[...document.querySelectorAll('.form-message.yellow')].find(e=>e.getClientRects().length);"
            "const until=async(f)=>{for(let k=0;k<100&&!f();k++) await new Promise(r=>setTimeout(r,250)); return !!f();};"
            "const read=()=>({text:(bar()?.querySelector('span')?.innerText||'').trim(), buttons:[...(bar()?.querySelectorAll('button')||[])].map(b=>b.innerText.trim())});"
            "const words={unknown:__('Result unknown'), retry:__('Retry'), check:__('cowork.unknown.check')};")
    return [
        {"name": "能核", "shot": True, "file": "1-retry", "js": read + "await idle(); await until(bar); await new Promise(r=>setTimeout(r,800)); return {...read(), words};"},
        {"name": "重试", "shot": True, "file": "2-checking", "js": read + "const b=[...bar().querySelectorAll('button')].find(e=>e.innerText.trim()===words.retry); if(!b) return {error:'no retry'};"
         "b.click(); await until(()=>bar()&&!read().buttons.includes(words.retry)); await idle(); return read();"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    can, after = by.get("能核") or {}, by.get("重试") or {}
    words = can.get("words") or {}
    return [
        {"case": "原来那台能核：只写结果不明，给重试，不叫人先去 Express 看、不问人", "seen": can,
         "ok": bool(words) and can.get("text") == words["unknown"] and can.get("buttons") == [words["retry"]]},
        {"case": "点了重试：等那台自己核，不再给按钮、不问人", "seen": after, "ok": bool(words) and after.get("buttons") == [] and after.get("text") == words["unknown"]},
    ]


def verify(lab, manifest, params, camera_code=None):
    one, late = params["one"], params["late"]
    seen = lab.python(manifest["site"], f"""
from datetime import datetime, timedelta, timezone
from pearnly_cowork.push import recheck
frappe.set_user({A!r})
row = frappe.db.get_value("Cowork Push Record", {params["push"]!r}, ["status", "result_unknown", "withdraw_requested"], as_dict=True)
now = recheck.of_document({params["record"]!r})
frappe.db.set_value({params["table"]!r}, {params["credential"]!r}, "last_seen_at", (datetime.now(timezone.utc) - timedelta(hours=2)).replace(tzinfo=None), update_modified=False)
print(json.dumps({{"row": dict(row), "now": now, "off": recheck.of_document({params["record"]!r})}}))
""")
    unknown = "ERP_CONFIRMED_PUSH_RESULT_UNKNOWN"
    return [
        {"case": "只有一台电脑、领走后关机：巡检收回、问人；它回来重发给它，回单号，前后一条记录", "saved": one,
         "ok": one["taken"] and one["asks"] == ["manual", unknown] and one["outlet"] == "ask" and one["online"] == "checking" and one["back"]
         and one["ticket"][0] == "success" and one["records"] == [["success", "IV-A"]]},
        {"case": "答了没有入账、又推了一次，那台才报写成了：照实记成功，又推的那次撤掉", "saved": late,
         "ok": late["taken"] and late["said"] == ["manual", "confirmed_not_entered"] and late["again"] == "prepared" and late["before"] == 2
         and late["ticket"][0] == "success" and late["records"] == [["success", "IV-B"], ["cancelled", ""]]},
        {"case": "又推的那次已经写成：票上照后一次，前一条记下单号，电脑的回执收得下", "saved": params["twice"],
         "ok": params["twice"]["taken"] and params["twice"]["second"] and params["twice"]["ack"] == "success" and params["twice"]["ticket"][0] == "success"
         and params["twice"]["records"] == [["manual", "IV-D1"], ["success", "IV-D2"]]},
        {"case": "点重试只是放开原来那一条；那台关了机就改成问人", "saved": seen,
         "ok": seen["row"] == {"status": "manual", "result_unknown": 1, "withdraw_requested": 0} and seen["now"] == "checking" and seen["off"] == "ask"},
    ]
