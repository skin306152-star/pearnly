"""流程用例：已付、写明转账的采购单，写进 Express 前问一次用账套自己的哪种付款方式，选过记住（12-24 D-56）。

实验栈没有真电脑读账套：站点里临时放一份带付款方式的账套资料（同 `erp_express_walkin_choice`），cleanup 原样还原。
1. 开一张转账付清的采购单，别的题照推荐先答掉；单据停在付款方式这一题；
2. 单据页点「Express」：选项只有账套里进出银行的两种（现金、延期支票不列），选一种、保存；
verify：按账套 × 采购 × 转账记住；再准备时载荷带这种方式与它的科目、版本 30；第二张转账付的单不再问；付现金的单不带。
"""
from __future__ import annotations

import uuid

from desk_list import ACTION, IDLE
from erp_lib import void_documents

TITLE = "ERP 转账付的采购单写进 Express：问一次账套的付款方式，选过记住"
USER = "purchase@erp.regression"


def prepare(lab, manifest):
    tag, company = uuid.uuid4().hex[:6], manifest["company"]
    lab.keep_fields(manifest["site"], "ERP Company", company, ["express_sync_state"])
    return lab.python(manifest["site"], f"""
import os
from pearnly_erp_portal.express import api, facts, push, target
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.purchasing import entry, suppliers
frappe.set_user({USER!r})
company, tag = {company!r}, {tag!r}
companies.set_active_company(company)
key = target.pick(push._company(company), frappe.utils.nowdate())["book"]["key"]
path = facts._path(key)
backup = path + ".flow-" + tag
if os.path.exists(path):
    os.replace(path, backup)
bank = lambda prefix, name, account: {{"prefix": prefix, "code": prefix, "name": name, "account": account, "account_class": "bank"}}
facts.save(key, {{"version": 2, "customers": [], "suppliers": [], "departments": [], "products": [],
    "payment_types": [{{"prefix": "CS", "code": "CS", "name": "เงินสด", "account": "11-01-01-00", "account_class": "cash"}},
                      {{"prefix": "QP", "code": "QP", "name": "เช็คจ่ายล่วงหน้า", "account": "21-02-01-00", "account_class": "other"}},
                      bank("TN", "โอน กรุงเทพ", "11-02-01-00"), bank("SA", "โอน กสิกร", "11-02-02-00")],
    "receipt_types": [bank("TR", "โอนเข้า", "11-02-01-00")], "cash_account": "11-01-01-00",
    "facts": {{"accounts": [{{"code": code, "name": code, "type": code[0]}} for code in (
                   "11-01-01-00", "11-02-01-00", "11-02-02-00", "11-03-01-00", "11-06-01-00", "21-01-01-00", "21-02-01-00", "21-04-01-00", "41-01-00-00", "51-03-00-00")],
               "mapping": {{"revenue_acc": "41-01-00-00", "ar_acc": "11-03-01-00", "vat_output_acc": "21-04-01-00",
                           "fallback_acc": "51-03-00-00", "ap_acc": "21-01-01-00", "vat_input_acc": "11-06-01-00"}},
               "catalog": {{"fingerprint": {{"stock_master_count": 0}}}}}}}})
supplier = suppliers.create_supplier(supplier_name="ผู้ขาย " + tag, tax_id="0105536092641", branch_type="head_office")["name"]
queue, push.queue = push.queue, lambda doctype, name: None  # 自己按步准备，不让后台先交
out = {{"company": company, "path": path, "backup": backup, "remembered": [], "docs": []}}

def purchase(number, method):
    name = entry.post({{"company": company, "supplier": supplier, "doc_date": frappe.utils.nowdate(), "currency": "THB", "fx_rate": 1, "has_vat": 1,
        "price_mode": "exclusive", "doc_kind": "purchase_invoice", "update_stock": 0, "is_paid": 1, "payment_method": method, "doc_no": tag + "-" + number,
        "lines": [{{"item_type": "service", "description": "ค่าบริการ", "qty": 1, "unit_price": 100, "vat_rate": 7}}]}}, request_id="flow-pay-" + tag + number)["name"]
    out["docs"].append(name)
    return name

try:
    first = purchase("1", "transfer")
    frappe.db.set_value(push.PURCHASE, first, {{"ledger_state": "queued", "ledger_reason": ""}}, update_modified=False)
    push.send(push.PURCHASE, first)
    for _round in range(6):
        needed = [row for row in api.document_express(push.PURCHASE, first)["needed"] if row["kind"] != "pay_method"]
        if not needed:
            break
        answers = [{{"kind": row["kind"], "subject": row["subject"], "value": row.get("current") or next((o["code"] for o in row.get("options") or [] if o.get("code")), "")}} for row in needed]
        out["remembered"] += [[row["kind"], row["subject"]] for row in answers]
        api.answer(push.PURCHASE, first, json.dumps(answers))
    out["second"], out["cash"] = purchase("2", "transfer"), purchase("3", "cash")
finally:
    push.queue = queue
frappe.db.commit()
view = api.document_express(push.PURCHASE, first)
out.update(doc=first, state=view["state"], reason=view["reason"], needed=[[row["kind"], row["subject"], row.get("current") or ""] for row in view["needed"]])
print(json.dumps(out, default=str))
""")


def cleanup(lab, manifest, params):
    """账套资料原样还原、记住的选择删掉、建的单作废。成功、失败、超时都跑。"""
    lab.python(manifest["site"], f"""
import os
from pearnly_erp_portal.express import book_match, choices
path, backup = {params.get("path")!r}, {params.get("backup")!r}
if path and os.path.exists(path):
    os.remove(path)
if backup and os.path.exists(backup):
    os.replace(backup, path)
for kind, subject in {[*(params.get("remembered") or []), *[row[:2] for row in params.get("needed") or []]]!r}:
    found = choices._name({params.get("company")!r}, kind, subject, book_match.answer_key({params.get("company")!r}))
    if frappe.db.exists(choices.CHOICE, found):
        frappe.delete_doc(choices.CHOICE, found, ignore_permissions=True, force=True)
frappe.db.commit()
print("{{}}")
""")
    void_documents(lab, manifest["site"], params.get("docs") or [])


def steps(params, camera_code=None):
    return [{"name": "选付款方式", "shot": True, "js": IDLE + ACTION + "await idle();"
             "for(let k=0;k<80&&!document.querySelector('.page-head .page-title');k++) await new Promise(r=>setTimeout(r,250)); await idle();"
             "await action('Express');"
             "for(let k=0;k<80&&!(window.cur_dialog&&cur_dialog.$wrapper.is(':visible'));k++) await new Promise(r=>setTimeout(r,250)); await idle();"
             "const d=cur_dialog, picks=Object.values(d?.fields_dict||{}).filter(x=>x.df.fieldname.startsWith('pick_')), f=picks[0];"
             "if(!f) return {text:(d?.$body.text()||'').replace(/\\s+/g,' ').trim().slice(0,300)};"
             "const options=(f.df.options||[]).filter(o=>o&&o.value).map(o=>({value:o.value,label:o.label})), value=f.get_value()||'';"
             "const text=(d.$body.text()||'').replace(/\\s+/g,' ').trim().slice(0,300), title=d.title;"
             "await f.set_value('SA'); await new Promise(r=>setTimeout(r,300)); d.get_primary_btn().click();"
             "await idle(); await new Promise(r=>setTimeout(r,500)); await idle();"
             "return {picks:picks.length, label:f.df.label, title, options, value, text};"}]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") for r in results if r.get("step") == "选付款方式"), None) or {}
    return [{"case": "单据只停在付款方式这一题，不预选", "seen": params.get("needed"),
             "ok": params.get("state") == "held" and [row[0] for row in params.get("needed") or []] == ["pay_method"]
             and str(params["needed"][0][1]).endswith("purchase|paid|transfer") and not params["needed"][0][2]},
            {"case": "弹窗一题，只列账套里进出银行的两种", "seen": seen,
             "ok": seen.get("picks") == 1 and [row["value"] for row in seen.get("options") or []] == ["TN", "SA"] and not seen.get("value")
             and all(row["label"] and row["label"] != row["value"] for row in seen["options"])}]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from pearnly_erp_portal.express import book_match, choices, push
frappe.set_user({USER!r})
kind, subject = {params['needed'][0][0]!r}, {params['needed'][0][1]!r}
def body(name):
    made = push.prepare_only(push.PURCHASE, name)
    payload = made.get("payload") or {{}}
    return {{"hold": made.get("hold"), "needed": made.get("needed"), "doctype": payload.get("doctype"), "version": payload.get("payload_version"), "pay_method": payload.get("pay_method")}}
print(json.dumps({{"kept": frappe.db.get_value(choices.CHOICE, choices._name({params['company']!r}, kind, subject, book_match.answer_key({params['company']!r})), "value"),
    "first": body({params['doc']!r}), "second": body({params['second']!r}), "cash": body({params['cash']!r})}}, default=str))
""")
    def right(row):
        way = row.get("pay_method") or {}
        return not row["hold"] and row["doctype"] == "HP" and row["version"] == 30 and (way.get("prefix"), way.get("account")) == ("SA", "11-02-02-00")
    return [{"case": "按账套 × 采购 × 转账记住", "saved": got["kept"], "ok": got["kept"] == "SA"},
            {"case": "再准备时带这种方式与它的科目，版本 30", "saved": got["first"], "ok": right(got["first"])},
            {"case": "第二张转账付的不再问", "saved": got["second"], "ok": right(got["second"])},
            {"case": "付现金的不带、版本不升", "saved": got["cash"], "ok": not got["cash"]["hold"] and not got["cash"]["pay_method"] and int(got["cash"]["version"] or 0) < 30}]
