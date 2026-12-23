"""流程用例：「看全部记录」只放宽看谁的，不替代功能（12-24 审查：只有收银、又勾了它的人，从原生列表读得到全部采购单、销售单）。

一个只勾收银岗位 + 「看全部记录」、只授权一家公司的人登录后，在自己的浏览器会话里直接调原生入口（列表、资源接口、报表、导出、计数、
搜索框、取值、明细行、单张）：采购、销售一张都没有，收银小票与班次照看同事的。库里另核收单记录：限定了公司、勾了看全部的采购，
看得到本公司同事交的，看不到别家公司的（原生 User Permission）；勾了看全部的采购看不到
销售单。两名只看自己的采购各有一张对方名含同样两个词的单（同事的顺序对、本人的反着）：按这两个词搜，本人只搜到自己那张。
原生 File 列表（D-47）：上面每张单与每条收单记录各挂一个附件，每人只列得出自己看得到的那几张的。
"""
from __future__ import annotations

import json
import uuid

from erp_lib import void_documents

TITLE = "ERP 看全部记录：没有采购 / 销售功能的人从原生入口也看不到采购单、销售单"
USER, BUYER = "seeall@erp.regression", "seeallbuyer@erp.regression"
OWN, COLLEAGUE = "seeown@erp.regression", "seeowntwo@erp.regression"
TABLES = {"Purchase Document": "Purchase Line", "ERP Sales Document": "ERP Sales Document Line", "ERP Sale": "ERP Sale Line",
          "ERP Shift": "ERP Shift Balance"}
CLOSED = ("Purchase Document", "ERP Sales Document")


def prepare(lab, manifest):
    company, other = manifest["companies"][:2]
    tag = "flow-scope-" + uuid.uuid4().hex[:8]
    out = lab.python(manifest["site"], f"""
from pearnly_erp_portal.access import menu, rules
from pearnly_erp_portal.masters import company as companies
frappe.set_user("Administrator")
frappe.local.conf.throttle_user_limit = 5000  # 框架一小时只准建 60 个用户，全套连着跑时别撞上（只在这段脚本里放宽）
for email, keys in (({USER!r}, ("cashier", "pos-receipts", "pos-shifts")), ({BUYER!r}, ("purchase",)), ({OWN!r}, ("purchase",)),
                    ({COLLEAGUE!r}, ("purchase",))):
    if not frappe.db.exists("User", email):
        frappe.get_doc({{"doctype": "User", "email": email, "first_name": email.split("@")[0], "send_welcome_email": 0, "language": "zh",
                        "time_zone": "Asia/Bangkok", "roles": [{{"role": role}} for role in
                        ("Desk User", *([] if email in {(OWN, COLLEAGUE)!r} else [rules.ALL_RECORDS_ROLE]), *(menu.role(key) for key in keys))]}}).insert(ignore_permissions=True)
    if not frappe.db.exists("User Permission", {{"user": email, "allow": "ERP Company", "for_value": {company!r}}}):
        frappe.get_doc({{"doctype": "User Permission", "user": email, "allow": "ERP Company", "for_value": {company!r},
                        "apply_to_all_doctypes": 1}}).insert(ignore_permissions=True)
    frappe.set_user(email); companies.set_active_company({company!r}); frappe.set_user("Administrator")
intakes = {{}}
for key, place in (("mine", {company!r}), ("other", {other!r})):
    row = frappe.get_doc({{"doctype": "ERP LINE Intake", "source": "web", "status": "ready", "direction": "purchase", "note": {tag!r},
                          "sent_by": "admin@erp.regression", "company": place}}).insert(ignore_permissions=True)
    intakes[key] = row.name
tills = frappe.get_all("ERP POS Terminal", filters={{"company": {company!r}}}, pluck="name") or [""]  # bounded: 一家公司的收银台
there = {{table: frappe.get_all(table, limit_page_length=1, order_by="creation asc", pluck="name",
                               **({{"filters": {{"company": {company!r}}} if table in {CLOSED!r} else {{"terminal": ["in", tills]}}}})) for table in {tuple(TABLES)!r}}}
files = {{}}
for label, table, name in [*((table, table, found[0]) for table, found in there.items() if found), *(("intake " + key, "ERP LINE Intake", name) for key, name in intakes.items())]:
    row = frappe.get_doc({{"doctype": "File", "file_name": {tag!r} + ".txt", "is_private": 1, "content": {tag!r} + label}}).insert(ignore_permissions=True)
    frappe.db.set_value("File", row.name, {{"attached_to_doctype": table, "attached_to_name": name}}, update_modified=False)
    files[label] = row.name
frappe.db.commit()
print(json.dumps({{"intakes": intakes, "files": files, "there": {{key: value[0] if value else None for key, value in there.items()}}}}))
""")
    missing = [table for table, name in out["there"].items() if not name]
    if missing:
        raise RuntimeError(f"数据集里没有 {missing}：没有单据就证明不了看不到")
    return {**out, "company": company, "tag": tag.replace("-", ""), "cases": []}


def cleanup(lab, manifest, params):
    """两名只看自己的采购各开的那张采购单（按这遍的对方名认）：作废（成功、失败、超时都跑），不积成这个月等着录的单。"""
    names = lab.python(manifest["site"], f"""
print(json.dumps(frappe.get_all("Purchase Document", filters={{"supplier_name": ["like", "%" + {params['tag']!r} + "%"]}}, pluck="name", limit_page_length=10)))
""")
    void_documents(lab, manifest["site"], names)


def steps(params, camera_code=None):
    return [{"name": "直接调原生入口", "js":
             f"const tables={json.dumps(TABLES)}, there={json.dumps(params['there'])}, out={{}};"
             "const post=async(m,a)=>{const r=await fetch('/api/method/'+m,{method:'POST',headers:{'X-Frappe-CSRF-Token':frappe.csrf_token,"
             "'Content-Type':'application/x-www-form-urlencoded'},body:new URLSearchParams(a)}); return {code:r.status,text:await r.text()};};"
             "for(const [t,child] of Object.entries(tables)){ const name=there[t], f=JSON.stringify([['name','=',name]]), q=JSON.stringify(['`tab'+t+'`.`name`']);"
             "const has=r=>r.code===200&&r.text.includes(name); const got={};"
             "got.list=has(await post('frappe.client.get_list',{doctype:t,filters:f,fields:'[\"name\"]'}));"
             "const rest=await fetch('/api/resource/'+encodeURIComponent(t)+'?filters='+encodeURIComponent(f)); got.resource=has({code:rest.status,text:await rest.text()});"
             "got.report=has(await post('frappe.desk.reportview.get',{doctype:t,filters:f,fields:q,start:0,page_length:20,view:'Report'}));"
             "got.export=has(await post('frappe.desk.reportview.export_query',{doctype:t,filters:f,fields:q,file_format_type:'CSV',title:'x',export_in_background:0}));"
             "const n=await post('frappe.client.get_count',{doctype:t,filters:f}); got.count=n.code===200&&JSON.parse(n.text).message>0;"
             "got.search=has(await post('frappe.desk.search.search_link',{doctype:t,txt:name,page_length:20}));"
             "got.value=has(await post('frappe.client.get_value',{doctype:t,filters:JSON.stringify({name}),fieldname:'name'}));"
             "got.lines=has(await post('frappe.desk.reportview.get',{doctype:child,parent_doctype:t,filters:JSON.stringify([[child,'parent','=',name]]),"
             "fields:JSON.stringify(['`tab'+child+'`.`parent`']),start:0,page_length:20,view:'Report'}));"
             "got.open=has(await post('frappe.client.get',{doctype:t,name})); out[t]=got; }"
             "return out;"}]


def judge(params, results, camera_code=None):
    seen = next((row.get("value") for row in results if row.get("step") == "直接调原生入口"), None) or {}
    return [{"case": f"{table}: " + ("nothing without the feature" if table in CLOSED else "a colleague's record is there"), "seen": seen.get(table),
             "ok": bool(seen.get(table)) and all(value is (table not in CLOSED) for value in seen[table].values())} for table in TABLES]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
names, files = {params['intakes']!r}, {params['files']!r}
def attachments(user):
    frappe.set_user(user)
    found = frappe.get_list("File", filters={{"name": ["in", list(files.values())]}}, pluck="name", limit_page_length=0)
    return sorted(label for label, name in files.items() if name in found)
seen = {{"cashier": attachments({USER!r}), "buyer": attachments({BUYER!r}), "own": attachments({OWN!r})}}
from pearnly_erp_portal.purchasing import entry, records
first, second = {params['tag']!r} + "aa", {params['tag']!r} + "bb"
def post(user, party):
    frappe.set_user(user)
    return entry.post({{"company": {params['company']!r}, "supplier_name": party, "doc_date": frappe.utils.nowdate(), "currency": "THB", "fx_rate": 1,
                       "has_vat": 0, "price_mode": "exclusive", "doc_kind": "expense", "update_stock": 0, "doc_no": party[-12:],
                       "lines": [{{"item_type": "service", "description": "flow", "qty": 1, "unit_price": 10}}]}}, request_id=party)["name"]
def search():
    frappe.set_user({OWN!r})
    return [row.name for row in records.rows({{"q": first + " " + second}})]
mine = post({OWN!r}, second + " " + first)
alone = search()
other = post({COLLEAGUE!r}, first + " " + second)
words = {{"alone": alone == [mine], "with_colleague": search() == [mine], "different": mine != other}}
frappe.db.commit()
frappe.set_user({BUYER!r})
cross = len(frappe.get_list("ERP Sales Document", limit_page_length=1)) + len(frappe.get_list("ERP Sales Document Line", parent_doctype="ERP Sales Document", limit_page_length=1))
listed = frappe.get_list("ERP LINE Intake", filters={{"name": ["in", list(names.values())]}}, pluck="name")
opened = [key for key, name in names.items() if frappe.has_permission("ERP LINE Intake", "read", doc=name)]
print(json.dumps({{"listed": [key for key, name in names.items() if name in listed], "opened": opened, "files": seen, "words": words, "cross": cross}}))
""")
    files, words, cross = got.pop("files"), got.pop("words"), got.pop("cross")
    return [{"case": "a buyer limited to one company sees its recognised documents only", "seen": got,
             "ok": got == {"listed": ["mine"], "opened": ["mine"]}},
            {"case": "the native file list names only attachments of documents the member can see", "seen": files,
             "ok": files == {"cashier": ["ERP Sale", "ERP Shift"], "buyer": ["Purchase Document", "intake mine"], "own": []}},
            {"case": "a buyer who sees all records still sees no sales", "seen": cross, "ok": cross == 0},
            {"case": "two words find the member's own purchase whether or not a colleague's matches in order", "seen": words,
             "ok": all(words.values())}]
