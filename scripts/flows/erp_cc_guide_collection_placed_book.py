"""流程用例：ERP CC 引导收款，账套是系统自动摆上的，在账套那一步改选另一本（D-315，01-02 真写）。

场面同 `erp_cc_guide_placed_book`（去年、今年各一本，从没选过；对话停在去年 12 月，系统摆着去年那本）。两本都有同一位客户、各一张发票，单号不同。
收今天的款：账套那一步改选今年那本 → 卡片不失效，接着问客户；发票只列今年那本的；确定后收款单记的就是今年那本，对话记成人选的。
真页面与真写：ledger 01-02 19:03（收款单只进改选的那本）。

在站点里照页面的调法走 ``view_of`` → ``answer`` → ``confirm``，不点页面。没有电脑领取，收款停在排队，用完撤回；客户、发票快照、会话与两本账套都删掉。
"""
from __future__ import annotations

import json

import erp_cc_guide_placed_book as base
from collection_lib import RECEIPT_TYPES

TITLE = "ERP CC 引导收款：系统摆的账套在卡上改选另一本，卡片接着走，发票与收款单都按改选的那本（D-315）"
USER = base.USER


def prepare(lab, manifest):
    params = base.prepare(lab, manifest)
    code = "CF" + params["tag"].upper()
    lab.python(manifest["site"], f"""
from pearnly_erp_portal.collection import snapshot
from pearnly_erp_portal.express import facts
frappe.set_user({USER!r})
co, code, books = {params["company"]!r}, {code!r}, {params["books"]!r}
day = f"{{int(frappe.utils.today()[:4]) - 1}}-12-20"
for which, left in (("NOW", "1000.00"), ("OLD", "700.00")):
    data = dict(facts.load(books[which]) or {{}})
    data.update(receipt_types=json.loads({json.dumps(RECEIPT_TYPES, ensure_ascii=False)!r}), cash_account="1111-00", salesmen=[],
                departments=[{{"code": "HQ", "name": "HQ"}}], receipt_run={{"prefix": "RE", "next": "2400001", "department": "HQ"}},
                customers=[{{"code": code, "name": "flow " + code, "tax_id": "", "branch": "", "address": "", "phone": ""}}])
    facts.save(books[which], data)
    snapshot.replace(co, books[which], [{{"docnum": which + code, "rectyp": "3", "docdat": day, "customer": code, "salesman": "", "department": "",
                                          "net": left, "received": "0.00", "remaining": left}}], frappe.utils.now_datetime().isoformat(), customer=code)
frappe.get_doc({{"doctype": "ERP Customer", "customer_name": "flow " + code, "express_company": co, "express_code": code,
                "is_active": 1}}).insert(ignore_permissions=True)
frappe.db.commit()
print("{{}}")
""")
    return {**params, "code": code}


def steps(params, camera_code=None):
    return []


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from pearnly_core.assistant import sessions
from pearnly_core.assistant.guide import run
frappe.set_user({USER!r})
code, now = {params["code"]!r}, {params["books"]["NOW"]!r}
made = sessions.create(project={params["company"]!r}, period=f"{{int(frappe.utils.today()[:4]) - 1}}-12", mode="chat")
frappe.db.set_value("Pearnly Assistant Session", {{"session_id": made["id"]}}, "title", {params["tag"]!r})
frappe.db.commit()
state = lambda: frappe.db.get_value("Pearnly Assistant Session", {{"session_id": made["id"]}}, ["project_ledger", "project_ledger_by"])
out = {{"before": state(), "asked": [], "invoices": [], "stale": False, "refused": None}}
name = run.start(made["id"], "collection")["run"]
frappe.db.commit()
for _round in range(8):   # 账套、客户、发票、方式，最多各一轮
    seen = run.view_of(name)
    frappe.db.rollback()
    out["stale"] = out["stale"] or bool(seen.get("stale"))
    questions = {{q["key"]: q for q in (seen.get("card") or {{}}).get("questions") or ()}}
    if seen.get("status") != "asking" or not questions:
        break
    out["asked"].append(list(questions))
    first = lambda key: (questions[key].get("options") or run.search(name, key).get("options"))[0]["code"]
    if "book" in questions:
        given = {{"book": now}}
    else:
        given = {{"customer": code}} if "customer" in questions else {{}}
        for key in ("invoices", "methods"):
            if key in questions:
                given[key] = [{{"code": first(key), "amount": "100"}}]
        if "invoices" in questions:
            out["invoices"] = [o["code"] for o in questions["invoices"].get("options") or run.search(name, "invoices").get("options")]
    done = run.answer(name, given, seen["version"], seen.get("ledger"))
    frappe.db.commit()
    if done.get("outcome"):
        out["refused"] = [done["outcome"], done.get("refused")]
        break
out["status"] = seen.get("status")
if seen.get("status") == "reviewing":
    out["confirmed"] = run.confirm(name, seen["version"]).get("status")
    frappe.db.commit()
out["after"] = state()
out["rows"] = frappe.get_all("ERP Collection", filters={{"customer": code}}, fields=["status", "book_key"])
print(json.dumps(out, default=str, ensure_ascii=False))
""")
    books = params["books"]
    return [
        {"case": "新对话摆着去年那本，记着是系统摆的", "seen": got["before"], "ok": list(got["before"]) == [books["OLD"], "system"]},
        {"case": "先只问账套，改选后接着问客户，账套不再问，卡片没失效", "seen": got,
         "ok": got["asked"][:1] == [["book"]] and "customer" in (got["asked"][1:2] or [[]])[0] and not any("book" in keys for keys in got["asked"][1:])
         and not got["stale"] and not got["refused"]},
        {"case": "发票只列改选的那本的", "seen": got["invoices"], "ok": got["invoices"] == ["NOW" + params["code"]]},
        {"case": "对话的账套是改选的那本，记着是人选的", "seen": got["after"], "ok": list(got["after"]) == [books["NOW"], "person"]},
        {"case": "确定后只有一笔收款，记的是改选的那本", "seen": got["rows"],
         "ok": got.get("confirmed") == "done" and [(row["status"], row["book_key"]) for row in got["rows"]] == [("queued", books["NOW"])]},
    ]


def cleanup(lab, manifest, params):
    """成功、失败、超时都跑：撤回收款，删这次的会话、客户与发票快照，再删账套与收单记录（`erp_cc_guide_placed_book.cleanup`）。"""
    try:
        lab.python(manifest["site"], f"""
from pearnly_core.assistant import sessions
from pearnly_erp_portal.collection import service
frappe.set_user({USER!r})
code = {params.get("code") or ""!r}
for row in frappe.get_all("ERP Collection", filters={{"customer": code or "none", "status": ["in", ["draft", "queued", "failed"]]}}, pluck="name"):
    service.withdraw(row)
for sid in frappe.get_all("Pearnly Assistant Session", filters={{"title": {params.get("tag") or "none"!r}, "user": frappe.session.user}}, pluck="session_id"):
    if sid != {params.get("session") or ""!r}:
        sessions.delete(sid)
frappe.db.delete("ERP Receivable Snapshot", {{"customer": code or "none"}})
for customer in frappe.get_all("ERP Customer", filters={{"express_code": code or "none"}}, pluck="name"):
    frappe.delete_doc("ERP Customer", customer, ignore_permissions=True, force=True)
frappe.db.commit()
print("{{}}")
""")
    finally:
        base.cleanup(lab, manifest, params)
