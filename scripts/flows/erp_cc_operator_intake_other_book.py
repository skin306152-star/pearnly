"""流程用例：公司有同期两本账套，对话选的不是现用那本（11-30 云端真机：现用账套是空模板 DAT，对话选的是 TEST）——读、认、判都落在
对话选中的那本（`express.book_match`，与写账准备同一式子 `target.pick(公司, 单据日期, 本对话账套)`）。

造数据（产品自己的函数，同 `erp_cc_conversation_ledger`）：一家接 Express 的公司，一台合成电脑报两本同期可写账套 T.8、T.9；按公司
从没选过同期哪本（现用账套 = 名单里可写的第一本 T.8，同 11-30 云端 Z1），按 T.8 落一次主档（T.8 的存货表里没有那件）；T.9 的资料里有一件
``BKO-<tag>``。代录对话建好后本对话账套选 T.9，放进一张识别好的收单记录（行上就是那件，ERP 里没有）。

1. 开始前卡片：不出这一行的物料题（不提新建）。
2. 逐题作答、发送（付款与 Express 那几项）。
3. 建写入计划：这张在要写的里，目标账套是 T.9（不是现用的 T.8）。
verify：行上认出的物料是按 T.9 的 Express 编码认领进 ERP 的（``express_book`` = T.9）；ERP 里没有按 T.8 建它。写入按本对话账套推的那一段由
`erp.cc.conversation-ledger` 覆盖。cleanup 删会话、收单记录，停用认领的那件。
"""
from __future__ import annotations

import json
import uuid

import erp_cc_operator_intake as purchase
from lab_year import YEAR_END

TITLE = "ERP CC 代录：同期两本账套、对话选的不是现用那本 → 开始前按对话那本认出、不提新建，写入计划目标是对话那本（11-30 云端真机）"
USER = purchase.USER
MY_NAME = "Flow Other Book Co"
MY_TAX = "0994000777051"
BRANCH = "00002"
DEVICE = "flow-erp-other-book"
T8_PATH, T9_PATH = "D:\\FLOWOB\\2568\\T8BOOK", "D:\\FLOWOB\\2568\\T9BOOK"


def prepare(lab, manifest):
    tag = "obk" + uuid.uuid4().hex[:6]
    out = lab.python(manifest["site"], f"""
import base64, hashlib
from frappe.utils import now_datetime
from pearnly_core.assistant import ledger, sessions
from pearnly_core.cc_desktop import books
from pearnly_erp_portal.express import choices, facts, masters, target
from pearnly_erp_portal.integrations import intake, line_items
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
def year(code, label, path):
    return {{"code": code, "name": label, "company": {MY_NAME!r}, "tax_id": {MY_TAX!r}, "branch": {BRANCH!r}, "path": path,
            "root": "D:\\\\FLOWOB", "row": 1, "writable": True, "uid": "flowob:" + code, "period_start": "2025-01-01",
            "period_end": "2025-12-31", "next_end": {YEAR_END!r}, "mapping": mapping}}
books.replace({DEVICE!r}, [year("T8", "T.8", {T8_PATH!r}), year("T9", "T.9", {T9_PATH!r})], now_datetime())
frappe.db.commit()
keys = {{row.path: row.book_key for row in frappe.get_all("Pearnly CC Book", filters={{"device": {DEVICE!r}}},
                                                          fields=["path", "book_key"], limit_page_length=10)}}
t8, t9 = keys[{T8_PATH!r}], keys[{T9_PATH!r}]
def data(products):
    return {{"version": 2, "customers": [], "suppliers": [], "products": products,
            "warehouses": [{{"code": "01", "name": "คลัง Flow"}}], "settings": {{"mainloc": "01"}}, "stock": [], "departments": [],
            "facts": {{"accounts": [{{"code": code, "name": code, "type": code[0]}} for code in (*mapping.values(), "11-01-01-00")],
                      "mapping": mapping, "catalog": {{"isacc_candidates": []}}}}}}
facts.save(t8, data([]))
facts.save(t9, data([{{"code": "BKO-{tag}", "name": "ของสมุด {tag}", "kind": "stock", "unit": "ชิ้น", "prices": []}}]))
day = frappe.utils.today()
row = frappe.db.get_value("ERP Company", co, ["name", "tax_id", "branch"], as_dict=True)
# 同 11-30 云端 Z1：同期两本，公司从没选过（现用账套 = 名单里可写的第一本 T.8），对话选了 T.9
masters.apply(co, "T.8", data([]))  # 按现用账套落一次主档（仓、接上时刻）
frappe.db.commit()
period = day[:7]
made = sessions.create(project=co, period=period, mode="operator")
frappe.db.set_value("Pearnly Assistant Session", {{"session_id": made["id"]}}, "title", {tag!r})
chosen = ledger.choose(made["id"], t9, by="guide")  # 引导卡上答的：只设本对话，公司现用仍是 T.8（右栏选择器选的会记成公司现用，12-16 主会话定）
pixel = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
file = frappe.get_doc({{"doctype": "File", "file_name": "{tag}.png", "is_private": 1, "content": pixel}}).insert()
lines = [{{"item_type": "goods", "description": "ของสมุด {tag}", "qty": 2, "unit_price": 100, "vat_rate": 7}}]
result = {{"doc_no": "{tag.upper()}-1", "doc_date": day, "doc_kind": "purchase_invoice", "has_vat": 1,
          "supplier_name": "flow other book supplier {tag}", "lines": lines, "printed": {{"total": "214.00"}}}}
doc = frappe.get_doc({{"doctype": intake.DOCTYPE, "status": intake.READY, "direction": "purchase", "owner": frappe.session.user,
                       "sent_by": frappe.session.user, "source": intake.SOURCE_CC, "session_id": made["id"],
                       "request_key": "flow-{tag}", "language": "zh", "media_type": "image", "company": co,
                       "party": "@doc", "is_paid": 1, "payment_method": "cash", "source_file": file.file_url,
                       "source_file_name": file.name, "file_hash": hashlib.sha256(pixel).hexdigest(),
                       "received_at": frappe.utils.now(), "result": json.dumps(result, ensure_ascii=False)}}).insert(ignore_permissions=True)
value = {{"lines": [{{"item_type": "goods", "product": None, "new": False, "decided": False}}],
         "warehouse": frappe.get_all("ERP Warehouse", filters={{"company": co, "is_active": 1}}, pluck="name",
                                     order_by="express_code asc", limit_page_length=1)[0]}}
frappe.db.set_value(intake.DOCTYPE, doc.name, "line_choices", json.dumps(value))
frappe.db.commit()
print(json.dumps({{"session": made["id"], "task": made.get("task") or "", "intake": doc.name, "period": period, "company": co,
                  "t8": t8, "t9": t9, "chosen": chosen.get("status"), "current": target.current(row, day)["key"]}}))
""")
    return {**out, "tag": tag, "direction": "purchase", "doc_id": "I:" + out["intake"], "no_computer": False, "new_item": False,
            "book_item": False, "seeded": False, "book": "", "facts_before": None, "cases": []}


def cleanup(lab, manifest, params):
    purchase.cleanup(lab, manifest, params)
    lab.python(manifest["site"], f"""
for name in frappe.get_all("ERP Product", filters={{"express_code": "BKO-" + {params['tag']!r}}}, pluck="name"):
    frappe.db.set_value("ERP Product", name, "is_active", 0, update_modified=False)
frappe.db.commit()
print("{{}}")
""")


def steps(params, camera_code=None):
    return purchase.steps(params)[:4]  # 开始前卡片、作答、建写入计划、开始（11-30 22:57：开始之后才出「选账套」）


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    card, answered, planned, started = (by.get(k) or {} for k in ("开始前卡片", "作答发送", "建写入计划", "开始"))
    return [
        {"case": "the conversation is on the non-current account set", "seen": {k: params.get(k) for k in ("chosen", "current")},
         "ok": params.get("chosen") == "set" and params.get("current") == params["t8"]},
        {"case": "the start card does not ask the line the conversation's set has as a new item", "seen": answered.get("asked"),
         "ok": bool(card.get("got")) and not any("ของสมุด" in (a.get("q") or "") or any("新建" in o for o in a.get("options") or [])
                                                for a in answered.get("asked") or [] if isinstance(a, dict))},
        # 11-30 22:57 云端真机：对话选了 TEST，开始卡仍问账套、推荐现用那本。对话账套已定就不再问账套
        {"case": "the start card never asks which account set (the conversation already chose T.9)", "seen": answered.get("asked"),
         "ok": not any(any(name in option for name in ("T.8", "T.9", "T8BOOK", "T9BOOK")) for a in answered.get("asked") or []
                       if isinstance(a, dict) for option in a.get("options") or [])},
        {"case": "the write plan writes the ticket into the conversation's set, not the current one", "seen": planned,
         "ok": planned.get("status") == "ready" and params["doc_id"] in (planned.get("documents") or [])
         and planned.get("account_sets") == [params["t9"]]},
        {"case": "starting hands the ticket in without stopping on which account set", "seen": started,
         "ok": started.get("status") == "started" and params["doc_id"] in (started.get("documents") or [])},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
row = frappe.db.get_value("ERP LINE Intake", {params['intake']!r}, "line_choices")
lines = (json.loads(row or "null") or {{}}).get("lines") or []
product = (lines[0] or {{}}).get("product") if lines else None
info = frappe.db.get_value("ERP Product", product, ["express_code", "express_company", "express_book"], as_dict=True) if product else {{}}
made = frappe.db.get_value("ERP LINE Intake", {params['intake']!r}, "purchase")
doc = frappe.db.get_value("Purchase Document", made, ["ledger_state", "ledger_reason", "ledger_book", "ledger_job"], as_dict=True) \
    if made else None
job = frappe.db.get_value("Pearnly CC Job", doc.ledger_job, "book_key") if doc and doc.ledger_job else None
print(json.dumps({{"product": product or "", "info": info or {{}}, "decided": bool(lines and lines[0] and lines[0].get("decided")),
                  "doc": doc or {{}}, "job_book": job or ""}}, default=str))
""")
    info = got.get("info") or {}
    return [
        {"case": "the line's item was claimed from the conversation's set (T.9) by its Express code", "saved": got,
         "ok": got.get("decided") is True and info.get("express_code") == "BKO-" + params["tag"]
         and info.get("express_company") == params["company"] and info.get("express_book") == "T.9"},
        {"case": "the submitted document is never held on which account set and is written into T.9", "saved": got,
         "ok": "account_set" not in str((got.get("doc") or {}).get("ledger_reason") or "")
         and (got.get("doc") or {}).get("ledger_book") in (None, "", params["t9"]) and got.get("job_book") in ("", params["t9"])},
    ]
