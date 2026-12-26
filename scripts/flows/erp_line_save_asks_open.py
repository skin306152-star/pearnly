"""流程用例：LINE 卡片「保存」时这张还有没答的题，在 LINE 里接着问，答完照常保存（D-115，12-25 三星：同一批两张票同一个新品名、
单位写得不一样，第二张保存时只回「单位 · 品名」+【编辑】，不说要做什么）。

造数据（只用 new 数据集，公司接了 Express，账套资料放一份最小的）：一件按「กล่อง」记的已有物料；一张 LINE 收进来的采购票，行写「อัน」、
出卡时是「新建」（那时没有单位题）。出卡以后这一行认成那件已有物料（同 D-106：同批另一张保存时建出了这件，这张跟着用它），单位题这时才有。
在站点里照 LINE 回调的调法走（`handlers._save_card` → 出题器的按钮 `line_questions.answer`），LINE 的回复在脚本里截下、不连 LINE：
- 点保存：回的是那道单位题（选项有「กล่อง」），不是「单位 · 品名」+【编辑】；这时不入账；
- 先拿同样的另一张走一遍取消（D-120，12-26 三星）：出了单位题不答，从卡片上点「取消」——票作废，题跟着没了，旧按钮只回已失效、不再带出同一题；
  接着这一张照样出得了题（不排在那道死题后面）；
- 正在答一张的单位题时点另一张的「保存」（D-124，12-26 三星）：回「排队中」、按钮仍是在问的那道题的；在问的那张取消后接着问排着的这张；
- 点「กล่อง」：照常保存，收单记录已提交、ERP 采购单的这一行是 กล่อง；会话里不留「问完要保存」的记号。
用完作废单据、删收单记录与这件物料的单位答案、停用物料、还原账套资料、清掉造的 LINE 会话。
"""
from __future__ import annotations

import uuid

from erp_lib import void_documents

TITLE = "ERP LINE 卡片保存时还有没答的单位题：在 LINE 里接着问，答完照常保存（12-25 D-115）"
USER = "admin@erp.regression"
TAX = "0105561000105"  # 编造
PIXEL = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    company = manifest["company"]
    warehouse = next(w["name"] for w in manifest["warehouses"] if w.get("company") in (None, company))
    lab.keep_fields(manifest["site"], "ERP Company", company, ["express_sync_state"])
    return lab.python(manifest["site"], f"""
import base64, hashlib, os, uuid
from unittest import mock
from pearnly_core import line_session
from pearnly_erp_portal.express import facts, push, target
from pearnly_erp_portal.integrations import handlers, intake, line_flow, line_out, line_questions
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.products import service as items
frappe.set_user({USER!r})
company, warehouse, tag = {company!r}, {warehouse!r}, {tag!r}
companies.set_active_company(company)
key = target.pick(push._company(company), frappe.utils.nowdate())["book"]["key"]
path = facts._path(key)
backup = path + ".flow-" + tag
if os.path.exists(path):
    os.replace(path, backup)
facts.save(key, {{"version": 2, "customers": [], "suppliers": [], "departments": [], "products": [],
    "facts": {{"accounts": [{{"code": code, "name": code, "type": code[0]}} for code in (
                   "11-01-01-00", "11-02-01-00", "11-04-01-00", "41-01-00-00", "11-03-01-00", "21-04-01-00",
                   "51-03-00-00", "21-01-01-00", "11-06-01-00")],
              "mapping": {{"revenue_acc": "41-01-00-00", "ar_acc": "11-03-01-00", "vat_output_acc": "21-04-01-00",
                          "fallback_acc": "51-03-00-00", "ap_acc": "21-01-01-00", "vat_input_acc": "11-06-01-00"}},
              "catalog": {{"isacc_candidates": [{{"code": "DM", "desc": "Goods", "inv_acc": "11-04-01-00", "fit": True, "used_by": 1}}],
                          "fingerprint": {{"stock_master_count": 1}}}}}}}})
title = "Flow d115 " + tag
product = items.create_product(product_name=title, unit="กล่อง", unit_price=1, default_cost=1)["name"]
frappe.db.commit()
uid = "U-flow-d115-" + tag
file = frappe.get_doc({{"doctype": "File", "file_name": f"d115-{{tag}}.png", "is_private": 1,
                       "content": base64.b64decode({PIXEL!r})}}).insert(ignore_permissions=True)
result = {{"doc_date": frappe.utils.nowdate(), "has_vat": 1, "vat_rate": 7, "price_mode": "exclusive", "doc_kind": "purchase_invoice",
          "doc_no": "D115-" + tag, "supplier_name": "Flow d115 party", "supplier_tax_id": {TAX!r},
          "lines": [{{"item_type": "goods", "description": title, "qty": 2, "unit": "อัน", "unit_price": 50, "vat_rate": 7}}]}}
chosen = {{"warehouse": warehouse, "payment_decided": True,
          "lines": [{{"item_type": "goods", "product": None, "new": True, "decided": True, "negallow": "N"}}]}}
name = frappe.get_doc({{"doctype": intake.DOCTYPE, "status": intake.READY, "direction": "purchase", "sent_by": {USER!r},
    "line_user_id": uid, "language": "zh", "media_type": "image", "company": company, "party": "@doc", "source": "line",
    "is_paid": 0, "payment_method": "", "source_file": file.file_url, "source_file_name": file.name,
    "file_hash": hashlib.sha256(tag.encode()).hexdigest(), "received_at": frappe.utils.now(),
    "line_choices": json.dumps(chosen), "result": json.dumps(result, ensure_ascii=False)}}).insert(ignore_permissions=True).name
frappe.db.commit()
before = intake.unanswered(frappe.get_doc(intake.DOCTYPE, name))
# 出卡以后这一行认成那件已有物料（同 D-106 同批另一张建出了它）：单位题这时才有
chosen["lines"][0].update(product=product, new=False)
frappe.db.set_value(intake.DOCTYPE, name, "line_choices", json.dumps(chosen))
# 同样的另一张：出了单位题以后从卡片上取消（D-120）
def copy(mark):
    second = frappe.get_doc({{"doctype": "File", "file_name": f"{{mark}}-{{tag}}.png", "is_private": 1,
                             "content": base64.b64decode({PIXEL!r}) + (mark + tag).encode()}}).insert(ignore_permissions=True)
    row = frappe.copy_doc(frappe.get_doc(intake.DOCTYPE, name))
    row.update({{"source_file": second.file_url, "source_file_name": second.name, "file_hash": hashlib.sha256((mark + tag).encode()).hexdigest(),
                "line_choices": json.dumps(chosen), "result": json.dumps({{**result, "doc_no": mark + "-" + tag}}, ensure_ascii=False)}})
    return row.insert(ignore_permissions=True).name
other, asking, queued = copy("D120"), copy("D124A"), copy("D124B")  # 后两张：答着一张时点另一张的「保存」（D-124）
frappe.db.commit()
print(json.dumps({{"other": other, "asking": asking, "queued": queued, "company": company, "path": path, "backup": backup, "tag": tag, "product": product, "intake": name, "uid": uid,
                  "before": before}}, ensure_ascii=False, default=str))
""")


def steps(params, camera_code=None):
    return []


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from unittest import mock
from pearnly_core import line_session
from pearnly_erp_portal.integrations import handlers, intake, line_flow, line_out, line_questions
frappe.set_user({USER!r})
name, other, uid = {params['intake']!r}, {params['other']!r}, {params['uid']!r}
asking, queued = {params['asking']!r}, {params['queued']!r}
sent = []
capture = lambda *args, **kwargs: sent.append([m for m in (args[1] if len(args) > 1 else kwargs.get("messages") or []) if isinstance(m, dict)]) or True
out = {{}}
setattr(frappe.local, line_out.USER, uid)
with mock.patch("pearnly_core.line.reply", side_effect=lambda token, messages: capture(token, messages)), \\
        mock.patch("pearnly_core.line.reply_or_push", side_effect=lambda to, messages, token="", **kw: capture(to, messages)), \\
        mock.patch("pearnly_core.line.push", side_effect=lambda to, messages, **kw: capture(to, messages)):
    texts = lambda: [m.get("text") or m.get("altText") or m.get("type") for m in (sent[-1] if sent else [])]
    handlers._save_card(other, "flow-token-a")
    frappe.db.commit()
    dead = [item["action"] for item in ((sent[-1] if sent else [{{}}])[-1].get("quickReply") or {{}}).get("items") or ()]
    out["other_asked"] = [o.get("label") for o in dead]
    handlers._save_card(other, "flow-token-b", intake.cancel_card)
    frappe.db.commit()
    out["cancelled"] = {{"status": frappe.db.get_value(intake.DOCTYPE, other, "status"), "said": texts(),
                        "question": line_questions.open_question(uid)}}
    line_questions.answer(uid, {USER!r}, next((o["data"] for o in dead if o.get("label") == "กล่อง"), "a=precheck&b=x"), "flow-token-c")
    frappe.db.commit()
    out["old_button"] = {{"said": texts(), "buttons": bool(sent and sent[-1] and sent[-1][-1].get("quickReply"))}}
    buttons = lambda: [item["action"] for item in ((sent[-1] if sent and sent[-1] else [{{}}])[-1].get("quickReply") or {{}}).get("items") or ()]
    cancel = lambda: next((o["data"] for o in reversed(buttons()) if o.get("type") == "postback"), "a=precheck&b=x")  # 题上最后一个按钮是「取消」
    handlers._save_card(asking, "flow-token-d")
    frappe.db.commit()
    held = [o.get("label") for o in buttons()]
    handlers._save_card(queued, "flow-token-e")
    frappe.db.commit()
    out["queue"] = {{"asked": held, "said": texts(), "same_buttons": [o.get("label") for o in buttons()] == held, "ref": line_flow.choices(uid).get("intake_wait")}}
    line_questions.answer(uid, {USER!r}, cancel(), "flow-token-f")
    frappe.db.commit()
    out["queue"].update(then=texts(), next_buttons=[o.get("label") for o in buttons()], first=frappe.db.get_value(intake.DOCTYPE, asking, "status"),
                        second=frappe.db.get_value(intake.DOCTYPE, queued, "status"))
    line_questions.answer(uid, {USER!r}, cancel(), "flow-token-g")
    frappe.db.commit()
    out["queue"].update(end=frappe.db.get_value(intake.DOCTYPE, queued, "status"), left=line_questions.open_question(uid))
    handlers._save_card(name, "flow-token-1")
    frappe.db.commit()
    first = (sent[-1] if sent else [{{}}])[-1]
    options = [item["action"] for item in (first.get("quickReply") or {{}}).get("items") or ()]
    out["first"] = {{"text": first.get("text") or "", "options": [o.get("label") for o in options],
                    "edit": any(o.get("type") == "uri" for o in options)}}
    out["status_after_first"] = frappe.db.get_value(intake.DOCTYPE, name, "status")
    pick = next((o for o in options if o.get("label") == "กล่อง" and o.get("type") == "postback"), None)
    out["picked"] = bool(pick)
    if pick:
        line_questions.answer(uid, {USER!r}, pick["data"], "flow-token-2")
        frappe.db.commit()
    last = (sent[-1] if sent else [{{}}])
    out["last"] = [m.get("text") or m.get("altText") or m.get("type") for m in last]
row = frappe.db.get_value(intake.DOCTYPE, name, ["status", "purchase"], as_dict=True) or {{}}
out["status"], out["purchase"] = row.get("status"), row.get("purchase")
out["unit"] = frappe.db.get_value("Purchase Line", {{"parent": row.get("purchase")}}, "unit") if row.get("purchase") else None
out["session_keys"] = sorted(line_flow.choices(uid).keys())
print(json.dumps(out, ensure_ascii=False, default=str))
""")
    first = got.get("first") or {}
    return [
        {"case": "准备：出卡时还没有单位题（行是新建）", "seen": params.get("before"), "ok": not any(
            row.get("kind") == "unit" for row in params.get("before") or [])},
        {"case": "另一张出了单位题、从卡片上取消：票作废，题跟着没了", "seen": got.get("cancelled"),
         "ok": "กล่อง" in (got.get("other_asked") or []) and (got.get("cancelled") or {}).get("status") == "cancelled"
         and len(got["cancelled"]["said"]) == 1 and not got["cancelled"]["question"]},
        {"case": "再点那道题的旧按钮：只回一句已失效，不再带出同一题", "seen": got.get("old_button"),
         "ok": len((got.get("old_button") or {}).get("said") or []) == 1 and not got["old_button"]["buttons"]},
        {"case": "正在答一张的题时点另一张的保存：回「排队中」、按钮还是在问的那道题的", "seen": got.get("queue"),
         "ok": "กล่อง" in ((got.get("queue") or {}).get("asked") or []) and len(got["queue"]["said"]) == 1 and got["queue"]["same_buttons"]
         and got["queue"]["ref"] == [params["queued"]]},
        {"case": "在问的那张取消后接着问排着的这张；这张再取消就都没了", "seen": got.get("queue"),
         "ok": len((got.get("queue") or {}).get("then") or []) == 2 and "กล่อง" in got["queue"]["next_buttons"] and got["queue"]["first"] == "cancelled"
         and got["queue"]["second"] == "ready" and got["queue"]["end"] == "cancelled" and not got["queue"]["left"]},
        {"case": "点保存：回的是那道单位题（有「กล่อง」可点），不是「单位 · 品名」+【编辑】；这时不入账", "seen": got,
         "ok": "กล่อง" in (first.get("options") or []) and not first.get("edit") and got.get("status_after_first") == "ready"},
        {"case": "点「กล่อง」：照常保存，收单记录已提交成采购单，这一行记 กล่อง", "seen": got,
         "ok": got.get("picked") is True and got.get("status") == "confirmed" and bool(got.get("purchase")) and got.get("unit") == "กล่อง"},
        {"case": "会话里不留「问完要保存」的记号", "seen": got.get("session_keys"),
         "ok": "intake_save_after" not in (got.get("session_keys") or []) and "intake_saving" not in (got.get("session_keys") or [])},
    ]


def cleanup(lab, manifest, params):
    made = lab.python(manifest["site"], f"""
print(json.dumps({{"purchase": frappe.db.get_value("ERP LINE Intake", {params.get("intake") or ""!r}, "purchase") if {params.get("intake") or ""!r} else None}}))
""")
    if made.get("purchase"):
        void_documents(lab, manifest["site"], [made["purchase"]], "Purchase Document")
    lab.python(manifest["site"], f"""
import os
from pearnly_core import line_session
from pearnly_erp_portal.integrations import intake
frappe.set_user("Administrator")
path, backup = {params.get("path")!r}, {params.get("backup")!r}
if path and os.path.exists(path):
    os.remove(path)
if backup and os.path.exists(backup):
    os.replace(backup, path)
name = {params.get("intake") or ""!r}
if name and frappe.db.get_value(intake.DOCTYPE, name, "status") == intake.READY:
    frappe.delete_doc(intake.DOCTYPE, name, ignore_permissions=True, force=True)
for other in {[params[key] for key in ("other", "asking", "queued") if params.get(key)]!r}:
    if frappe.db.exists(intake.DOCTYPE, other):
        frappe.delete_doc(intake.DOCTYPE, other, ignore_permissions=True, force=True)
if {params.get("product") or ""!r}:
    frappe.db.set_value("ERP Product", {params.get("product") or ""!r}, "is_active", 0, update_modified=False)
    # 这张答的单位按「物料 × 票面单位」记在这家公司（`products.ticket_units`）：删掉，不留给同一站点的下一格
    for row in frappe.get_all("ERP Express Choice", filters={{"subject": ["like", "own|unit|" + {params.get("product") or ""!r} + "|%"]}}, pluck="name"):
        frappe.delete_doc("ERP Express Choice", row, ignore_permissions=True, force=True)
if {params.get("uid") or ""!r}:
    line_session.clear_session({params.get("uid") or ""!r})
frappe.db.commit()
print("{{}}")
""")
