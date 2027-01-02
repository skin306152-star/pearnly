"""流程用例：账套服务器夜里关着，LINE 收的采购票停着等选过的那本账套；早上它回来了自动写进它（12-28 D-213，主会话定）。

造一家自己的公司：同一税号、同一会计期间两本账套（C 盘副本、S 盘真账），人选过真账；账套资料各放一份最小的。真站点真库，不连 LINE、不连 Express：
1. 晚上：真账那本不在名单里，只剩 C 盘副本。LINE 卡片点「保存」→ 不先问、直接存成采购单，停下出「账套」题，没有写账件；每分钟那一轮跑几遍，仍不写副本；
2. 页面：单据的 Express 弹窗列着这一题，能选；「待处理」里有这一张；
3. 另一家公司同期两本、从没选过：LINE 点「保存」先问；网页存的那张停着，全程不自动写；
4. 早上：电脑把真账报上来 → 名单一变就自动排上写账件，写的是真账；副本一件都没有；LINE 用户没有再答题。
用完全部删掉。
"""
from __future__ import annotations

import json
import random

from desk_list import IDLE

TITLE = "ERP LINE 晚上进来的票等选过的那本账套，早上回来自动写进它；剩下的副本、从没选过的都不自动写（12-28 D-213）"
USER = "admin@erp.regression"
PIXEL = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="

SHARED = """
from unittest import mock
from pearnly_core.cc_desktop import documents
from pearnly_erp_portal.express import book_match, choices, companies, facts, pending, push, target
from pearnly_erp_portal.integrations import handlers, intake, line_out
import hashlib as _h
key_of = lambda tag, at, kind: _h.sha1(f"away-{tag}-{at}-{kind}".encode()).hexdigest()   # 账套键是 40 位十六进制
def book(device, key, path, tax, label):
    documents.new(documents.BOOK, frappe.generate_hash(length=20), {"device": device, "book_key": key, "label": label, "company": label, "tax_id": tax, "branch": "00000",
                  "path": path, "root": path.split("/")[0], "period_start": YEAR + "-01-01", "period_end": YEAR + "-12-31", "writable": 1})
def state(name):
    row = frappe.db.get_value(push.PURCHASE, name, ["ledger_state", "ledger_reason", "ledger_book", "ledger_needed", "ledger_job"], as_dict=True)
    jobs = frappe.get_all("Pearnly CC Job", filters={"source_doctype": push.PURCHASE, "source_name": name, "status": ["!=", "cancelled"]}, pluck="book_key")
    return {**row, "jobs": jobs, "asks": [[item["kind"], [o["code"] for o in item.get("options") or ()]] for item in json.loads(row.ledger_needed or "[]")]}
"""


def prepare(lab, manifest):
    rng = random.Random()
    tag = f"{rng.randint(0, 0xFFFFFF):06x}"
    taxes = ["01055" + "".join(str(rng.randint(0, 9)) for _ in range(8)) for _ in range(3)]
    return lab.python(manifest["site"], f"""
import base64, hashlib
YEAR = frappe.utils.nowdate()[:4]
{SHARED}
frappe.set_user("Administrator")
tag, taxes = {tag!r}, {taxes!r}
# 电脑用的是录入人自己的一台、在线：回来以后写得出去
device = documents.new(documents.DEVICE, "PCD-AWAY" + tag, {{"device_label": "AWAY " + tag, "token_digest": "away-" + tag, "companion_version": "1.12.30",
                                                             "max_payload_version": 99, "last_seen_at": frappe.utils.now_datetime(), "signed_in_user": {USER!r}}}).name
made = []
for at, tax in enumerate(taxes[:2]):
    label = f"บริษัท กลับมา {{tag}} {{at}} จำกัด"
    company = frappe.get_doc({{"doctype": "ERP Company", "company_name": label, "tax_id": tax, "branch": "00000", "is_active": 1, "express_enabled": 1,
                              "express_linked_at": "2026-01-01 00:00:00"}}).insert(ignore_permissions=True).name
    made.append(company)
    for kind, path in (("copy", f"C:/Copy/{{tag}}{{at}}"), ("real", f"S:/ACC/{{tag}}{{at}}")):
        key = key_of(tag, at, kind)
        book(device, key, path, tax, label)
        facts.save(key, {{"version": 2, "customers": [], "suppliers": [], "products": [], "warehouses": [{{"code": "01", "name": "W"}}], "settings": {{"mainloc": "01"}},
                         "stock": [], "departments": [], "facts": {{"accounts": [{{"code": code, "name": code, "type": code[0]}} for code in (
                             "11-01-01-00", "11-02-01-00", "51-03-00-00", "21-01-01-00", "11-06-01-00", "41-01-00-00", "11-03-01-00", "21-04-01-00")],
                         "mapping": {{"revenue_acc": "41-01-00-00", "ar_acc": "11-03-01-00", "vat_output_acc": "21-04-01-00", "fallback_acc": "51-03-00-00",
                                     "ap_acc": "21-01-01-00", "vat_input_acc": "11-06-01-00"}}, "catalog": {{"isacc_candidates": []}}}}}})
real = key_of(tag, 0, "real")
choices.remember(made[0], choices.ACCOUNT_SET, "year:" + YEAR + "-01-01", real, "S")   # 第一家人选过真账，第二家从没选过
choices.remember(made[0], "account", "purchase|" + taxes[2] + "|flowaway", "51-03-00-00", "x", book=book_match.answer_key(made[0]))       # 老供应商：费用科目早选过，不因别的题停下
# 晚上：真账那本不在名单里
frappe.db.delete(documents.BOOK, {{"book_key": real}})
frappe.db.commit()
frappe.set_user({USER!r})
uid, names = "U-flow-away-" + tag, []
for at, company in enumerate(made):
    file = frappe.get_doc({{"doctype": "File", "file_name": f"away-{{tag}}-{{at}}.png", "is_private": 1, "content": base64.b64decode({PIXEL!r}) + f"{{tag}}{{at}}".encode()}}).insert(ignore_permissions=True)
    result = {{"doc_date": frappe.utils.nowdate(), "has_vat": 1, "vat_rate": 7, "price_mode": "exclusive", "doc_kind": "purchase_invoice", "doc_no": f"AWAY-{{tag}}-{{at}}",
              "supplier_name": "Flow away " + tag, "supplier_tax_id": taxes[2], "printed": {{"subtotal": 100, "vat": 7, "total": 107}},
              "lines": [{{"item_type": "service", "description": "flow away", "qty": 1, "unit": "", "unit_price": 100, "vat_rate": 7}}]}}
    names.append(frappe.get_doc({{"doctype": intake.DOCTYPE, "status": intake.READY, "direction": "purchase", "sent_by": {USER!r}, "line_user_id": uid, "language": "zh",
        "media_type": "image", "company": company, "party": "@doc", "source": "line", "is_paid": 0, "payment_method": "", "source_file": file.file_url, "source_file_name": file.name,
        "file_hash": hashlib.sha256(f"{{tag}}{{at}}".encode()).hexdigest(), "received_at": frappe.utils.now(),
        "line_choices": json.dumps({{"payment_decided": True, "lines": [{{"item_type": "service", "decided": True}}]}}),
        "result": json.dumps(result, ensure_ascii=False)}}).insert(ignore_permissions=True).name)
from pearnly_erp_portal.integrations import line_items
line_items.remember_express_items(frappe.get_doc(intake.DOCTYPE, names[0]), [0])   # 晚上在 LINE 里答过这一行记费用（D-289）
frappe.db.commit()
setattr(frappe.local, line_out.USER, uid)
said = []
grab = lambda *args, **kw: said.append([m.get("text") or m.get("altText") or m.get("type") for m in (args[1] if len(args) > 1 else []) if isinstance(m, dict)]) or True
with mock.patch("pearnly_core.line.reply", side_effect=grab), mock.patch("pearnly_core.line.reply_or_push", side_effect=lambda to, messages, token="", **kw: grab(to, messages)), \\
        mock.patch("pearnly_core.line.push", side_effect=lambda to, messages, **kw: grab(to, messages)), mock.patch("pearnly_core.line.start_loading", return_value=True):
    from pearnly_erp_portal.integrations import line_questions
    from pearnly_core import line_session
    from pearnly_erp_portal.integrations import line_flow
    line_session.set_session(uid, line_flow.STATE, {{"direction": "purchase", "entry": "upload", "company": made[0], "party": "@doc", "is_paid": 0, "payment_method": ""}}, ttl_minutes=30)
    handlers._save_card(names[0], "flow-token")
    frappe.db.commit()
    first = frappe.db.get_value(intake.DOCTYPE, names[0], "purchase")
    push.send(push.PURCHASE, first)
    frappe.db.commit()
    from pearnly_erp_portal.integrations import line_cards
    row = frappe.get_doc(intake.DOCTYPE, names[0])
    after = [m.get("text") or "" for m in line_cards.asked_or(row, line_cards.result(row, final=True), uid)]
    waiting = line_questions.open_question(uid)       # 存完停着的那张没占着会话
    handlers._save_card(names[1], "flow-token")
    frappe.db.commit()
# 从没选过的那家：LINE 点「保存」先问（同以前），另从网页存一张停着的
from pearnly_erp_portal.masters import company as company_api
from pearnly_erp_portal.purchasing import entry as purchase, suppliers
company_api.set_active_company(made[1])
web = purchase.post({{"company": made[1], "supplier": suppliers.create_supplier(supplier_name="Flow away web " + tag)["name"], "doc_date": frappe.utils.nowdate(), "currency": "THB", "fx_rate": 1,
                     "has_vat": 1, "price_mode": "exclusive", "doc_kind": "purchase_invoice", "update_stock": 0, "doc_no": "AWAYW-" + tag, "printed_total": 107,
                     "lines": [{{"item_type": "service", "description": "flow away", "qty": 1, "unit_price": 100, "vat_rate": 7}}]}}, request_id="flow-away-" + tag)["name"]
frappe.db.commit()
docs = [frappe.db.get_value(intake.DOCTYPE, names[0], "purchase"), web]
out = {{"tag": tag, "taxes": taxes, "companies": made, "device": device, "intakes": names, "docs": docs, "uid": uid, "said": said, "real": real, "copy": key_of(tag, 0, "copy"),
       "after": after, "asking_after_first": bool(waiting), "statuses": [frappe.db.get_value(intake.DOCTYPE, name, "status") for name in names]}}
if all(docs):
    for name in docs:
        push.send(push.PURCHASE, name)
        frappe.db.commit()
    for _minute in range(3):
        push.poll()
        frappe.db.commit()
    out["night"] = [state(name) for name in docs]
    out["doc"] = docs[0]
print(json.dumps(out, ensure_ascii=False, default=str))
""")


def steps(params, camera_code=None):
    doc = json.dumps(params.get("doc") or "")
    return [
        {"name": "单据的账套题", "shot": True, "js": IDLE +
         "await idle(); const seen=(await frappe.call({method:'pearnly_erp_portal.express.api.document_express',args:{doctype:'Purchase Document',name:" + doc + "}})).message||{};"
         "return {needed:(seen.needed||[]).map(i=>({kind:i.kind,options:(i.options||[]).map(o=>o.code||o.value)})), can_answer:!!seen.can_answer, state:seen.state||''};"},
    ]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") or {} for r in results if r.get("step") == "单据的账套题"), {})
    night = (params.get("night") or [{}, {}])
    copy = params.get("copy")
    return [
        {"case": "晚上：LINE 那张不先问、存成采购单，两张都停下问账套，没有写账件；从没选过的那家 LINE 照旧先问", "seen": {"night": night, "said": params.get("said"), "statuses": params.get("statuses")},
         "ok": [row.get("ledger_state") for row in night] == ["held", "held"] and [row.get("ledger_reason") for row in night] == ["choice_needed:account_set:away", "choice_needed:account_set"]
         and (params.get("statuses") or [])[:2] == ["confirmed", "ready"] and not any(row.get("jobs") for row in night) and night[0].get("asks") == [["account_set", [copy]]]},
        {"case": "存完那张只回「录入中 · 选择账套」，不在 LINE 里接着问，会话空着，后面的票照常出卡", "seen": {"after": params.get("after"), "asking": params.get("asking_after_first")},
         "ok": len(params.get("after") or []) == 1 and not params.get("asking_after_first") and "1." not in params["after"][0]},
        {"case": "单据的 Express 弹窗：列着账套题、能选", "seen": seen,
         "ok": [item.get("kind") for item in seen.get("needed") or []] == ["account_set"] and bool(seen.get("can_answer"))},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
YEAR = frappe.utils.nowdate()[:4]
{SHARED}
frappe.set_user({USER!r})
docs, tag = {params['docs']!r}, {params['tag']!r}
listed = [item.name for item in frappe.get_all(push.PURCHASE, filters={{"name": ["in", docs]}}, fields=["name", "ledger_state", "ledger_reason"])
          if pending.contracts.needs_person(item.ledger_state, item.ledger_reason)]
company = {params['companies'][0]!r}
told = lambda: {{row.book or "": row.value for row in frappe.get_all(choices.CHOICE, filters={{"company": company, "kind": "item"}}, fields=["book", "value"], limit_page_length=9)}}
out = {{"needs_person": sorted(listed) == sorted(docs), "told": told(), "key_at_night": book_match.answer_book(company)}}
# 早上：电脑把真账报上来，名单一变就重看一遍（`companies.announce`）
frappe.set_user("Administrator")
book({params['device']!r}, {params['real']!r}, "S:/ACC/" + tag + "0", {params['taxes'][0]!r}, "x")
frappe.db.set_value(documents.DEVICE, {params['device']!r}, "last_seen_at", frappe.utils.now_datetime(), update_modified=False)
frappe.db.commit()
push.rejudge_no_book()
frappe.db.commit()
push.poll()
frappe.db.commit()
out["key_back"] = book_match.answer_book(company)
print(json.dumps({{**out, "morning": [state(name) for name in docs]}}, ensure_ascii=False, default=str))
""")
    back, never = got["morning"]
    return [
        {"case": "等的时候算要人处理的（在「待处理」里看得见）", "saved": got, "ok": got["needs_person"]},
        {"case": "晚上答的题记在选过的那本名下，早上它回来就认得，不再问（D-289）", "saved": [got.get("told"), got.get("key_at_night"), got.get("key_back")],
         "ok": got.get("told") == {params["real"]: "__expense__"} and got.get("key_at_night") == [params["real"], False] and got.get("key_back") == [params["real"], True]},
        {"case": "早上真账回来：自动写进真账，副本一件都没有", "saved": back,
         "ok": (back["ledger_state"], back["ledger_book"]) == ("queued", params["real"]) and set(back["jobs"]) <= {params["real"]}
         and (back["jobs"] == [params["real"]] or back["ledger_reason"] in ("", "express.no_writer"))},
        {"case": "从没选过的那张：还停着问，没有写账件", "saved": never,
         "ok": never["ledger_state"] == "held" and never["ledger_reason"] == "choice_needed:account_set" and not never["jobs"]},
    ]


def cleanup(lab, manifest, params):
    tag = params.get("tag") or "-none-"
    lab.python(manifest["site"], f"""
import hashlib, os
from pearnly_core import line_session
from pearnly_core.cc_desktop import documents
from pearnly_erp_portal.express import facts, push
from pearnly_erp_portal.integrations import intake
frappe.set_user("Administrator")
companies = {params.get("companies") or ["-"]!r}
for name in {[name for name in params.get("docs") or [] if name]!r}:
    frappe.db.delete("Pearnly CC Job", {{"source_doctype": push.PURCHASE, "source_name": name}})
    frappe.db.delete("Purchase Line", {{"parent": name}})
    frappe.db.delete(push.PURCHASE, {{"name": name}})
for name in {params.get("intakes") or []!r}:
    frappe.db.delete(intake.DOCTYPE, {{"name": name}})
for doctype in ("ERP Express Choice", "ERP Warehouse", "ERP POS Terminal"):
    frappe.db.delete(doctype, {{"company": ["in", companies]}})
frappe.db.delete("ERP Company", {{"name": ["in", companies]}})
frappe.db.delete("ERP Supplier", {{"supplier_name": ["like", "Flow away%{tag}"]}})
frappe.db.delete(documents.BOOK, {{"device": "PCD-AWAY{tag}"}})
frappe.db.delete(documents.DEVICE, {{"name": "PCD-AWAY{tag}"}})
for at in range(2):
    for kind in ("copy", "real"):
        path = facts._path(hashlib.sha1(f"away-{tag}-{{at}}-{{kind}}".encode()).hexdigest())
        for file in (path, path + ".lock"):
            if os.path.exists(file):
                os.remove(file)
line_session.clear_session({params.get("uid") or "-"!r})
frappe.db.commit()
print("{{}}")
""")
