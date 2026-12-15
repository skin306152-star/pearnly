"""流程用例：CC 引导卡 / 待处理 / 对话推送（同一个 `assistant.tools._push_one`）确认失败撤掉的准备，电脑能写后再推一次就推出去（12-15 b）。

以前：`_push_one` 确认失败（没有能写的电脑）时把那条准备撤掉（已撤，不抄到票上）；请求号由票、票版本与票上的上一次推送记录算，
票上已有过推送记录时再推算出同一个号，一直拿回那条「已撤」、CC 回「已撤」，人没有出口。现在：回放出来的是没交出去的已撤准备，
换派生号当场重新准备（`push.native.service.retire_replayed`）。

造数据同 `cowork_office_writer`（录入人 admin 一台电脑，登录人先设成没有这条连接使用权的人 → 没有能写的电脑）：
1. 一张没记过付款 / 科目的票：网页提交 → 停下要人选（转人工、抄到票上：票上有了上一次推送记录）；
2. 选好付款与科目，CC 再推 → 确认失败（没有能写的电脑），准备撤掉；
3. 电脑登录人换回 admin（只改电脑，不升连接版本、票不变：请求号与第 2 步相同），CC 再推 → 排进队列；
4. 同一张再推一次：不多建，回排着的那条。没有页面步骤。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cowork_office_writer import A, SEED  # noqa: E402
from cowork_operator_lib import CLEANUP, LABEL, SELLER_TAX, SUBJECT, TAX  # noqa: E402

TITLE = "CC 推送确认失败撤掉的准备：电脑能写后再推一次就推出去，不一直回「已撤」，也不多建"
MY_LABEL = "Flow cc push after cancelled"
MY_TAX = "0994000777042"


def _mine(snippet: str) -> str:
    return (snippet.replace(LABEL, MY_LABEL).replace("FLOWOP", "FLOWCX").replace("flowop", "flowcx")
            .replace(TAX, MY_TAX))


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    out = lab.python(manifest["site"], _mine(CLEANUP + SEED) + f"""
from pearnly_cowork.assistant import tools as cc_tools
tokens = {{}}
office = computer([{A!r}])
def sign_in(user):
    frappe.db.set_value("Cowork CC Desktop Device", office["device"], {{"signed_in_users": _json.dumps([user]), "signed_in_user": user}},
                        update_modified=False)
    frappe.db.commit()
sign_in("nobody@example.com")
fields = {{"direction": "purchase", "seller_name": "Flow seller", "seller_tax": {SELLER_TAX!r}, "buyer_tax": {MY_TAX!r},
          "buyer_name": "Flow Operator Co", "subtotal": "100", "vat": "7", "total_amount": "107", "date": period + "-01",
          "document_type": "tax_invoice", "invoice_number": "FLOW-CX-{tag}"}}
pages = [{{"page_index": 1, "fields": fields}}]
name = storage.create_recognized(ws, pages, uuid4().hex, source="manual", confidence="high", ai_raw=pages)["name"]
storage.set_push_targets([name], conn["name"], "FLOWCX", "express")
frappe.db.commit()
def push():
    got = cc_tools._push_one(name, conn["name"], "FLOWCX")
    frappe.db.commit()
    sent = got.get("submitted") or got
    ticket = frappe.db.get_value("Cowork OCR History", name, ["last_push_status", "last_push_record", "last_push_reason"], as_dict=True)
    return {{"status": got.get("status"), "record": got.get("record") or "", "ticket": ticket}}
# 第 1 下在网页提交（CC 推之前先看要选的项、不建记录；网页提交会建一条转人工的记录并抄到票上）
_doc = storage.read(name)
_made = application.submit(name, conn["name"], uuid4().hex, _doc.record_version, connections.detail(conn["name"])["revision"],
                           "FLOWCX", manual=True)
frappe.db.commit()
first = {{"status": _made.get("status"), "ticket": frappe.db.get_value("Cowork OCR History", name,
         ["last_push_status", "last_push_record", "last_push_reason"], as_dict=True)}}
application.save_choices(name, conn["name"], "FLOWCX", json.dumps([
    {{"kind": "payment", "subject": {SUBJECT!r}, "value": "credit", "label": "Flow seller"}},
    {{"kind": "account", "subject": {SUBJECT!r}, "value": "5300", "label": "Flow seller"}}]))
frappe.db.commit()
second = push()
sign_in({A!r})
third = push()
fourth = push()
rows = frappe.get_all("Cowork Push Record", filters={{"history": name}}, fields=["name", "status", "reason"], order_by="creation asc")
print(json.dumps({{"first": first, "second": second, "third": third, "fourth": fourth, "rows": rows}}, default=str))
""")
    return {**out, "cases": []}


def steps(params, camera_code=None):
    return []


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    first, second, third, fourth = (params.get(key) or {} for key in ("first", "second", "third", "fourth"))
    rows = params.get("rows") or []
    statuses = [(row["status"], row["reason"]) for row in rows]
    return [
        {"case": "第 1 下（网页提交）：要人选，转人工并抄到票上（票上有了上一次推送记录）", "seen": first,
         "ok": first.get("status") == "manual" and bool((first.get("ticket") or {}).get("last_push_record"))},
        {"case": "第 2 推：没有能写的电脑，失败、准备撤掉", "seen": second, "ok": second.get("status") == "failed"},
        {"case": "第 3 推（电脑能写了，请求号不变）：排进队列，不再回「已撤」", "seen": third,
         "ok": third.get("status") == "sent" and (third.get("ticket") or {}).get("last_push_status") == "pending"},
        {"case": "第 4 推：不多建，仍是排着的那一条", "seen": {"fourth": fourth, "rows": statuses},
         "ok": [status for status, _ in statuses].count("pending") == 1
         and (fourth.get("ticket") or {}).get("last_push_record") == (third.get("ticket") or {}).get("last_push_record")},
        {"case": "记录：转人工 1、已撤 1、排队 1（撤掉的那条不抄到票上）", "seen": statuses,
         "ok": sorted(status for status, _ in statuses) == ["cancelled", "manual", "pending"]},
    ]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], _mine(CLEANUP) + f"""
cleanup()
frappe.db.delete("Cowork CC Desktop Device", {{"label": {MY_LABEL!r}}})
frappe.db.commit()
print(json.dumps({{}}))""")
