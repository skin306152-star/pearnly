"""流程用例：ERP LINE 销售收单，票面买方税号在账套里有两个客户档（12-22 三星真机：答过客户，点「保存」又让人选；卡片上是「未付」，
「编辑」打开却勾着「已付款」；12-23 夜班：选了分店档，Express 写成了却报「核对不一致」）。

造数据（只用 new 数据集，公司接了 Express）：账套资料与网页客户档里同一税号各两个档（C-TW1 总店、C-TW2 分店，编造）；四张已识别的
收单（同 `erp_line_edit_several_supplier` 的造法），都选了「未付」：
- A（销售）：按出卡前同一份写账判定（`write_precheck`）答客户 = C-TW2，其余题照推荐 / 第一项答完；这时别的销售单先提交、占掉预排的
  单号；再点「保存」（`intake.save_card`）→ 直接入账、不再让人选；再准备写账（`push.send`）→ 任务里的客户码是 C-TW2，付款是未付。
- B（销售）：同样答完，留给页面打开。
- D（销售，CC 对话放进来的）：同一份判定答 C-TW1，CC 引导卡确定后的提交（`intake.submit_chat`）→ 任务里的客户码是 C-TW1。
- C（采购，对照）：供应商同税号两个档，答 S-TW2 后保存 → 任务里的供应商码是 S-TW2。
- E（销售）、F（采购）：有要进出库的物料、公司有几个仓、仓库还没定，像 LINE 那样一次只答一题、先答客户 / 供应商档（D-197，12-28 真机：
  回「请求无效」，同一题反复问）→ 每一题都记得下，接着问仓库，最后没有剩的题，选的档就是答的那个。
- G（销售完整税票，没读到客户，其余同 E）、H（同 G，但只有记账的行、不用问仓库）：先问的是这张票自己的客户，这时不出、也不认
  「散客记到哪个客户档」（答案按账套长期记住）。G 选真客户 → 记在这张票上，散客档没有被记下；H 点「散客」→ 账套里没有现金客户，不再问、
  什么都不记（用户 12-28 D-199）；I（同 H，账套里有两个现金客户）→ 题上直接列这两个，点一个就完：这张选的就是那个客户档，按账套记住。
1. 打开 B 的「编辑」：没勾「已付款」，客户栏已是 LINE 里选的那个档；改勾「已付款」时收款方式是现金、不是空的。
cleanup 还原账套资料、作废单、停用档、删答案。
"""
from __future__ import annotations

import base64
import json
import uuid

from erp_lib import JS, codes, void_documents

TITLE = "ERP LINE 销售收单：同税号两个客户档答过就能保存、写账用选的那个；「编辑」打开照卡片上的未付"
USER = "admin@erp.regression"
PIXEL = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
TAX = "0105561000071"  # 编造


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    company = manifest["company"]
    warehouse = next(w["name"] for w in manifest["warehouses"] if w.get("company") in (None, company))
    product = codes(manifest)["by_barcode"]["product"]
    return lab.python(manifest["site"], f"""
import base64, hashlib, os
from pearnly_core.cc_desktop import jobs
from pearnly_core.write_precheck import api as precheck_api, contracts as card
from pearnly_erp_portal.express import book_match, facts, precheck, push, target
from pearnly_erp_portal.integrations import intake
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.numbering import service as numbering
from pearnly_erp_portal.sales import entry as sales_entry
frappe.set_user({USER!r})
companies.set_active_company({company!r})
company = {company!r}
key = target.pick(push._company(company), frappe.utils.nowdate())["book"]["key"]
path = facts._path(key)
backup = path + ".flow-{tag}"
if os.path.exists(path):
    os.replace(path, backup)
twins = lambda prefix: [{{"code": prefix + "-TW1", "name": "Flow twin", "tax_id": {TAX!r}, "branch": "00000"}},
                        {{"code": prefix + "-TW2", "name": "Flow twin", "tax_id": {TAX!r}, "branch": "00002"}}]
facts.save(key, {{"version": 2, "customers": twins("C"), "suppliers": twins("S"), "departments": [], "products": [],
    "facts": {{"accounts": [{{"code": code, "name": code, "type": code[0]}} for code in (
                   "11-01-01-00", "11-02-01-00", "11-04-01-00", "41-01-00-00", "11-03-01-00", "21-04-01-00",
                   "51-03-00-00", "21-01-01-00", "11-06-01-00")],
              "mapping": {{"revenue_acc": "41-01-00-00", "ar_acc": "11-03-01-00", "vat_output_acc": "21-04-01-00",
                          "fallback_acc": "51-03-00-00", "ap_acc": "21-01-01-00", "vat_input_acc": "11-06-01-00"}},
              "catalog": {{"isacc_candidates": [], "fingerprint": {{"stock_master_count": 0}}}}}}}})
masters = []
for doctype, field, prefix in (("ERP Customer", "customer_name", "C"), ("ERP Supplier", "supplier_name", "S")):
    for number, branch_type, branch in ((1, "hq" if prefix == "C" else "head_office", None), (2, "branch", "00002")):
        extra = {{"party_type": "company"}} if doctype == "ERP Customer" else {{}}
        masters.append([doctype, frappe.get_doc({{"doctype": doctype, field: "Flow twin", "tax_id": {TAX!r}, "branch_type": branch_type,
            "branch_no": branch, "is_active": 1, "express_company": company, "express_code": prefix + "-TW" + str(number),
            **extra}}).insert(ignore_permissions=True).name])

def receive(which, direction, source="line", goods=None, nobody=False):
    content = base64.b64decode({base64.b64encode(PIXEL).decode()!r})
    file = frappe.get_doc({{"doctype": "File", "file_name": f"line-{{which}}-{tag}.png", "is_private": 1,
                            "content": content}}).insert(ignore_permissions=True)
    party = ({{"buyer_name": "Flow twin", "buyer_tax_id": {TAX!r}, "party_type": "company", "doc_kind": "receipt", "vat_rate": 7}}
             if direction == "sales" else {{"supplier_name": "Flow twin", "supplier_tax_id": {TAX!r}, "doc_kind": "purchase_invoice",
                                         "doc_no": "FLOW-LS-{tag}"}})
    result = {{"doc_date": frappe.utils.nowdate(), "has_vat": 1, "printed": {{"total": 32.1}}, **party, "lines": [
        {{"item_type": "service", "description": "Flow service {tag}", "qty": 1, "unit_price": 30, "vat_rate": 7}}]}}
    chosen = {{"warehouse": {warehouse!r}, "payment_decided": True,
              "lines": [{{"item_type": "service", "product": None, "new": False, "decided": True}}]}}
    if nobody:  # 完整税票，没读到客户
        result.update(buyer_name="", buyer_tax_id="", doc_kind="tax_invoice", document_type="tax_invoice")
    if goods:  # 有要进出库的物料、仓库没定
        result["lines"][0].update(item_type="goods", description=goods[1], unit=goods[2])
        chosen.update(warehouse=None, lines=[{{"item_type": "goods", "product": goods[0], "new": False, "decided": True}}])
    return frappe.get_doc({{"doctype": intake.DOCTYPE, "status": intake.READY, "direction": direction, "sent_by": {USER!r},
        "line_user_id": f"U-flow-{{which}}-{tag}", "language": "zh", "media_type": "image", "company": company, "party": "@doc", "source": source,
        "is_paid": 0, "payment_method": "", "source_file": file.file_url, "source_file_name": file.name,
        "file_hash": hashlib.sha256(f"{{which}}-{tag}".encode()).hexdigest(), "received_at": frappe.utils.now(),
        "line_choices": json.dumps(chosen), "result": json.dumps(result, ensure_ascii=False)}}).insert(ignore_permissions=True).name

def answer(name, wanted):
    # LINE 出卡前的题：同一份判定，一轮一轮答到没有题；对方那一题选 wanted，其余照推荐 / 第一项
    asked = []
    for _ in range(6):
        doc_id = precheck.INTAKE_PREFIX + ":" + name
        found = intake.judged(frappe.get_doc(intake.DOCTYPE, name))
        items = card.items_of(found)
        waiting = intake.unanswered(frappe.get_doc(intake.DOCTYPE, name), found)
        if not waiting:
            break
        answers = []
        for item in items:
            asked.append([item["kind"], item.get("subject")])
            value = wanted if item["kind"] == "party" else item.get("value") or (item.get("options") or [{{}}])[0].get("code") or ""
            answers.append({{"kind": item["kind"], "subject": item["subject"], "value": value, "label": item.get("label") or ""}})
        precheck.remember(company, {{doc_id: answers}})
        frappe.db.commit()
    return {{"asked": asked, "left": waiting, "state": found.get("state"), "not_writable": found.get("not_writable")}}

def one_by_one(name, wanted, then=""):
    # 同 LINE：一次只答一题，对方档在前
    doc_id, asked, error, left = precheck.INTAKE_PREFIX + ":" + name, [], "", True
    noted = lambda: {{row.name: row.value for row in frappe.get_all(precheck.choices.CHOICE, filters={{"company": company, "kind": "party"}}, fields=["name", "value"])}}
    before = noted()
    first = ""
    for _ in range(12):
        found = intake.judged(frappe.get_doc(intake.DOCTYPE, name))
        left = bool(intake.unanswered(frappe.get_doc(intake.DOCTYPE, name), found))
        items = [row for row in card.items_of(found) if not (row.get("value") and row.get("source") in ("answered", "remembered"))]
        if not left or not items:
            break
        item = next((row for row in items if row["kind"] == "party"), items[0])
        first = first or (item["subject"] if item["kind"] == "party" else "")
        rest = {{"asked_with": sorted({{row["kind"] for row in items}})}} if item["kind"] == "party" else {{}}
        asked.append({{"kind": item["kind"], **rest}})
        value = (then if then and item["subject"].startswith("sales|walkin|") else wanted) if item["kind"] == "party" else item.get("value") or (item.get("options") or [{{}}])[0].get("code") or ""
        try:
            precheck.remember(company, {{doc_id: [{{"kind": item["kind"], "subject": item["subject"], "value": value, "label": item.get("label") or ""}}]}})
            frappe.db.commit()
        except Exception as wrong:
            frappe.db.rollback()
            frappe.clear_messages()
            error = f"{{item['kind']}}: {{type(wrong).__name__}}: {{wrong}}"[:300]
            break
    kept = [value for key, value in noted().items() if key not in before]  # 这几步新记下的对方答案（记在这张票自己的键上）
    return {{"asked": asked, "first": first, "error": error, "left": left, "kept": kept, "warehouse": (json.loads(frappe.db.get_value(intake.DOCTYPE, name, "line_choices") or "{{}}")).get("warehouse")}}

def job_of(doctype, name):
    push.send(doctype, name)
    frappe.db.commit()
    row = frappe.db.get_value(doctype, name, ["ledger_state", "ledger_reason", "ledger_job", "payment_status"], as_dict=True)
    payload = json.loads(frappe.db.get_value(jobs.JOB, row.ledger_job, "payload") or "{{}}") if row.ledger_job else {{}}
    side = payload.get("customer") or payload.get("supplier") or {{}}
    return {{**row, "code": side.get("code"), "branch": side.get("branch")}}

out, documents = {{}}, []
out["walk_in_before"] = [row.name for row in frappe.get_all(precheck.choices.CHOICE, filters={{"company": company, "subject": ["like", "sales|walkin|%"]}})]
a, b, c, d = receive("a", "sales"), receive("b", "sales"), receive("c", "purchase"), receive("d", "sales", intake.SOURCE_CC)
frappe.db.commit()
out["a_answers"], out["b_answers"], out["c_answers"] = answer(a, "C-TW2"), answer(b, "C-TW2"), answer(c, "S-TW2")
out["d_answers"] = answer(d, "C-TW1")
goods = [{product!r}, *frappe.db.get_value("ERP Product", {product!r}, ["product_name", "unit"])]
out["houses"] = frappe.db.count("ERP Warehouse", {{"company": company, "is_active": 1}})
e, f = receive("e", "sales", goods=goods), receive("f", "purchase", goods=goods)
frappe.db.commit()
out["e_answers"], out["f_answers"] = one_by_one(e, "C-TW2"), one_by_one(f, "S-TW2")
walk_in = f"sales|walkin|{{key}}"
def before_customer(name):
    # 自己的客户还没选：散客题不在卡上；拿它能选的编码硬答也不认、不记
    kinds = [row.get("subject") for row in card.items_of(intake.judged(frappe.get_doc(intake.DOCTYPE, name))) if row["kind"] == "party"]
    try:
        precheck.remember(company, {{precheck.INTAKE_PREFIX + ":" + name: [{{"kind": "party", "subject": walk_in, "value": "C-TW2", "label": ""}}]}})
        refused = False
    except frappe.ValidationError:
        refused = True
    frappe.db.rollback()
    frappe.clear_messages()
    return {{"party_asked": kinds, "refused": refused}}
g, h, j = receive("g", "sales", goods=goods, nobody=True), receive("h", "sales", nobody=True), receive("j", "sales", nobody=True)
frappe.db.commit()
out["g_before"], out["h_before"] = before_customer(g), before_customer(h)
out["g_answers"] = {{**one_by_one(g, masters[1][1]), "party": frappe.db.get_value(intake.DOCTYPE, g, "party"), "walk_in": precheck.choices.chosen(company, "party", walk_in, book_match.answer_key(company))}}
# 旧版电脑没报现销张数：拿不准有没有，问一次、按账套记住；验完把记下的删掉，不影响下一例
out["j_answers"] = {{**one_by_one(j, "@any", "C-TW1"), "party": frappe.db.get_value(intake.DOCTYPE, j, "party"), "walk_in": precheck.choices.chosen(company, "party", walk_in, book_match.answer_key(company))}}
for row in frappe.get_all(precheck.choices.CHOICE, filters={{"company": company, "subject": walk_in}}, pluck="name"):
    frappe.delete_doc(precheck.choices.CHOICE, row, force=True, ignore_permissions=True)
# 报了张数、一张都没有：这本账套确实没有现金客户
data = facts.load(key)
counted = [{{**row, "cash": 0}} for row in data["customers"]]
facts.save(key, {{**data, "customers": counted}})
frappe.db.commit()
out["h_answers"] = {{**one_by_one(h, "@any", "C-TW1"), "party": frappe.db.get_value(intake.DOCTYPE, h, "party"), "walk_in": precheck.choices.chosen(company, "party", walk_in, book_match.answer_key(company))}}
facts.save(key, {{**data, "customers": [*counted, {{"code": "K-1", "name": "ขายสด", "tax_id": "", "branch": ""}}, {{"code": "K-2", "name": "ลูกค้าเงินสด", "tax_id": "", "branch": ""}}]}})
i = receive("i", "sales", nobody=True)
frappe.db.commit()
offered = [[row["code"] for row in item.get("options") or []] for item in card.items_of(intake.judged(frappe.get_doc(intake.DOCTYPE, i))) if item["kind"] == "party"]
out["i_answers"] = {{**one_by_one(i, "@any:K-2"), "offered": offered, "party": frappe.db.get_value("ERP Customer", frappe.db.get_value(intake.DOCTYPE, i, "party"), "express_code"), "walk_in": precheck.choices.chosen(company, "party", walk_in, book_match.answer_key(company))}}
facts.save(key, data)
masters.extend(["ERP Customer", name] for name in frappe.get_all("ERP Customer", filters={{"express_company": company, "express_code": ["in", ["K-1", "K-2"]]}}, pluck="name"))
# 出卡之后、点「保存」之前，别的销售单先提交：预排的单号被占掉
expected = numbering.preview("sales", on=frappe.utils.nowdate())
other = sales_entry.post({{"company": company, "doc_kind": "receipt", "doc_date": frappe.utils.nowdate(), "buyer_name": "Flow other {tag}",
    "party_type": "person", "has_vat": 1, "vat_rate": 7, "is_paid": 0, "paid_amount": 0, "source": "web",
    "lines": [{{"item_type": "service", "description": "Flow other", "qty": 1, "unit_price": 10}}]}}, request_id="flow-other-{tag}")
documents.append(["ERP Sales Document", other["name"]])
out["number_taken"] = frappe.db.get_value("ERP Sales Document", other["name"], "system_no") == expected
for label, name, doctype, save in (("a", a, "ERP Sales Document", intake.save_card), ("c", c, "Purchase Document", intake.save_card),
                                   ("d", d, "ERP Sales Document", intake.submit_chat)):
    saved = save(name)
    frappe.db.commit()
    out[label + "_saved"] = {{key: saved.get(key) for key in ("name", "needed")}}
    if saved.get("name"):
        documents.append([doctype, saved["name"]])
        out[label + "_job"] = job_of(doctype, saved["name"])
print(json.dumps({{"intakes": [a, b, c, d, e, f, g, h, i], "open": b, "customer": masters[1][1], "masters": masters, "documents": documents, "company": company,
                  "path": path, "backup": backup, **out}}, default=str))
""")


def cleanup(lab, manifest, params):
    for doctype in ("ERP Sales Document", "Purchase Document"):
        void_documents(lab, manifest["site"], [name for kind, name in params.get("documents") or [] if kind == doctype], doctype)
    lab.python(manifest["site"], f"""
import os
from pearnly_erp_portal.express import book_match, choices
from pearnly_erp_portal.integrations import intake
frappe.set_user({USER!r})
path, backup = {params.get("path")!r}, {params.get("backup")!r}
if backup and os.path.exists(backup):
    os.replace(backup, path)
for name in {params.get("intakes") or []!r}:
    if frappe.db.exists(intake.DOCTYPE, name) and frappe.db.get_value(intake.DOCTYPE, name, "status") == intake.READY:
        frappe.delete_doc(intake.DOCTYPE, name, ignore_permissions=True, force=True)
for row in frappe.get_all(choices.CHOICE, filters={{"company": {params.get("company")!r}}}, fields=["name", "subject"]):
    if {TAX!r} in (row.subject or "") or (row.subject or "").startswith("sales|walkin|") and row.name not in {params.get("walk_in_before") or []!r}:
        frappe.delete_doc(choices.CHOICE, row.name, ignore_permissions=True, force=True)
for doctype, name in {params.get("masters") or []!r}:
    if frappe.db.exists(doctype, name):
        frappe.db.set_value(doctype, name, "is_active", 0, update_modified=False)
frappe.db.commit()
print("{{}}")
""")


def steps(params, camera_code=None):
    capture = ("window.__fgs=window.__fgs||[];if(!frappe.ui.FieldGroup.prototype.__cap){const o=frappe.ui.FieldGroup.prototype.make;"
               "frappe.ui.FieldGroup.prototype.make=function(){window.__fgs.push(this);return o.apply(this,arguments)};"
               "frappe.ui.FieldGroup.prototype.__cap=1;}")
    return [{"name": "编辑打开", "shot": True, "file": "1-unpaid", "js": JS + capture + f"""
frappe.set_route('pearnly-sales', 'line', {json.dumps(params['open'])});
const form=await until(()=>(window.__fgs||[]).find(f=>f.fields_dict&&f.fields_dict.is_paid&&f.wrapper
  &&(f.wrapper.jquery?f.wrapper[0]:f.wrapper).isConnected), 30000);
if(!form) return {{error: 'no form'}};
await idle(); await sleep(1500);
const seen={{paid: Number(form.get_value('is_paid')||0), customer: form.get_value('customer')||'', name: form.get_value('buyer_name')||'',
  date_shown: form.fields_dict.payment_date.$wrapper.is(':visible')}};
await form.set_value('is_paid', 1); await sleep(300);
return {{...seen, method_when_ticked: form.get_value('payment_method')||''}};"""}]


def judge(params, results, camera_code=None):
    shown = next((r.get("value") or {} for r in results if r.get("step") == "编辑打开"), {})
    a, c = params.get("a_job") or {}, params.get("c_job") or {}
    asked = [kind for kind, _subject in (params.get("a_answers") or {}).get("asked") or []]
    return [
        {"case": "出卡前问了客户这一题、答完没有剩的题", "seen": params.get("a_answers"),
         "ok": asked.count("party") == 1 and not (params.get("a_answers") or {}).get("left")},
        {"case": "预排的单号被别的单占掉了", "seen": params.get("number_taken"), "ok": params.get("number_taken") is True},
        {"case": "A 点「保存」直接入账、不再让人选", "seen": params.get("a_saved"), "ok": bool((params.get("a_saved") or {}).get("name"))},
        {"case": "A 写账任务带选的客户、未付", "seen": a, "ok": a.get("code") == "C-TW2" and a.get("payment_status") == "unpaid"},
        # 电脑照所选的档写税表的分店、写完拿任务里的分店核：任务带票面的（没写当总部）就报「核对不一致」，用户以为没录（12-23 夜班真机）
        {"case": "写账任务里的分店是所选那个档的：A 分店档 00002、C（采购）00002、D 总部档 00000", "seen": [a, c, params.get("d_job")],
         "ok": [a.get("branch"), c.get("branch"), (params.get("d_job") or {}).get("branch")] == ["00002", "00002", "00000"]},
        {"case": "C（采购，对照）保存入账，写账任务带选的供应商", "seen": [params.get("c_saved"), c], "ok": c.get("code") == "S-TW2"},
        {"case": "D（CC 引导卡的提交）写账任务带选的客户、未付", "seen": [params.get("d_saved"), params.get("d_job")],
         "ok": (params.get("d_job") or {}).get("code") == "C-TW1" and (params.get("d_job") or {}).get("payment_status") == "unpaid"},
        *[{"case": f"{label}：几个仓、仓库没定，先答{side}也记得下，接着问仓库、答完没有剩的题（D-197）", "seen": [params.get("houses"), seen],
           "ok": (params.get("houses") or 0) > 1 and not seen.get("error") and not seen.get("left") and seen.get("kept") == [code] and bool(seen.get("warehouse"))
           and [row["kind"] for row in seen.get("asked") or []][:1] == ["party"] and "location" in (seen["asked"][0].get("asked_with") or [])}
          for label, side, code, seen in (("E 销售", "客户", "C-TW2", params.get("e_answers") or {}), ("F 采购", "供应商", "S-TW2", params.get("f_answers") or {}))],
        *[{"case": f"{label} 没读到客户：只问这张票自己的客户，散客记到哪个档不出、硬答也不认", "seen": seen,
           "ok": len(seen.get("party_asked") or []) == 1 and seen["party_asked"][0].endswith(":customer") and seen.get("refused") is True}
          for label, seen in (("G（仓库没定）", params.get("g_before") or {}), ("H（不用问仓库）", params.get("h_before") or {}))],
        {"case": "G 选真客户：记在这张票上，没有记成散客档", "seen": params.get("g_answers"),
         "ok": not (params.get("g_answers") or {"error": 1}).get("error") and not params["g_answers"].get("left")
         and params["g_answers"].get("party") == params.get("customer") and params["g_answers"].get("walk_in") == ""},
        {"case": "J 点「散客」：旧版没报现销张数、拿不准，只再问一次记到哪个档，按账套记住", "seen": params.get("j_answers"),
         "ok": not (params.get("j_answers") or {"error": 1}).get("error") and not params["j_answers"].get("left") and params["j_answers"].get("party") == "@any"
         and params["j_answers"].get("walk_in") == "C-TW1" and [row["kind"] for row in params["j_answers"]["asked"]].count("party") == 2},
        {"case": "H 点「散客」：账套里确实没有现金客户，不再问第二题，也没有记下哪个档", "seen": params.get("h_answers"),
         "ok": not (params.get("h_answers") or {"error": 1}).get("error") and not params["h_answers"].get("left") and params["h_answers"].get("party") == "@any"
         and params["h_answers"].get("walk_in") == "" and [row["kind"] for row in params["h_answers"]["asked"]].count("party") == 1},
        {"case": "I 账套里有两个现金客户：直接列这两个，点一个就完、按账套记住", "seen": params.get("i_answers"),
         "ok": not (params.get("i_answers") or {"error": 1}).get("error") and not params["i_answers"].get("left") and params["i_answers"].get("party") == "K-2"
         and params["i_answers"].get("offered") == [["@any:K-1", "@any:K-2"]] and params["i_answers"].get("walk_in") == "K-2"
         and [row["kind"] for row in params["i_answers"]["asked"]].count("party") == 1},
        {"case": "B「编辑」打开：没勾已付款、不出收款日期", "seen": shown, "ok": shown.get("paid") == 0 and shown.get("date_shown") is False},
        {"case": "B 客户栏已是 LINE 里选的档", "seen": shown, "ok": shown.get("customer") == params.get("customer")},
        {"case": "B 改勾已付款：收款方式是现金", "seen": shown, "ok": shown.get("method_when_ticked") == "cash"},
    ]


def verify(lab, manifest, params, camera_code=None):
    return []  # 入账与写账任务在 prepare 里做、judge 里核；页面只打开不提交
