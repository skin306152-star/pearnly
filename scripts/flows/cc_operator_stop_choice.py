"""流程用例：代录 / 直写被电脑拦下后有路可走（11-16 真机 H5）。

H5：ERP 网页建采购单（新物料）交代录，CC 桌面版按账套里用得最多的存货科目组（ST01 = 办公设备）建档、被自己的判据拦下，回
``STOCK_ACC_GROUP_UNFIT``；对话里那张卡只有「重试」、不说为什么，用户无路可走。修法两段，这条流程各核一遍：

- S1 开始前就问：账套里已有库存品、这张单要新建库存品、合格的存货科目组两个以上、没选过 → 开始前确认卡片问一次「挂哪个组」
  （推荐挂得最多的合格组），记住后再准备，载荷带上选的组（`stock_acc_group.new_item_group`：证明不了挂得最多的组合格才问）。
- S2 拦下后有选项：电脑写的时候以「要人选一次」的码拦下（这里用 ``SUPPLIER_DUP_SUSPECTED``：同税号两个供应商档，只有电脑读到）
  → 开始前确认卡片 / 代录中途那张卡列出那一项与单据页同一份选项（`api.blocked_needed`），代录卡片带上产品那一句原因
  （`products.reason_text`）；页面打开代录会话，那张卡是提问卡（有选项），不再只有「重试」。

实验栈没有真电脑读账套：站点里临时放一份账套资料（`express.facts`，同 `erp_express_new_item`），cleanup 原样还原；建的单作废、
没写的写账件撤掉、记住的选择删掉。只用 new 数据集（接了 Express）。
"""
from __future__ import annotations

import uuid

from cc_lib import JS
from erp_lib import void_documents

TITLE = "代录 / 直写被电脑拦下后有路可走：开始前问存货科目组（进货、销售）、拦下的码出原因与选项卡、选了带上再交"
READY = "document.readyState === 'complete' && !!document.querySelector('[data-mode=\"operator\"]')"
USER = "admin@erp.regression"
SUPPLIER_TAX = "0105561116001"  # 校验位正确（ERP 建供应商要核）


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    company = manifest["company"]
    warehouse = manifest["warehouses"][0]["name"]
    lab.keep_fields(manifest["site"], "ERP Company", company, ["express_sync_state"])
    return {**lab.python(manifest["site"], f"""
import os
import time
from pearnly_core.assistant import sessions
from pearnly_core.cc_desktop import jobs
from pearnly_core.express_operator import feed, tasks
from pearnly_erp_portal.express import book_match, choices, conversation, facts, operator, precheck, push, target
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.products import service as products
from pearnly_erp_portal.purchasing import entry, suppliers
from pearnly_erp_portal.sales import entry as sales_entry

frappe.set_user({USER!r})
company = {company!r}
companies.set_active_company(company)
key = target.pick(push._company(company), frappe.utils.nowdate())["book"]["key"]
path = facts._path(key)
backup = path + ".flow-{tag}"
if os.path.exists(path):
    os.replace(path, backup)
# 这份账套：供应商同税号只有一个（服务端按税号认得准，开始前不问）——电脑写时另在 Express 里认出一个名字相近、没填税号的旧档，
# 以「疑似重复」拦下（服务端判不出的那种停法，同 H5 的存货科目组）；存货科目组两个合格（DM 在用 4 件、P002 在用 1 件）、
# 一个不合格（ST01 办公设备）。心跳报的库存品总数 ``total``（`stock_acc_group.new_item_group` 的判据）：合格组挂的件数（最多 4）
# 不多过其余的件数就证明不了「挂得最多的是合格组」，开始前问组；多过就照旧交电脑、不问
def book(total):
    facts.save(key, {{"version": 2, "customers": [], "departments": [],
                     # 存货表读到了（一件无关的库存品）：新物料按品名认不到，开始前问「新建 / 对应已有」
                     "products": [{{"code": "OTHER-{tag}", "name": "สินค้าอื่น {tag}", "kind": "stock"}}],
                     "suppliers": [{{"code": "SUP-A-{tag}", "name": "ผู้ขาย H5 {tag}", "tax_id": {SUPPLIER_TAX!r}, "branch": "00000"}},
                                   {{"code": "SUP-B-{tag}", "name": "ผู้ขาย H5 {tag} (เก่า)", "tax_id": "", "branch": ""}}],
                     # 科目表与默认科目对照（同 ERP 单测的一套）：采购单要采购 / 进项税 / 应付科目才准备得出来
                     "facts": {{"accounts": [{{"code": code, "name": code, "type": code[0]}} for code in (
                                   "11-01-01-00", "11-02-01-00", "11-04-01-00", "11-04-02-00", "52-08-00-00", "41-01-00-00",
                                   "11-03-01-00", "21-04-01-00", "51-03-00-00", "21-01-01-00", "11-06-01-00")],
                               "mapping": {{"revenue_acc": "41-01-00-00", "ar_acc": "11-03-01-00", "vat_output_acc": "21-04-01-00",
                                           "fallback_acc": "51-03-00-00", "ap_acc": "21-01-01-00", "vat_input_acc": "11-06-01-00"}},
                               "catalog": {{"isacc_candidates": [
                                   {{"code": "DM", "desc": "วัตถุดิบ", "inv_acc": "11-04-01-00", "fit": True, "used_by": 4}},
                                   {{"code": "P002", "desc": "สินค้า", "inv_acc": "11-04-02-00", "fit": True, "used_by": 1}},
                                   {{"code": "ST01", "desc": "อุปกรณ์สำนักงาน", "inv_acc": "14-01-03-00", "fit": False, "used_by": 2}}],
                                          "fingerprint": {{"stock_master_count": total}}}}}}}})

book(9)  # 合格组 5 件、其余 4 件：最多的 DM 4 件不多过其余 4 件 → 证明不了
supplier = suppliers.create_supplier(supplier_name="ผู้ขาย H5 {tag}", tax_id={SUPPLIER_TAX!r})["name"]
product = products.create_product(product_name="D1116 H5 Item {tag}", unit="ชิ้น", unit_price=500, default_cost=500)["name"]
frappe.db.commit()
with conversation.operator_handing_in():  # 提交时不排后台直写，同 cc_operator_round
    doc = entry.post({{"company": company, "supplier": supplier, "doc_date": frappe.utils.nowdate(), "currency": "THB", "fx_rate": 1,
                  "has_vat": 1, "price_mode": "exclusive", "doc_kind": "purchase_invoice", "update_stock": 1,
                  "doc_no": "H5-{tag}", "warehouse": {warehouse!r},
                  "lines": [{{"product": product, "item_type": "goods", "description": "D1116 H5 Item {tag}", "qty": 3,
                             "unit": "ชิ้น", "unit_price": 500, "vat_rate": 7, "warehouse": {warehouse!r}, "location": ""}}]}},
                 request_id="flow-h5-{tag}")
frappe.db.commit()
name = doc["name"]
out = {{"doc": name, "company": company, "book": key, "backup": backup, "path": path, "product": product}}

def kinds(found):
    return [(item["kind"], item.get("value") or "", [o.get("code") for o in item.get("options") or []]) for item in found["items"]]

# S1：新物料先答「新建」（H5 当时选的），再判 → 问存货科目组、预选在用最多的 DM；选 P002 后再准备，载荷带 P002
first = precheck.collect_document(push.PURCHASE, name)
out["s1_first"] = kinds(first)
for item in first["items"]:
    if item["kind"] == "item":
        choices.remember(company, "item", item["subject"], "__new__", book=book_match.answer_key(company))
        out["item_subject"] = item["subject"]
frappe.db.commit()
# 新规则另一档：总数 6（其余只 1 件），能证明挂得最多的 DM 合格 → 不问组、载荷不带组（电脑照众数抄）；再换回 9 件
book(6)
proven = precheck.collect_document(push.PURCHASE, name)
out["s1_proven"] = {{"items": kinds(proven), "group": (proven["result"].get("payload") or {{}}).get("stock_acccod"),
                    "hold": str(proven["result"].get("hold") or "")[:300]}}
book(9)
second = precheck.collect_document(push.PURCHASE, name)
out["s1_group"] = kinds(second)
out["s1_second_hold"] = str(second["result"].get("hold") or ("payload" if second["result"].get("payload") else second["result"]))[:300]
group = next((item for item in second["items"] if item["kind"] == choices.STOCK_GROUP), None)
if group:
    choices.remember(company, choices.STOCK_GROUP, group["subject"], "P002", book=book_match.answer_key(company))
    out["group_subject"] = group["subject"]
frappe.db.commit()
ready = precheck.collect_document(push.PURCHASE, name)
out["s1_payload_group"] = (ready["result"].get("payload") or {{}}).get("stock_acccod")
out["s1_ready_hold"] = str(ready["result"].get("hold") or "")[:300]

# S1 销售变体（12-01 真机：LINE 销售「全部新建并出库」开始前不问组、保存约 28 秒后电脑才停）：同一本账套先把进货记住的组删掉
# （按账套记，不删就测不到「没选过」），销售单的新物料答「新建」后同样开始前问组；选 DM 后载荷带 DM；第二张同物料的销售单不再问
def forget_group():
    found = choices._name(company, choices.STOCK_GROUP, key, book_match.answer_key(company))
    if frappe.db.exists(choices.CHOICE, found):
        frappe.delete_doc(choices.CHOICE, found, ignore_permissions=True, force=True)
    frappe.db.commit()

forget_group()
sale_product = products.create_product(product_name="D1201 Sale Item {tag}", unit="ชิ้น", unit_price=500, default_cost=500)["name"]
frappe.db.commit()
def sale(no):
    made = sales_entry.post({{"company": company, "doc_date": frappe.utils.nowdate(), "has_vat": 1, "vat_rate": 7, "source": "manual",
                             "doc_kind": "receipt", "buyer_name": "flow sale {tag}", "warehouse": {warehouse!r}, "paid_amount": 1605,
                             "payment_method": "cash", "payment_date": frappe.utils.nowdate(),
                             "lines": [{{"product": sale_product, "item_type": "goods", "description": "D1201 Sale Item {tag}", "qty": 3,
                                        "unit": "ชิ้น", "unit_price": 500, "vat_rate": 7, "vat_applicable": 1, "warehouse": {warehouse!r}}}]}},
                            request_id="flow-h5-sale-{tag}-" + no)
    frappe.db.commit()
    return made["name"]

out["sales"] = [sale("1")]
found = precheck.collect_document(push.SALES, out["sales"][0])
out["sale_first"] = kinds(found)
for item in found["items"]:
    if item["kind"] == "item":
        choices.remember(company, "item", item["subject"], "__new__", book=book_match.answer_key(company))
        out["sale_item_subject"] = item["subject"]
frappe.db.commit()
found = precheck.collect_document(push.SALES, out["sales"][0])
out["sale_group"] = kinds(found)
out["sale_group_hold"] = str(found["result"].get("hold") or ("payload" if found["result"].get("payload") else found["result"]))[:300]
group = next((item for item in found["items"] if item["kind"] == choices.STOCK_GROUP), None)
if group:
    choices.remember(company, choices.STOCK_GROUP, group["subject"], "DM", book=book_match.answer_key(company))
    out["group_subject"] = group["subject"]
frappe.db.commit()
found = precheck.collect_document(push.SALES, out["sales"][0])
out["sale_payload"] = {{"group": (found["result"].get("payload") or {{}}).get("stock_acccod"),
                       "modes": [row.get("item_mode") for row in (found["result"].get("payload") or {{}}).get("items") or []],
                       "hold": str(found["result"].get("hold") or "")[:300]}}
out["sales"].append(sale("2"))
found = precheck.collect_document(push.SALES, out["sales"][1])
out["sale_second"] = {{"items": kinds(found), "group": (found["result"].get("payload") or {{}}).get("stock_acccod"),
                      "hold": str(found["result"].get("hold") or "")[:300]}}

# S2：交进写账队列，电脑以「同税号两个供应商档」拦下（同电脑回执：写账件转人工带码、单据记成停下）
# 代录交单都带任务号（写入计划 hand_in、重交、等电脑重试同样）：按任务会话的本对话账套准备；没任务号的代录交单在对话外按硬拦停下（主档认领 11-30）
made = sessions.create(project=company, period=frappe.utils.nowdate()[:7], mode="operator")
push.send(push.PURCHASE, name, operator={{"id": "flow-{tag}", "index": 1, "total": 1, "task": made["task"]}})  # 按代录交（H5 的路径）
frappe.db.commit()
job = frappe.db.get_value(push.PURCHASE, name, "ledger_job")
out["job"] = job
reason = "[SUPPLIER_DUP_SUSPECTED] a similar supplier without a tax id is in Express"
if job:
    frappe.db.set_value("Pearnly CC Job", job, {{"status": "manual", "reason": reason}}, update_modified=False)
    push.job_changed({{"source_doctype": push.PURCHASE, "source_name": name, "status": "manual", "job": job, "reason": reason}})
    frappe.db.commit()
blocked = precheck.collect_document(push.PURCHASE, name)
out["s2_items"] = kinds(blocked)
out["s2_ledger"] = frappe.db.get_value(push.PURCHASE, name, ["ledger_state", "ledger_reason", "ledger_job"], as_dict=True)
# 代录会话里这张停下的单：卡片带原因那一句；代录预检列出要选的那一项
frappe.db.set_value("Pearnly Assistant Session", {{"session_id": made["id"]}}, "title", "{tag} H5")
frappe.db.commit()
task = frappe.get_doc(tasks.DOCTYPE, made["task"], for_update=True)
now = frappe.utils.now_datetime().replace(microsecond=0)
task.title, task.status, task.started_at, task.finished_at = "{tag} H5", "attention", now, now
task.append("documents", {{"doc_id": "P:" + name, "ref": name, "party": "ผู้ขาย H5 {tag}", "doc_group": "purchase",
                           "state": "not_done", "reason": reason, "queued_at": now, "done_at": now}})
task.flags.ignore_permissions = True
task.save()
frappe.db.commit()
card = next((e for e in sessions.events(made["id"])["events"] if e.get("name") == feed.CHOOSE), None)
out["card_reason_text"] = ((card or {{}}).get("input") or {{}}).get("reason_text", "")
checked = operator.precheck(company, ["P:" + name])["documents"][0]
out["operator_items"] = [item["kind"] for item in (checked.get("precheck") or {{}}).get("items") or []]
out["session"], out["task"] = made["id"], made["task"]
from pearnly_core.express_operator import api as operator_api
try:  # 页面那张卡调的同一个共用接口（带任务号：按这段对话的账套准备）
    page = operator_api.precheck(company, ["P:" + name], made["task"])
    out["page_precheck"] = [{{k: d.get(k) for k in ("state", "reason", "needed")}} for d in page.get("documents") or []]
except Exception as error:  # noqa: BLE001
    out["page_precheck"] = repr(error)[:300]
print(json.dumps(out, default=str))
"""), "tag": tag}


def cleanup(lab, manifest, params):
    """账套资料原样还原、记住的选择删掉、建的单作废（没写的写账件随作废撤掉）、代录会话连任务删掉。成功、失败、超时都跑。"""
    lab.python(manifest["site"], f"""
import os
from pearnly_core.assistant import sessions
from pearnly_erp_portal.express import book_match, choices
frappe.set_user({USER!r})
path, backup = {params.get("path")!r}, {params.get("backup")!r}
if path and os.path.exists(path):
    os.remove(path)
if backup and os.path.exists(backup):
    os.replace(backup, path)
for kind, subject in (("item", {params.get("item_subject")!r}), ("item", {params.get("sale_item_subject")!r}),
                      (choices.STOCK_GROUP, {params.get("group_subject")!r})):
    if subject:
        found = choices._name({params.get("company")!r}, kind, subject, book_match.answer_key({params.get("company")!r}))
        if frappe.db.exists(choices.CHOICE, found):
            frappe.delete_doc(choices.CHOICE, found, ignore_permissions=True, force=True)
if {params.get("session")!r}:
    try:
        sessions.delete({params.get("session")!r})
    except Exception:
        pass
frappe.db.commit()
print("{{}}")
""")
    if params.get("doc"):
        void_documents(lab, manifest["site"], [params["doc"]])
    if params.get("sales"):
        void_documents(lab, manifest["site"], list(params["sales"]), doctype="ERP Sales Document")


def steps(params, camera_code=None):
    return [{"name": "打开代录会话", "js": JS +
             "const card=await until(()=>q('[data-slot=\"cc-askq-question\"]')||q('[data-slot=\"cc-op-choose\"]'),160); "
             # 卡片先画出来、预检回包到了才换成提问卡：等提问卡（最多约 30 秒），没等到就照当时的样子记
             "await until(()=>q('[data-slot=\"cc-askq-question\"]'),120); await sleep(500); "
             "return {card: !!card, question: q('[data-slot=\"cc-askq-question\"]')?.innerText.trim()||'', "
             "choices: qa('[data-slot=\"cc-askq-choice\"], .cc-askq-opt').map(e=>e.innerText.trim()).slice(0,10), "
             "retryOnly: !!q('[data-slot=\"cc-op-retry\"]') && !q('[data-slot=\"cc-askq-question\"]'), "
             "reason: q('[data-slot=\"cc-op-reason\"]')?.innerText.trim()||''};"}]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") for r in results if r.get("step") == "打开代录会话"), None) or {}
    return [{"case": "代录会话里停下的那张是提问卡（有可选项），不再只有「重试」",
             "seen": {**seen, "page_precheck": params.get("page_precheck")},
             "ok": bool(seen.get("card")) and bool(seen.get("question")) and not seen.get("retryOnly")}]


def verify(lab, manifest, params, camera_code=None):
    group = next((row for row in params.get("s1_group") or [] if row[0] == "stock_group"), None)
    return [
        {"case": "S1：新物料先问新建还是对应已有", "seen": params.get("s1_first"),
         "ok": any(row[0] == "item" for row in params.get("s1_first") or [])},
        {"case": "S1：心跳报的总数能证明挂得最多的组合格（`new_item_group`）→ 开始前不问组、载荷不带组，照旧交电脑",
         "seen": params.get("s1_proven"),
         "ok": bool(params.get("s1_proven")) and not any(row[0] == "stock_group" for row in params["s1_proven"]["items"])
               and not params["s1_proven"]["group"] and "stock_group" not in params["s1_proven"]["hold"]},
        {"case": "S1：证明不了挂得最多的组合格、两个合格组、没选过 → 开始前问挂哪个组，只列合格的，推荐挂得最多的 DM",
         "seen": {"group": group, "all": params.get("s1_group"), "hold": params.get("s1_second_hold")},
         "ok": bool(group) and group[1] == "DM" and sorted(group[2]) == ["DM", "P002"]},
        {"case": "S1：选了 P002 后再准备，载荷带 stock_acccod = P002（不再交给 CC 桌面版按众数选）",
         "seen": {"group": params.get("s1_payload_group"), "hold": params.get("s1_ready_hold")},
         "ok": params.get("s1_payload_group") == "P002"},
        {"case": "S1 销售：销售单的新物料先问新建还是对应已有（LINE「全部新建并出库」同一题）", "seen": params.get("sale_first"),
         "ok": any(row[0] == "item" for row in params.get("sale_first") or [])},
        {"case": "S1 销售：答「新建」后、没选过组 → 开始前问挂哪个组（12-01 以前销售不问、写账才停），只列合格的，推荐 DM",
         "seen": {"all": params.get("sale_group"), "hold": params.get("sale_group_hold")},
         "ok": any(row[0] == "stock_group" and row[1] == "DM" and sorted(row[2]) == ["DM", "P002"]
                   for row in params.get("sale_group") or [])},
        {"case": "S1 销售：选了 DM 后再准备，销售库存行（stock_sale）的载荷带 stock_acccod = DM", "seen": params.get("sale_payload"),
         "ok": (params.get("sale_payload") or {}).get("group") == "DM"
               and "stock_sale" in ((params.get("sale_payload") or {}).get("modes") or [])},
        {"case": "S1 销售：记住后第二张同物料的销售单不再问，直接带 DM", "seen": params.get("sale_second"),
         "ok": bool(params.get("sale_second")) and params["sale_second"]["group"] == "DM"
               and not any(row[0] == "stock_group" for row in params["sale_second"]["items"])},
        {"case": "S2：电脑以疑似重复拦下（服务端开始前判不出）→ 卡片列出选对方档那一项，选项有同税号的那个档",
         "seen": {"items": params.get("s2_items"), "job": params.get("job"), "ledger": params.get("s2_ledger")},
         "ok": any(row[0] == "party" and "SUP-A-" + params["tag"] in row[2] for row in params.get("s2_items") or [])},
        {"case": "S2：代录预检同样列出这一项（中途那张卡照它出题）", "seen": params.get("operator_items"),
         "ok": "party" in (params.get("operator_items") or [])},
        {"case": "S2：代录卡片带上产品那一句原因（不是空、不是原因码）", "seen": params.get("card_reason_text"),
         "ok": bool(params.get("card_reason_text")) and "SUPPLIER_DUP_SUSPECTED" not in params.get("card_reason_text", "")},
    ]
