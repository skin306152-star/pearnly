"""流程用例：电脑写单时以「单位要人选」停下（``UNIT_CHOICE``，用户 12-22），人在待处理里选一次单位再推就写成。

造数据沿用 `cowork_party_queue_lib`（录入人自己一台电脑，心跳、领单、回执都走真实入口）。这份账套的资料里没有单位表（旧版心跳目录
不报）：推送前判不出、不问，照旧交给电脑；电脑回 ``UNIT_CHOICE`` 并带回单位表 → 票进待处理、标「要人选」；取这张票要选的项 → 有单位
题、选项就是那份单位表；存下答案、同一张票再推 → 载荷带选的单位码，电脑写完回执 → 成功。没有页面步骤，用完删掉造的数据与电脑。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cowork_operator_lib import CLEANUP, SELLER_TAX, SUBJECT, TAX  # noqa: E402
from cowork_party_queue_lib import QUEUE, SINGLE, cleanup_code  # noqa: E402

TITLE = "Cowork：电脑以「单位要人选」停下的票进待处理，选一次单位再推就写成（12-22）"
NAME = "Flow new item without unit"


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    return lab.python(manifest["site"], CLEANUP + QUEUE + f"""
from pearnly_cowork.companies import pending
beat(mine["machine"], catalog={{"products": [{{"code": "STK01", "name": "Flow stock item", "kind": "stock"}}], "customers": [],
     "suppliers": {SINGLE!r}, "isacc_candidates": [{{"code": "ST01", "desc": "Stock", "fit": True, "used_by": 1}}]}})
def recognized(number):
    fields = {{"direction": "purchase", "seller_name": "Flow seller", "seller_tax": {SELLER_TAX!r}, "buyer_tax": {TAX!r},
              "buyer_name": "Flow Operator Co", "subtotal": "100", "vat": "7", "total_amount": "107", "date": period + "-01",
              "document_type": "tax_invoice", "invoice_number": number,
              "items": [{{"name": {NAME!r}, "qty": "1", "price": "100", "subtotal": "100", "posting_kind": "stock"}}]}}
    pages = [{{"page_index": 1, "fields": fields}}]
    made = storage.create_recognized(ws, pages, uuid4().hex, source="manual", confidence="high", ai_raw=pages)
    storage.set_push_targets([made["name"]], conn["name"], "FLOWOP", "express")
    from pearnly_core.express_rules.push import choices as rules
    app_service.save_choices(made["name"], conn["name"], "FLOWOP", _json.dumps([
        {{"kind": "payment", "subject": {SUBJECT!r}, "value": "credit", "label": "Flow seller"}},
        {{"kind": "item", "subject": rules.item_subject("purchase", {SELLER_TAX!r}, "Flow seller", {NAME!r}), "value": "__new__"}}]))
    frappe.db.commit()
    return made["name"]
def answer(handle, **body):
    transport.acknowledge(receipt_auth.authenticate(tokens[mine["machine"].credential_id], handle), {{"log_id": handle, **body}})
    frappe.db.commit()
def payload(name):
    items = _json.loads(frappe.db.get_value("Cowork Push Record", name, "payload_json") or "{{}}").get("items") or []
    return [item.get("unit_code") for item in items]
first = pushed("FLOW-US-{tag}")
seen = {{"first": first, "first_units": payload(first["record"])}}
for handle in take(mine["machine"])[1]:
    answer(handle, result="failed", outcome="needs_review", error="[UNIT_CHOICE] the unit of line 1 needs a choice", meta={{"choice": {{
        "code": "UNIT_CHOICE", "line": 1, "name": {NAME!r}, "unit_table": ["ชน", "กล"], "lines": [{{"line": 1, "name": {NAME!r}}}]}}}})
seen["stopped"] = record(first["record"])
row = frappe.get_all("Cowork OCR History", filters={{"name": first["doc"]}}, fields=["*"])[0]
seen["pending"] = [pending.classify(row, "2020-01-01"), pending.choice_kinds(row.last_push_reason)]
asked = [q for q in app_service.choices_view(first["doc"], conn["name"], "FLOWOP")["needed"]]
frappe.db.rollback()
seen["asked"] = [[q["kind"], [o["code"] for o in q.get("options") or []]] for q in asked]
for q in asked:
    if q["kind"] == "unit":
        app_service.save_choices(first["doc"], conn["name"], "FLOWOP", _json.dumps([{{"kind": "unit", "subject": q["subject"], "value": "กล"}}]))
frappe.db.commit()
doc = storage.read(first["doc"])
frappe.set_user(frappe.db.get_value("Cowork Push Record", first["record"], "actor"))
made = app_service.submit(first["doc"], conn["name"], uuid4().hex, doc.record_version, connections.detail(conn["name"])["revision"], "FLOWOP", manual=True)
frappe.db.commit()
if made.get("status") == "prepared":
    from pearnly_cowork.companion import submission
    submission.confirm(made["name"], made["revision"], "confirm:" + uuid4().hex); frappe.db.commit()
seen["again"] = {{"status": made.get("status"), "reason": made.get("reason"), "units": payload(made.get("name"))}}
handles = take(mine["machine"])[1]
for handle in handles:
    answer(handle, result="success")
seen["done"] = record(made.get("name")); seen["taken"] = len(handles)
print(_json.dumps(seen, default=str))
""")


def steps(params, camera_code=None):
    return []


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    return [
        {"case": "没有单位表：推送前不问，照旧排队，载荷不带单位码", "seen": params.get("first"),
         "ok": (params.get("first") or {}).get("status") == "pending" and params.get("first_units") == [None]},
        {"case": "电脑以单位停下：转人工，待处理按「要人选」列、种类是单位", "seen": [params.get("stopped"), params.get("pending")],
         "ok": (params.get("stopped") or {}).get("status") == "manual" and params.get("pending") == ["choice_needed", ["unit"]]},
        {"case": "这张票此刻只要选单位，选项是回执带回的单位表", "seen": params.get("asked"), "ok": params.get("asked") == [["unit", ["ชน", "กล"]]]},
        {"case": "同一张票再推：载荷带选的单位码，电脑写完成功", "seen": [params.get("again"), params.get("done")],
         "ok": (params.get("again") or {}).get("units") == ["กล"] and (params.get("done") or {}).get("status") == "success"},
    ]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], cleanup_code())
