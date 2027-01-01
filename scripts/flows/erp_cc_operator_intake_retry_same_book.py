"""流程用例：对话里建的单，之后不在对话里准备（每分钟重试、网页「再写一次」、代录中途出错留下的排队单）仍写进对话那本账套，
不按单据日期另挑（12-02 单上记账套兜底，管钱底线「只写对话选中的账套」，用户 11-10）。

造数据（同 `erp_cc_operator_intake_other_book`，产品自己的函数）：一家接 Express 的公司，一台合成电脑报两本不同年度的可写账套
T.7（2024，次年段到 2025-12-31）与 T.8（2025）；票据日期 2025-06-15 按日期选的是 T.8（本年期间优先），代录对话选 T.7（期间覆盖这一天，
Express 收得下）。两本主档都放同一件已认领进 ERP 的存货，收单记录的行已定。

1. 开始前卡片、作答、建写入计划、开始（同采购代录那几步）：写入计划目标是 T.7，开始交单不停在「选账套」。
verify（服务端，产品自己的函数）：
- 提交出的采购单记着对话那本（``ledger_book`` = T.7、``ledger_book_from`` = conversation）与任务号（``ledger_task``），代录写账件写 T.7；
  按日期会选 T.8。
- 代录中途出错留下的排队单：同一任务再提交一张收单记录（同 `operator._submit_intake` 的提交范围），请求在交代录前断掉 → 单据排队、
  无件、记着 T.7 与任务；任务没结束时巡检不接（按归属判，不按时间，`push.task_open`），第一张停在「没有电脑能写」也不接。
- 人停掉任务后，每分钟重试（`push.poll`）接走两张，新的写账件都写 T.7。
- 网页「再写一次」：那件转人工 → 本人调 `express.api.retry` → 新的写账件写 T.7。
cleanup 作废两张单、撤件，删会话、收单记录与合成电脑的账套、主档。
"""
from __future__ import annotations

import uuid

import erp_cc_operator_intake as purchase
from erp_lib import void_documents
from lab_year import YEAR_END

TITLE = "ERP CC 代录：对话建的单对话外再准备（每分钟重试、再写一次、中途出错的排队单）仍写对话那本，不按日期另挑（12-02）"
USER = purchase.USER
MY_NAME = "Flow Retry Same Book Co"
MY_TAX = "0994000777060"
BRANCH = "00003"
DEVICE = "flow-erp-retry-same-book"
T7_PATH, T8_PATH = "D:\\FLOWRS\\2567\\T7BOOK", "D:\\FLOWRS\\2568\\T8BOOK"
DAY = "2025-06-15"


def prepare(lab, manifest):
    tag = "rsb" + uuid.uuid4().hex[:6]
    out = lab.python(manifest["site"], f"""
import base64, hashlib
from frappe.utils import now_datetime
from pearnly_core.assistant import ledger, sessions
from pearnly_core.cc_desktop import books
from pearnly_erp_portal.express import facts, masters, target
from pearnly_erp_portal.integrations import intake
from pearnly_erp_portal.masters import cc_service, company as companies
frappe.db.set_value("User", {USER!r}, "language", "zh")
frappe.set_user({USER!r})
co = frappe.db.get_value("ERP Company", {{"tax_id": {MY_TAX!r}, "branch": {BRANCH!r}}})
if not co:
    co = companies.create_company(company_name={MY_NAME!r}, tax_id={MY_TAX!r}, branch={BRANCH!r}, payment_methods=["cash"])["name"]
if not frappe.db.get_value("ERP Company", co, "express_enabled"):
    cc_service.link_express(co)
frappe.db.commit()
mapping = {{"fallback_acc": "51-03-00-00", "vat_input_acc": "11-06-01-00", "ap_acc": "21-01-01-00", "revenue_acc": "41-01-00-00",
           "vat_output_acc": "21-04-01-00", "ar_acc": "11-03-01-00"}}
def year(code, label, path, start, end, next_end):
    return {{"code": code, "name": label, "company": {MY_NAME!r}, "tax_id": {MY_TAX!r}, "branch": {BRANCH!r}, "path": path,
            "root": "D:\\\\FLOWRS", "row": 1, "writable": True, "uid": "flowrs:" + code, "period_start": start,
            "period_end": end, "next_end": next_end, "mapping": mapping}}
books.replace({DEVICE!r}, [year("T7", "T.7", {T7_PATH!r}, "2024-01-01", "2024-12-31", "2025-12-31"),
                           year("T8", "T.8", {T8_PATH!r}, "2025-01-01", "2025-12-31", {YEAR_END!r})], now_datetime())
frappe.db.commit()
keys = {{row.path: row.book_key for row in frappe.get_all("Pearnly CC Book", filters={{"device": {DEVICE!r}}},
                                                          fields=["path", "book_key"], limit_page_length=10)}}
t7, t8 = keys[{T7_PATH!r}], keys[{T8_PATH!r}]
item = {{"code": "RSB-{tag}", "name": "ของเดิม {tag}", "kind": "stock", "unit": "ชิ้น", "prices": []}}
data = {{"version": 2, "customers": [], "suppliers": [], "products": [item],
        "warehouses": [{{"code": "01", "name": "คลัง Flow"}}], "settings": {{"mainloc": "01"}}, "stock": [], "departments": [],
        "facts": {{"accounts": [{{"code": code, "name": code, "type": code[0]}} for code in (*mapping.values(), "11-01-01-00")],
                  "mapping": mapping, "catalog": {{"isacc_candidates": []}}}}}}
facts.save(t7, data)
facts.save(t8, data)
masters.apply(co, "T.8", data)  # 仓与那件存货落进 ERP（两本同一件）
frappe.db.commit()
row = frappe.db.get_value("ERP Company", co, ["name", "tax_id", "branch"], as_dict=True)
made = sessions.create(project=co, period={DAY[:7]!r}, mode="operator")
frappe.db.set_value("Pearnly Assistant Session", {{"session_id": made["id"]}}, "title", {tag!r})
chosen = ledger.choose(made["id"], t7)
product = frappe.db.get_value("ERP Product", {{"express_company": co, "express_code": "RSB-{tag}"}}, "name")
warehouse = frappe.get_all("ERP Warehouse", filters={{"company": co, "is_active": 1}}, pluck="name", order_by="express_code asc",
                           limit_page_length=1)[0]
pixel = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
def record(n):
    file = frappe.get_doc({{"doctype": "File", "file_name": "{tag}-%d.png" % n, "is_private": 1, "content": pixel}}).insert()
    lines = [{{"item_type": "goods", "description": "ของเดิม {tag}", "qty": 2, "unit_price": 100, "vat_rate": 7}}]
    result = {{"doc_no": "{tag.upper()}-%d" % n, "doc_date": {DAY!r}, "doc_kind": "purchase_invoice", "has_vat": 1,
              "supplier_name": "flow same book supplier {tag}", "lines": lines, "printed": {{"total": "214.00"}}}}
    doc = frappe.get_doc({{"doctype": intake.DOCTYPE, "status": intake.READY, "direction": "purchase", "owner": frappe.session.user,
                           "sent_by": frappe.session.user, "source": intake.SOURCE_CC, "session_id": made["id"],
                           "request_key": "flow-{tag}-%d" % n, "language": "zh", "media_type": "image", "company": co,
                           "party": "@doc", "is_paid": 1, "payment_method": "cash", "source_file": file.file_url,
                           "source_file_name": file.name, "file_hash": hashlib.sha256(pixel + bytes([n])).hexdigest(),
                           "received_at": frappe.utils.now(), "result": json.dumps(result, ensure_ascii=False)}}).insert(ignore_permissions=True)
    value = {{"lines": [{{"item_type": "goods", "product": product, "new": False, "decided": True}}], "warehouse": warehouse}}
    frappe.db.set_value(intake.DOCTYPE, doc.name, "line_choices", json.dumps(value))
    return doc.name
first = record(1)
frappe.db.commit()
print(json.dumps({{"session": made["id"], "task": made.get("task") or "", "intake": first, "company": co,
                  "product": product, "warehouse": warehouse,
                  "t7": t7, "t8": t8, "chosen": chosen.get("status"), "by_date": (target.pick(row, {DAY!r}).get("book") or {{}}).get("key")}}))
""")
    return {**out, "tag": tag, "direction": "purchase", "doc_id": "I:" + out["intake"], "no_computer": False, "new_item": False,
            "book_item": False, "seeded": False, "book": "", "facts_before": None, "cases": []}


def cleanup(lab, manifest, params):
    made = lab.python(manifest["site"], f"""
print(json.dumps({{"made": frappe.get_all("ERP LINE Intake", filters={{"name": ["in", [{params['intake']!r}, {params.get('second', '')!r}]]}},
                                         pluck="purchase", limit_page_length=2)}}))
""")
    void_documents(lab, manifest["site"], [name for name in made.get("made") or [] if name])
    purchase.cleanup(lab, manifest, params)
    lab.python(manifest["site"], f"""
import os
from pearnly_core.cc_desktop import books
from pearnly_erp_portal.express import facts
frappe.set_user("Administrator")
second = frappe.db.get_value("ERP LINE Intake", {{"request_key": "flow-{params['tag']}-2"}})
if second:
    frappe.delete_doc("ERP LINE Intake", second, ignore_permissions=True, force=True)
for key in ({params['t7']!r}, {params['t8']!r}):
    path = facts._path(key)
    if os.path.exists(path):
        os.remove(path)
books.drop_device({DEVICE!r})
for name in frappe.get_all("ERP Product", filters={{"express_code": "RSB-" + {params['tag']!r}}}, pluck="name"):
    frappe.db.set_value("ERP Product", name, "is_active", 0, update_modified=False)
frappe.db.commit()
print("{{}}")
""")


def steps(params, camera_code=None):
    return purchase.steps(params)[:4]  # 开始前卡片、作答、建写入计划、开始


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    answered, planned, started = (by.get(k) or {} for k in ("作答发送", "建写入计划", "开始"))
    return [
        {"case": "by date the ticket would go into the other year's set (T.8); the conversation chose T.7",
         "seen": {k: params.get(k) for k in ("chosen", "by_date")},
         "ok": params.get("chosen") == "set" and params.get("by_date") == params["t8"]},
        {"case": "the start card never asks which account set", "seen": answered.get("asked"),
         "ok": not any(any(name in option for name in ("T.7", "T.8", "T7BOOK", "T8BOOK")) for a in answered.get("asked") or []
                       if isinstance(a, dict) for option in a.get("options") or [])},
        {"case": "the write plan writes into the conversation's set", "seen": planned,
         "ok": planned.get("status") == "ready" and planned.get("account_sets") == [params["t7"]]},
        {"case": "starting hands the ticket in", "seen": started,
         "ok": started.get("status") == "started" and params["doc_id"] in (started.get("documents") or [])},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from pearnly_core.cc_desktop import jobs
from pearnly_core.express_operator import tasks
from pearnly_erp_portal.express import api, contracts, conversation, push
from pearnly_erp_portal.integrations import intake
DOC = "Purchase Document"
frappe.set_user({USER!r})
def state(name):
    row = frappe.db.get_value(DOC, name, ["ledger_state", "ledger_reason", "ledger_book", "ledger_book_from", "ledger_job",
                                          "ledger_task"], as_dict=True) or {{}}
    row["job_book"] = frappe.db.get_value("Pearnly CC Job", row.get("ledger_job"), "book_key") if row.get("ledger_job") else ""
    row["job_key"] = frappe.db.get_value("Pearnly CC Job", row.get("ledger_job"), "request_key") if row.get("ledger_job") else ""
    fields = ("ledger_state", "ledger_reason", "ledger_book", "ledger_book_from", "ledger_job", "ledger_task", "job_book", "job_key")
    return {{k: str(row.get(k) or "") for k in fields}}
out = {{}}
made = frappe.db.get_value(intake.DOCTYPE, {params['intake']!r}, "purchase")
out["handed"] = state(made)
if not made:
    # 前面的步骤没把第一张提交成采购单（开始前卡片 / 作答 / 开始没成）：下面无从核，照实报断言不符，不让下标崩掉
    print(json.dumps(out, default=str))
    raise SystemExit
# 代录中途出错：开始之后同一任务再放一张、提交（`operator._submit_intake` 的提交范围），交代录前请求断掉 → 排队、无件、记着对话那本与任务
import base64, hashlib
pixel = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
file = frappe.get_doc({{"doctype": "File", "file_name": "{params['tag']}-2.png", "is_private": 1, "content": pixel}}).insert()
lines = [{{"item_type": "goods", "description": "ของเดิม {params['tag']}", "qty": 3, "unit_price": 100, "vat_rate": 7}}]
result = {{"doc_no": "{params['tag'].upper()}-2", "doc_date": {DAY!r}, "doc_kind": "purchase_invoice", "has_vat": 1,
          "supplier_name": "flow same book supplier {params['tag']}", "lines": lines, "printed": {{"total": "321.00"}}}}
rec = frappe.get_doc({{"doctype": intake.DOCTYPE, "status": intake.READY, "direction": "purchase", "owner": frappe.session.user,
                       "sent_by": frappe.session.user, "source": intake.SOURCE_CC, "session_id": {params['session']!r},
                       "request_key": "flow-{params['tag']}-2", "language": "zh", "media_type": "image", "company": {params['company']!r},
                       "party": "@doc", "is_paid": 1, "payment_method": "cash", "source_file": file.file_url,
                       "source_file_name": file.name, "file_hash": hashlib.sha256(pixel + b"2").hexdigest(),
                       "received_at": frappe.utils.now(), "result": json.dumps(result, ensure_ascii=False)}}).insert(ignore_permissions=True)
frappe.db.set_value(intake.DOCTYPE, rec.name, "line_choices", json.dumps(
    {{"lines": [{{"item_type": "goods", "product": {params['product']!r}, "new": False, "decided": True}}], "warehouse": {params['warehouse']!r}}}))
frappe.db.commit()
with conversation.for_task({params['task']!r}), conversation.operator_handing_in():
    intake.submit_chat(rec.name)
frappe.db.commit()
second = frappe.db.get_value(intake.DOCTYPE, rec.name, "purchase")
out["left_queued"] = state(second)
push.poll()
out["open_task_poll"] = state(second)  # 任务没结束：归代录，巡检不抢（不按时间）
# 第一张那件：电脑那边不在（撤掉代录那件，单据停在「没有电脑能写」，会自己好的原因）
if out["handed"]["ledger_job"]:
    jobs.cancel(out["handed"]["ledger_job"], "replaced")
push._set(DOC, made, {{"ledger_state": contracts.HELD, "ledger_reason": contracts.NO_WRITER, "ledger_job": None}})
frappe.db.commit()
push.poll()
out["open_task_retry"] = state(made)
# 人停掉这个代录任务（同 cleanup 的收尾写法）→ 每分钟重试接走两张，都写单上那本
frappe.db.set_value(tasks.DOCTYPE, {params['task']!r}, "status", "stopped", update_modified=False)
frappe.db.commit()
push.poll()
out["minute_retry"] = state(made)
out["late_poll"] = state(second)
# 网页「再写一次」：那件转人工
if out["minute_retry"]["ledger_job"]:
    frappe.db.set_value("Pearnly CC Job", out["minute_retry"]["ledger_job"], {{"status": "manual", "reason": "flow: computer failed"}},
                        update_modified=False)
    frappe.db.commit()
    api.retry(DOC, made)
out["web_retry"] = state(made)
print(json.dumps(out, default=str))
""")
    t7 = params["t7"]
    recorded = {"ledger_book": t7, "ledger_book_from": "conversation"}

    def has(row, **want):
        return all((row or {}).get(k) == v for k, v in want.items())

    task = params["task"]
    handed, left, held_open = (got.get(k) or {} for k in ("handed", "left_queued", "open_task_poll"))
    retry_open, minute, late, web = (got.get(k) or {} for k in ("open_task_retry", "minute_retry", "late_poll", "web_retry"))
    return [
        {"case": "the handed-in document records the conversation's set and its task; its operator job writes T.7", "saved": handed,
         "ok": has(handed, ledger_task=task, **recorded) and handed.get("job_book") == t7
         and handed.get("job_key", "").startswith("erp:operator:")},
        {"case": "a document left queued by a broken hand-in records T.7 and its task; the poll leaves it while the task is open",
         "saved": [left, held_open],
         "ok": has(left, ledger_state="queued", ledger_job="", ledger_task=task, **recorded) and held_open.get("ledger_job") == ""},
        {"case": "while the task is open the poll does not take the held one either", "saved": retry_open,
         "ok": retry_open.get("ledger_job") == "" and retry_open.get("ledger_reason") == "express.no_writer"},
        {"case": "after the task is stopped the minute retry writes T.7, not the dated T.8", "saved": minute,
         "ok": has(minute, **recorded) and minute.get("job_book") == t7 and minute.get("job_key", "").startswith("erp:purchase:")},
        {"case": "after the task is stopped the broken hand-in's leftover is written into T.7", "saved": late,
         "ok": has(late, **recorded) and late.get("job_book") == t7 and late.get("job_key", "").startswith("erp:purchase:")},
        {"case": "the web retry writes T.7", "saved": web,
         "ok": has(web, **recorded) and web.get("job_book") == t7 and web.get("ledger_job") != minute.get("ledger_job")},
    ]
