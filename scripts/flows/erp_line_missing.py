"""流程用例：ERP LINE 收到缺供应商、单号的采购票，卡上直接写缺什么、不给「保存」（D-134）；没读到客户的销售票，按钮与搜索结果只写
人认得的编码（D-135）。都是 12-27 三星真机看到的。

造数据（只用 new 数据集，公司接了 Express，账套资料放一份最小的）：四张 LINE 收进来的票——
- 采购，供应商名称、税号都没读到，行还没定（本来要问物料与仓库）；
- 采购，有供应商、含税、没有单号；
- 采购，什么都不缺（对照：照旧有题或有「保存」）；
- 销售，完整税票没读到客户；另建一位没有 Express 编码的客户供搜索。
在站点里照识别完、点按钮、打字的调法走（`line_questions.begin` / `handlers._save_card` / `line_questions.text`），LINE 的回复在脚本里截下。
同时看 CC 复核卡（`guide_documents._row`）：缺供应商的那张标成写不了，其余不受影响。用完全部删掉、还原账套资料。
"""
from __future__ import annotations

import uuid

from erp_line_save_asks_open import PIXEL, USER

TITLE = "ERP LINE 缺供应商、单号的票卡上写原因、不给保存；选客户的按钮不露内部记号（12-27 D-134、D-135）"


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    company = manifest["company"]
    lab.keep_fields(manifest["site"], "ERP Company", company, ["express_sync_state"])
    return lab.python(manifest["site"], f"""
import base64, hashlib, os
from pearnly_erp_portal.express import facts, push, target
from pearnly_erp_portal.integrations import intake
from pearnly_erp_portal.masters import company as companies
frappe.set_user({USER!r})
company, tag = {company!r}, {tag!r}
companies.set_active_company(company)
key = target.pick(push._company(company), frappe.utils.nowdate())["book"]["key"]
path = facts._path(key)
backup = path + ".flow-" + tag
if os.path.exists(path):
    os.replace(path, backup)
facts.save(key, {{"version": 2, "customers": [{{"code": "เงินสด", "name": "เงินสด"}}], "suppliers": [], "departments": [], "products": [],
    "facts": {{"accounts": [{{"code": code, "name": code, "type": code[0]}} for code in (
                   "11-01-01-00", "11-02-01-00", "11-04-01-00", "41-01-00-00", "11-03-01-00", "21-04-01-00",
                   "51-03-00-00", "21-01-01-00", "11-06-01-00")],
              "mapping": {{"revenue_acc": "41-01-00-00", "ar_acc": "11-03-01-00", "vat_output_acc": "21-04-01-00",
                          "fallback_acc": "51-03-00-00", "ap_acc": "21-01-01-00", "vat_input_acc": "11-06-01-00"}},
              "catalog": {{"isacc_candidates": [{{"code": "DM", "desc": "Goods", "inv_acc": "11-04-01-00", "fit": True, "used_by": 1}}],
                          "fingerprint": {{"stock_master_count": 1}}}}}}}})
customer = frappe.get_doc({{"doctype": "ERP Customer", "customer_name": "Flow d135 " + tag, "is_active": 1}}).insert(ignore_permissions=True).name
def ticket(mark, direction, **face):
    file = frappe.get_doc({{"doctype": "File", "file_name": f"{{mark}}-{{tag}}.png", "is_private": 1,
                           "content": base64.b64decode({PIXEL!r}) + (mark + tag).encode()}}).insert(ignore_permissions=True)
    result = {{"doc_date": frappe.utils.nowdate(), "has_vat": 1, "vat_rate": 7, "price_mode": "exclusive", "document_type": "tax_invoice",
              "doc_kind": "purchase_invoice" if direction == "purchase" else "tax_invoice",
              "lines": [{{"item_type": "goods", "description": f"Flow {{mark}} {{tag}}", "qty": 1, "unit": "กล่อง", "unit_price": 112, "vat_rate": 7}}], **face}}
    return frappe.get_doc({{"doctype": intake.DOCTYPE, "status": intake.READY, "direction": direction, "sent_by": {USER!r},
        "line_user_id": "U-flow-d134-" + tag, "language": "zh", "media_type": "image", "company": company, "party": "@doc", "source": "line",
        "is_paid": 0, "payment_method": "", "source_file": file.file_url, "source_file_name": file.name,
        "file_hash": hashlib.sha256((mark + tag).encode()).hexdigest(), "received_at": frappe.utils.now(),
        "line_choices": json.dumps({{"warehouse": None, "payment_decided": True, "lines": [{{"item_type": "goods", "product": None, "new": False, "decided": False}}]}}),
        "result": json.dumps(result, ensure_ascii=False)}}).insert(ignore_permissions=True).name
names = {{"supplier": ticket("D134A", "purchase", doc_no="D134A-" + tag),
         "number": ticket("D134B", "purchase", supplier_name="Flow d134 party " + tag),
         "whole": ticket("D134C", "purchase", doc_no="D134C-" + tag, supplier_name="Flow d134 party " + tag),
         "customer": ticket("D135", "sales", doc_no="D135-" + tag)}}
frappe.db.commit()
print(json.dumps({{"names": names, "customer": customer, "path": path, "backup": backup, "tag": tag, "uid": "U-flow-d134-" + tag}}))
""")


def steps(params, camera_code=None):
    return []


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from unittest import mock
from pearnly_core import line_session
from pearnly_core.line_ui import waiting
from pearnly_erp_portal.express import guide_documents
from pearnly_erp_portal.integrations import handlers, intake, line_flow, line_out, line_questions
frappe.set_user({USER!r})
names, uid, tag = {params["names"]!r}, {params["uid"]!r}, {params["tag"]!r}
frappe.local.lang = "zh"
sent, out = [], {{"cards": {{}}, "saves": {{}}, "review": {{}}}}
capture = lambda messages: sent.append([m for m in messages or [] if isinstance(m, dict)]) or True
def seen(message):
    raw = json.dumps(message, ensure_ascii=False)
    return {{"card": message.get("type") == "flex", "text": message.get("text") or "", "save": "a=erp_save" in raw, "raw": raw if message.get("type") == "flex" else "",
            "buttons": [item["action"].get("label") for item in (message.get("quickReply") or {{}}).get("items") or ()]}}
setattr(frappe.local, line_out.USER, uid)
with mock.patch("pearnly_core.line.reply", side_effect=lambda token, messages: capture(messages)), \\
        mock.patch("pearnly_core.line.reply_or_push", side_effect=lambda to, messages, token="", **kw: capture(messages)), \\
        mock.patch("pearnly_core.line.push", side_effect=lambda to, messages, **kw: capture(messages)):
    for key, name in names.items():
        line_session.clear_session(uid)
        waiting.save(line_flow.STATE, uid, [], set(names.values()))  # 上一张还在问的不接到这一张后面
        line_session.set_session(uid, line_flow.STATE, {{"direction": "sales" if key == "customer" else "purchase", "entry": "upload",
                                 "company": {manifest["company"]!r}, "party": "@doc", "is_paid": 0, "payment_method": ""}}, ttl_minutes=30)
        frappe.db.commit()
        messages = line_questions.begin(uid, [name]) or []
        frappe.db.commit()
        out["cards"][key] = [seen(message) for message in messages]
        if key == "customer":
            line_questions.text(uid, {USER!r}, "Flow d135 " + tag, "flow-token-t")
            frappe.db.commit()
            out["found"] = [seen(message) for message in (sent[-1] if sent else [])]
    for key in ("supplier", "number"):
        line_session.clear_session(uid)
        frappe.db.commit()
        handlers._save_card(names[key], "flow-token-" + key)
        frappe.db.commit()
        out["saves"][key] = [seen(message) for message in (sent[-1] if sent else [])]
        out["saves"][key + "_status"] = frappe.db.get_value(intake.DOCTYPE, names[key], "status")
for key, name in names.items():
    out["review"][key] = guide_documents._row("I:" + name, frappe.get_doc(intake.DOCTYPE, name))["blocking"]
print(json.dumps(out, ensure_ascii=False, default=str))
""")
    cards, saves, review = got.get("cards") or {}, got.get("saves") or {}, got.get("review") or {}
    out = []
    for key, word in (("supplier", "缺少供应商"), ("number", "缺少单号")):
        rows = cards.get(key) or []
        out.append({"case": f"{word}：不问别的，只出一张写着原因、没有「保存」的卡", "seen": rows,
                    "ok": len(rows) == 1 and rows[0]["card"] and word in rows[0]["raw"] and not rows[0]["save"]})
        said = saves.get(key) or []
        out.append({"case": f"{word}：旧卡上点保存，回这句 +【编辑】，不入账、不问题", "seen": said,
                    "ok": len(said) == 1 and said[0]["text"] == word and len(said[0]["buttons"]) == 1 and saves.get(key + "_status") == "ready"})
    whole = cards.get("whole") or []
    out.append({"case": "什么都不缺的照旧问题或给「保存」", "seen": whole, "ok": bool(whole) and bool(whole[-1]["buttons"] or whole[-1]["save"])})
    shown = [*(cards.get("customer") or []), *(got.get("found") or [])]
    text = " ".join([row["text"] for row in shown] + [label for row in shown for label in row["buttons"]])
    out.append({"case": "选客户：有「散客」按钮，不露 @any", "seen": cards.get("customer"),
                "ok": "散客" in ((cards.get("customer") or [{"buttons": []}])[-1]["buttons"]) and "@any" not in text})
    out.append({"case": "打名称搜到客户，不露 ERP 记录号", "seen": got.get("found"),
                "ok": f"1. Flow d135 {params['tag']}" in " ".join(row["text"] for row in got.get("found") or []) and params["customer"] not in text})
    out.append({"case": "CC 复核卡：只有缺供应商的那张标成缺对方", "seen": review,
                "ok": "party_name" in review.get("supplier", []) and all("party_name" not in review.get(key, []) for key in ("number", "whole", "customer"))})
    return out


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
import os
from pearnly_core import line_session
from pearnly_core.line_ui import waiting
from pearnly_erp_portal.integrations import intake, line_flow
frappe.set_user("Administrator")
path, backup = {params.get("path")!r}, {params.get("backup")!r}
if path and os.path.exists(path):
    os.remove(path)
if backup and os.path.exists(backup):
    os.replace(backup, path)
for name in {list((params.get("names") or {}).values())!r}:
    if frappe.db.exists(intake.DOCTYPE, name):
        frappe.delete_doc(intake.DOCTYPE, name, ignore_permissions=True, force=True)
if {params.get("customer") or ""!r}:
    frappe.delete_doc("ERP Customer", {params.get("customer") or ""!r}, ignore_permissions=True, force=True)
if {params.get("uid") or ""!r}:
    line_session.clear_session({params.get("uid") or ""!r})
    waiting.save(line_flow.STATE, {params.get("uid") or ""!r}, [], set({list((params.get("names") or {}).values())!r}))
frappe.db.commit()
print("{{}}")
""")
