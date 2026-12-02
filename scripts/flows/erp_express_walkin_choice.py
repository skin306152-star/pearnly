"""流程用例：提交前答过的「要人选一次」，提交后推送照用（12-02 真机 SI2569-000014）。

现象：LINE 销售 → 散客 → 票上新物料 → 开始前答「全部新建并出库」→ 保存后单子停在「要人选」（choice_needed:item），没排出写账件。
原因：提交前的判定（`push.form_document`）只看表单选的客户，散客没选 → 按名称记答案（``sales|name:<名称>|<物料>``）；提交时
`sales.entry._buyer` 按名称认到已有客户档（税号 13 位），推送按档的税号找（``sales|<税号>|<物料>``）→ 键不同、当没答过。
修法：提交前的判定按提交时同一个认法找「会挂上的档」（`sales.entry.submitted_customer`），与推送共用 `push.party_of`。

这一格照 LINE 保存同一条路走（表单入参 → `api.preflight` 带答案记住 → `sales.entry.post` 提交 → `push.send`），不经页面：
- 提交前问的物料题按客户档的税号归类（``sales|0000000000000|…``）；
- 提交后推送不再停在「要人选」，排出写账件。

实验栈没有真电脑读账套：站点里临时放一份账套资料（`express.facts`，同 `erp_express_new_item`），cleanup 原样还原；建的单作废、
没写的写账件撤掉、记住的选择删掉、建的客户档停用。只用 new 数据集（接了 Express）。
"""
from __future__ import annotations

import uuid

from erp_lib import void_documents

TITLE = "散客按名称认到带税号的客户档：提交前答过的物料题，提交后推送照用、排出写账件（12-02 SI2569-000014）"
USER = "admin@erp.regression"
WALKIN_TAX = "0000000000000"  # Express 里「ลูกค้าทั่วไป」常见的写法（13 个 0）


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    company = manifest["company"]
    warehouse = manifest["warehouses"][0]["name"]
    lab.keep_fields(manifest["site"], "ERP Company", company, ["express_sync_state"])
    return lab.python(manifest["site"], f"""
import os
from pearnly_erp_portal.express import api, choices, facts, push, target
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
           "paid_amount": 64.2, "payment_method": "cash", "payment_date": frappe.utils.nowdate(),
           "lines": [{{"item_type": "goods", "description": "ของใหม่ 1202 {tag}", "qty": 3, "unit": "ชิ้น", "unit_price": 20,
                      "vat_applicable": 1, "warehouse": {warehouse!r}}}]}}
asked, answers = [], []
for _round in range(6):
    needed = api.preflight(push.SALES, json.dumps(payload), json.dumps(answers) if answers else None)["needed"]
    if not needed:
        break
    asked += [{{"kind": row["kind"], "subject": row["subject"]}} for row in needed]
    # 物料答「新建」（同 LINE「全部新建并出库」）；其余照推荐 / 第一个选项
    answers = [{{"kind": row["kind"], "subject": row["subject"],
                "value": "__new__" if row["kind"] == "item" else (row.get("current") or next(
                    (o.get("code") for o in row.get("options") or [] if o.get("code")), ""))}} for row in needed]
    out["remembered"] += [[row["kind"], row["subject"]] for row in answers]
out["asked"] = asked
out["left"] = needed
made = sales_entry.post(payload, request_id="flow-walkin-{tag}", allow_duplicate=True)
frappe.db.commit()
out["doc"] = made["name"]
out["linked_customer"] = frappe.db.get_value(push.SALES, made["name"], "customer")
push.send(push.SALES, made["name"])
row = frappe.db.get_value(push.SALES, made["name"], ["ledger_state", "ledger_reason", "ledger_job", "ledger_needed"], as_dict=True)
out["ledger"] = {{"state": row.ledger_state, "reason": row.ledger_reason, "job": row.ledger_job,
                 "needed": json.loads(row.ledger_needed or "[]")}}
print(json.dumps(out, default=str))
""")


def steps(params, camera_code=None):
    return []  # 全在站点里核（LINE 保存与网页提交前弹窗走同一个 `api.preflight`，页面由 erp.document.express 等流程覆盖）


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    asked = params.get("asked") or []
    items = [row for row in asked if row.get("kind") == "item"]
    ledger = params.get("ledger") or {}
    return [
        {"case": "the new item is asked before submit, filed under the customer master the submit links (its tax id)",
         "seen": items, "ok": bool(items) and all(row["subject"].startswith(f"sales|{WALKIN_TAX}|") for row in items)},
        {"case": "everything asked before submit is answered", "seen": params.get("left"), "ok": params.get("left") == []},
        {"case": "the submit links the walk-in sale to the customer master found by name",
         "seen": params.get("linked_customer"), "ok": params.get("linked_customer") == params.get("customer")},
        {"case": "after submit the push uses the answers: not held for a choice, a write job is queued", "seen": ledger,
         "ok": not str(ledger.get("reason") or "").startswith("choice_needed") and ledger.get("state") != "held"
         and bool(ledger.get("job"))},
    ]


def cleanup(lab, manifest, params):
    """账套资料原样还原、记住的选择删掉、客户档停用、建的单作废（没写的写账件随作废撤掉）。成功、失败、超时都跑。"""
    lab.python(manifest["site"], f"""
import os
from pearnly_erp_portal.express import choices
frappe.set_user({USER!r})
path, backup = {params.get("path")!r}, {params.get("backup")!r}
if path and os.path.exists(path):
    os.remove(path)
if backup and os.path.exists(backup):
    os.replace(backup, path)
for kind, subject in {params.get("remembered") or []!r}:
    found = choices._name({params.get("company")!r}, kind, subject)
    if frappe.db.exists(choices.CHOICE, found):
        frappe.delete_doc(choices.CHOICE, found, ignore_permissions=True, force=True)
if {params.get("customer")!r} and frappe.db.exists("ERP Customer", {params.get("customer")!r}):
    frappe.db.set_value("ERP Customer", {params.get("customer")!r}, "is_active", 0, update_modified=False)
frappe.db.commit()
print("{{}}")
""")
    if params.get("doc"):
        void_documents(lab, manifest["site"], [params["doc"]], doctype="ERP Sales Document")
