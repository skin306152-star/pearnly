"""流程用例：提交前答过的「要人选一次」，提交后推送照用（12-02 真机 SI2569-000014）。

现象：LINE 销售 → 散客 → 票上新物料 → 开始前答「全部新建并出库」→ 保存后单子停在「要人选」（choice_needed:item），没排出写账件。
原因：提交前的判定（`push.form_document`）只看表单选的客户，散客没选 → 按名称记答案（``sales|name:<名称>|<物料>``）；提交时
`sales.entry._buyer` 按名称认到已有客户档（税号 13 位），推送按档的税号找（``sales|<税号>|<物料>``）→ 键不同、当没答过。
修法：提交前的判定按提交时同一个认法找「会挂上的档」（`sales.entry.submitted_customer`），与推送共用 `push.party_of`。

两个入口各走一遍（不经页面、不识别）：
- 网页表单：表单入参 → `api.preflight` 带答案记住 → `sales.entry.post` 提交 → `push.send`；
- LINE 收单：建一张已识别的散客销售收单记录（``@any``），照「全部新建并出库」定行与仓 → 按 LINE 出题同一份入参
  （`operator.intake_payload`）答题记住 → 卡片「保存」（`intake.save_card`）→ `push.send`。
两边都要：提交前问的物料题按客户档的税号归类（``sales|0000000000000|…``），提交后推送不停在「要人选」、排出写账件。
LINE 的散客名取官方号语言的「散客」（`intake._fallback_name`）：站点里已有同名的档就借用（税号 / 类型由 ``keep_fields`` 还原），
没有就建一个、cleanup 停用。

实验栈没有真电脑读账套：站点里临时放一份账套资料（`express.facts`，同 `erp_express_new_item`），cleanup 原样还原；建的单作废、
没写的写账件撤掉、记住的选择删掉、建的客户档停用。只用 new 数据集（接了 Express）。
"""
from __future__ import annotations

import base64
import uuid

from erp_lib import void_documents

TITLE = "散客按名称认到带税号的客户档：提交前答过的物料题，提交后推送照用、排出写账件（12-02 SI2569-000014）"
USER = "admin@erp.regression"
# 1×1 的 PNG：只当 LINE 收单这张票的原件，不识别
PIXEL = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
WALKIN_TAX = "0000000000000"  # Express 里「ลูกค้าทั่วไป」常见的写法（13 个 0）


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    company = manifest["company"]
    warehouse = manifest["warehouses"][0]["name"]
    lab.keep_fields(manifest["site"], "ERP Company", company, ["express_sync_state"])
    # LINE 散客的名字是固定的（官方号语言的「散客」）：已有同名档就借用、格结束还原税号与类型；没有就由下面建
    line_walkin = lab.python(manifest["site"], f"""
from pearnly_erp_portal.integrations import intake
frappe.set_user({USER!r})
name = intake._fallback_name("sales")
found = frappe.get_all("ERP Customer", filters={{"customer_name": name, "is_active": 1}}, pluck="name", limit_page_length=2)
print(json.dumps({{"name": name, "found": found}}))
""")
    borrowed = (line_walkin.get("found") or [None])[0]
    if borrowed:
        lab.keep_fields(manifest["site"], "ERP Customer", borrowed,
                        ["tax_id", "party_type", "branch_type", "branch_no", "express_company"])
    return lab.python(manifest["site"], f"""
import base64, hashlib, os
from pearnly_erp_portal.express import book_match, api, choices, facts, operator, push, target
from pearnly_erp_portal.integrations import intake, line_items
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.sales import entry as sales_entry

frappe.set_user({USER!r})
company = {company!r}
companies.set_active_company(company)
key = target.pick(push._company(company), frappe.utils.nowdate())["book"]["key"]
path = facts._path(key)
backup = path + ".flow-{tag}"
if os.path.exists(path):
    os.replace(path, backup)
# 这份账套：存货表读到了一件无关的库存品（新物料按品名认不到 → 问「新建 / 对应已有」）；合格的存货科目组只有 DM（自动带，不问）
facts.save(key, {{"version": 2, "customers": [], "suppliers": [], "departments": [],
                 "products": [{{"code": "OTHER-{tag}", "name": "สินค้าอื่น {tag}", "kind": "stock"}}],
                 "facts": {{"accounts": [{{"code": code, "name": code, "type": code[0]}} for code in (
                               "11-01-01-00", "11-02-01-00", "11-04-01-00", "41-01-00-00", "11-03-01-00", "21-04-01-00",
                               "51-03-00-00", "21-01-01-00", "11-06-01-00")],
                           "mapping": {{"revenue_acc": "41-01-00-00", "ar_acc": "11-03-01-00", "vat_output_acc": "21-04-01-00",
                                       "fallback_acc": "51-03-00-00", "ap_acc": "21-01-01-00", "vat_input_acc": "11-06-01-00"}},
                           "catalog": {{"isacc_candidates": [
                               {{"code": "DM", "desc": "วัตถุดิบ", "inv_acc": "11-04-01-00", "fit": True, "used_by": 1}}],
                                      "fingerprint": {{"stock_master_count": 1}}}}}}}})
# 散客的客户档：名称同票面、税号 13 个 0、归这家公司（Express 同步来的那种，提交时按名称认到它）
walkin = "ลูกค้าทั่วไป {tag}"
customer = frappe.get_doc({{"doctype": "ERP Customer", "customer_name": walkin, "party_type": "company",
                           "tax_id": {WALKIN_TAX!r}, "branch_type": "hq", "is_active": 1,
                           "express_company": company}}).insert(ignore_permissions=True).name
frappe.db.commit()
out = {{"company": company, "book": key, "backup": backup, "path": path, "customer": customer, "remembered": []}}
# LINE 保存交的入参（`intake.build_payload` 的样子）：没选客户、散客、已付现金、一行认不到的新物料要出库
payload = {{"company": company, "doc_date": frappe.utils.nowdate(), "has_vat": 1, "vat_rate": 7, "source": "line",
           "doc_kind": "receipt", "buyer_name": walkin, "party_type": "anonymous", "warehouse": {warehouse!r},
           "is_paid": 1, "paid_amount": 64.2, "payment_method": "cash", "payment_date": frappe.utils.nowdate(),
           "lines": [{{"item_type": "goods", "description": "ของใหม่ 1202 {tag}", "qty": 3, "unit": "ชิ้น", "unit_price": 20,
                      "vat_applicable": 1, "warehouse": {warehouse!r}}}]}}
def ask(source):
    answers, asked, needed = [], [], []
    for _round in range(6):
        needed = api.preflight(push.SALES, json.dumps(source()), json.dumps(answers) if answers else None)["needed"]
        if not needed:
            break
        asked += [{{"kind": row["kind"], "subject": row["subject"]}} for row in needed]
        # 物料答「新建」（同 LINE「全部新建并出库」）；其余照推荐 / 第一个选项
        answers = [{{"kind": row["kind"], "subject": row["subject"],
                    "value": "__new__" if row["kind"] == "item" else (row.get("current") or next(
                        (o.get("code") for o in row.get("options") or [] if o.get("code")), ""))}} for row in needed]
        out["remembered"] += [[row["kind"], row["subject"]] for row in answers]
    return asked, needed

def ledger(name):
    push.send(push.SALES, name)
    row = frappe.db.get_value(push.SALES, name, ["customer", "ledger_state", "ledger_reason", "ledger_job"], as_dict=True)
    return {{"customer": row.customer, "state": row.ledger_state, "reason": row.ledger_reason, "job": row.ledger_job}}

# ── 网页表单 ──
asked, left = ask(lambda: payload)
made = sales_entry.post(payload, request_id="flow-walkin-{tag}", allow_duplicate=True)
frappe.db.commit()
out["web"] = {{"asked": asked, "left": left, "doc": made["name"], **ledger(made["name"])}}

# ── LINE 收单：散客（@any）、已付现金、一行认不到的新物料，照「全部新建并出库」定行、选仓 ──
line_name = {line_walkin["name"]!r}
borrowed = {borrowed!r}
if borrowed:
    frappe.db.set_value("ERP Customer", borrowed, {{"tax_id": {WALKIN_TAX!r}, "party_type": "company", "branch_type": "hq",
                                                   "branch_no": None, "express_company": company}}, update_modified=False)
    out["line_customer"], out["line_borrowed"] = borrowed, True
else:
    out["line_customer"] = frappe.get_doc({{"doctype": "ERP Customer", "customer_name": line_name, "party_type": "company",
                                           "tax_id": {WALKIN_TAX!r}, "branch_type": "hq", "is_active": 1,
                                           "express_company": company}}).insert(ignore_permissions=True).name
pixel = base64.b64decode({base64.b64encode(PIXEL).decode()!r})
file = frappe.get_doc({{"doctype": "File", "file_name": "line-walkin-{tag}.png", "is_private": 1, "content": pixel}}).insert()
# 票面合计同识别结果（`recognition.checks.marks` 读 printed.total）：没有它写账前停在「票面合计缺失」，测不到这次的缺陷
result = {{"doc_kind": "receipt", "doc_date": frappe.utils.nowdate(), "has_vat": 1, "vat_rate": 7, "buyer_name": "x",
          "printed": {{"total": 105.93}},
          "lines": [{{"description": "ของใหม่ LINE {tag}", "qty": 1, "unit": "ชิ้น", "unit_price": 99}}]}}
card = frappe.get_doc({{"doctype": intake.DOCTYPE, "status": intake.READY, "direction": "sales", "sent_by": frappe.session.user,
                        "line_user_id": "U-flow-walkin-{tag}", "language": "th", "media_type": "image", "company": company,
                        "party": "@any", "is_paid": 1, "payment_method": "cash", "source_file": file.file_url,
                        "source_file_name": file.name, "file_hash": hashlib.sha256(pixel).hexdigest(),
                        "received_at": frappe.utils.now(), "result": json.dumps(result, ensure_ascii=False)}}).insert(ignore_permissions=True)
value = line_items.prepare(card, result)
for row in value["lines"]:
    if row and not row.get("decided"):
        row.update(item_type="goods", product=None, new=True, decided=True)
value["warehouse"] = {warehouse!r}
frappe.db.set_value(intake.DOCTYPE, card.name, "line_choices", json.dumps(value))
frappe.db.commit()
out["intake"] = card.name
asked, left = ask(lambda: operator.intake_payload(frappe.get_doc(intake.DOCTYPE, card.name)))
saved = intake.save_card(card.name)
frappe.db.commit()
line_doc = frappe.db.get_value(intake.DOCTYPE, card.name, "sales_document")
out["line"] = {{"asked": asked, "left": left, "saved": saved, "doc": line_doc, **(ledger(line_doc) if line_doc else {{}})}}
print(json.dumps(out, default=str))
""")


def steps(params, camera_code=None):
    return []  # 全在站点里核（LINE 保存与网页提交前弹窗走同一个 `api.preflight`，页面由 erp.document.express 等流程覆盖）


def judge(params, results, camera_code=None):
    return []


def _entry_cases(entry, label, customer):
    entry = entry or {}
    items = [row for row in entry.get("asked") or [] if row.get("kind") == "item"]
    return [
        {"case": f"{label}: the new item is asked before submit, filed under the customer master the submit links (its tax id)",
         "seen": items, "ok": bool(items) and all(row["subject"].startswith(f"sales|{WALKIN_TAX}|") for row in items)},
        {"case": f"{label}: everything asked before submit is answered", "seen": entry.get("left"), "ok": entry.get("left") == []},
        {"case": f"{label}: the submit links the walk-in sale to the customer master found by name",
         "seen": [entry.get("doc"), entry.get("customer")], "ok": bool(entry.get("doc")) and entry.get("customer") == customer},
        {"case": f"{label}: after submit the push uses the answers: not held for a choice, a write job is queued",
         "seen": {key: entry.get(key) for key in ("state", "reason", "job", "saved")},
         "ok": not str(entry.get("reason") or "").startswith("choice_needed") and entry.get("state") != "held"
         and bool(entry.get("job"))},
    ]


def verify(lab, manifest, params, camera_code=None):
    return (_entry_cases(params.get("web"), "web form", params.get("customer"))
            + _entry_cases(params.get("line"), "LINE intake", params.get("line_customer")))


def cleanup(lab, manifest, params):
    """账套资料原样还原、记住的选择删掉、客户档停用、建的单作废（没写的写账件随作废撤掉）。成功、失败、超时都跑。"""
    lab.python(manifest["site"], f"""
import os
from pearnly_erp_portal.express import book_match, choices
frappe.set_user({USER!r})
path, backup = {params.get("path")!r}, {params.get("backup")!r}
if path and os.path.exists(path):
    os.remove(path)
if backup and os.path.exists(backup):
    os.replace(backup, path)
for kind, subject in {params.get("remembered") or []!r}:
    found = choices._name({params.get("company")!r}, kind, subject, book_match.answer_key({params.get("company")!r}))
    if frappe.db.exists(choices.CHOICE, found):
        frappe.delete_doc(choices.CHOICE, found, ignore_permissions=True, force=True)
for made in {[name for name in (params.get("customer"), params.get("line_customer") if not params.get("line_borrowed") else None) if name]!r}:
    if frappe.db.exists("ERP Customer", made):
        frappe.db.set_value("ERP Customer", made, "is_active", 0, update_modified=False)
frappe.db.commit()
print("{{}}")
""")
    docs = [(params.get(entry) or {}).get("doc") for entry in ("web", "line")]
    void_documents(lab, manifest["site"], [doc for doc in docs if doc], doctype="ERP Sales Document")
