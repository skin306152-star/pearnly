"""流程用例：ERP 走后台的导出（采购、销售、收款 Excel 与收款凭证包）打好之后，能看的范围变窄就不再给，重新导出只有现在能看的（D-66，12-23）。

一个勾了「看全部记录」的人，名下与同事各有一张采购单、销售单、收款（带凭证）。每种情形各打四份、收窄、再拿原来的任务号取：
取消「看全部记录」、移出这家公司、从不限公司改成限定别家、整个功能收掉、账号停用 —— 都取不到；
什么都没变、只是切到另一家公司、多给一个岗位 —— 照样取得到，内容还是发起时那家公司的。
取消「看全部记录」之后重新导出：只有自己的。
点完导出、后台还没轮到就切到另一家公司：三种 Excel 仍是点的时候那家公司的（D-67）。
"""
from __future__ import annotations

import json
import uuid

from collection_lib import PIXEL
from erp_lib import company as dataset_company
from exports_narrowed_lib import CODE

TITLE = "导出打好之后权限变窄：原来那份不再给，重新导出只有现在能看的"
PERSON, COLLEAGUE = "narrow@erp.regression", "admin@erp.regression"
KINDS = ["purchase", "sales", "collections", "slips"]
KEPT = ["nothing changed", "switched company", "one more role"]
GONE = ["all records taken away", "taken out of the company", "limited to another company", "features taken away", "account disabled"]


def prepare(lab, manifest):
    tag, co = uuid.uuid4().hex[:6].upper(), dataset_company(manifest)
    return lab.python(manifest["site"], f"""
import base64
co, tag = {co!r}, {tag!r}
frappe.set_user("Administrator")
other = next(iter(frappe.get_all("ERP Company", filters={{"is_active": 1, "name": ["!=", co]}}, pluck="name", limit_page_length=1)), "")
if not other:
    raise RuntimeError("数据集缺前置：要有两家公司（老数据那套）")
if not frappe.db.exists("User", {PERSON!r}):
    frappe.get_doc({{"doctype": "User", "email": {PERSON!r}, "first_name": "narrow", "send_welcome_email": 0, "enabled": 1, "language": "zh",
                    "time_zone": "Asia/Bangkok", "user_type": "System User", "roles": [{{"role": "Desk User"}}, {{"role": "ERP Collector"}}]}}).insert(ignore_permissions=True)
rows = []
for who, word in (({PERSON!r}, "MINE" + tag), ({COLLEAGUE!r}, "THEIRS" + tag)):
    for doctype, extra in (("Purchase Document", {{"doc_kind": "purchase_invoice", "supplier_name": word, "currency": "THB", "fx_rate": 1}}),
                           ("ERP Sales Document", {{"doc_kind": "receipt", "source": "web", "buyer_name": word}})):
        doc = frappe.get_doc({{"doctype": doctype, "company": co, "status": "draft", "doc_date": "2026-05-04", **extra}})
        doc.name = "NAR-" + doctype[:3].strip() + "-" + word
        doc.db_insert()
        frappe.db.set_value(doctype, doc.name, "owner", who, update_modified=False)
        rows.append([doctype, doc.name])
    file = frappe.get_doc({{"doctype": "File", "file_name": word + ".png", "is_private": 1, "content": base64.b64decode({PIXEL!r}) + word.encode()}}).insert(ignore_permissions=True).name
    frappe.get_doc({{"doctype": "ERP Collection", "company": co, "doc_date": "2026-05-04", "collector": who, "source": "line", "customer": "NARROW",
                    "customer_name": word, "status": "written", "draft_version": 1, "docnum": word, "cash": 0, "transfer": 100, "total": 100, "voucher_count": 1,
                    "invoice_summary": "IVNAR", "payments": [{{"prefix": "BB", "code": "05", "type_name": "BBL", "role": "transfer", "amount": 100, "voucher": file}}],
                    "invoices": [{{"docnum": "IVNAR", "remaining": 100, "amount": 100}}]}}).insert(ignore_permissions=True, set_name="NAR-COL-" + word)
    frappe.db.set_value("ERP Collection", "NAR-COL-" + word, "owner", who, update_modified=False)
    frappe.db.set_value("File", file, {{"attached_to_doctype": "ERP Collection", "attached_to_name": "NAR-COL-" + word}}, update_modified=False)
    rows += [["ERP Collection", "NAR-COL-" + word], ["File", file]]
frappe.db.commit()
print(json.dumps({{"company": co, "other": other, "words": ["MINE" + tag, "THEIRS" + tag], "rows": rows}}))
""")


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
from pearnly_core.exports import service
frappe.set_user("Administrator")
for doctype, name in reversed({params["rows"]!r}):
    if doctype == "File":
        frappe.delete_doc("File", name, ignore_permissions=True, force=True)
        continue
    if doctype == "ERP Collection":
        for child in ("ERP Collection Payment", "ERP Collection Invoice"):
            frappe.db.delete(child, {{"parent": name}})
    frappe.db.delete(doctype, {{"name": name}})
frappe.db.set_value("User", {PERSON!r}, "enabled", 1)
frappe.db.set_value("Pearnly Export", {{"user": {PERSON!r}}}, "expires_at", "2020-01-01 00:00:00", update_modified=False)
service.sweep()
frappe.db.commit()
print(json.dumps({{"ok": True}}))
""")


def steps(params, camera_code=None):
    # 判断都在 `verify`：按本人的登录会话真发请求。这里只确认站点页面开得开
    return [{"name": "打开", "js": "for(let k=0;k<80&&!document.querySelector('.page-head .page-title');k++) await new Promise(r=>setTimeout(r,250)); return true;"}]


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    site = manifest["site"]
    body = f"""
from pearnly_erp_portal.access import menu, rules
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.team import service as team
SITE, PERSON, WORDS, CO, OTHER = {site!r}, {PERSON!r}, {params["words"]!r}, {params["company"]!r}, {params["other"]!r}
WORK = [menu.role("purchase"), menu.role("sales"), rules.COLLECTOR_ROLE]
DAYS = {{"date_from": "2026-05-04", "date_to": "2026-05-04"}}
""" + CODE + f"""
def give(roles, only):
    frappe.set_user({COLLEAGUE!r})
    team.set_member_roles(PERSON, roles=roles, companies=only)
    frappe.set_user("Administrator")
def use(company):
    frappe.set_user(PERSON)
    companies.set_active_company(company)
    frappe.db.commit()
    frappe.set_user("Administrator")
def disable():
    # 走网页接口：停用时踢下线是框架在请求里做的（`User.check_enable_disable`），后台脚本里改不会踢
    found = requests.post("http://127.0.0.1:8000/api/method/pearnly_erp_portal.team.api.api_set_member_active", data={{"email": PERSON, "enabled": 0}}, timeout=60,
                          headers={{"Host": SITE, "Cookie": "sid=" + login({COLLEAGUE!r}), "Accept": "application/json"}})
    if found.status_code != 200:
        raise RuntimeError("disable: " + found.text[:300])
def packs():
    params = json.dumps(DAYS)
    return {{"purchase": ask("pearnly_erp_portal.purchasing.api.api_purchase_export", params=params),
            "sales": ask("pearnly_erp_portal.sales.api.api_sales_export", params=params),
            "collections": ask("pearnly_erp_portal.collection.api.api_collections_export", params=params),
            "slips": ask("pearnly_erp_portal.collection.api.api_collection_slips_download", params=params)}}
ALL = [*WORK, rules.ALL_RECORDS_ROLE]
change = {{
    "nothing changed": lambda: None, "switched company": lambda: use(OTHER), "one more role": lambda: give([*ALL, menu.role("products")], [CO, OTHER]),
    "all records taken away": lambda: give(WORK, [CO, OTHER]), "taken out of the company": lambda: give(ALL, [OTHER]),
    "limited to another company": lambda: give(ALL, [OTHER]), "features taken away": lambda: give([menu.role("products")], [CO, OTHER]),
    "account disabled": lambda: disable()}}
out = {{}}
for name in {KEPT + GONE!r}:
    if name == "limited to another company":  # 开始时不限公司
        give(ALL, [CO, OTHER])
        frappe.db.delete("User Permission", {{"user": PERSON, "allow": "ERP Company"}})
        frappe.db.commit()
        frappe.clear_cache(user=PERSON)
    else:
        give(ALL, [CO, OTHER])
    use(CO)
    SID = login()
    made = packs()
    change[name]()
    out[name] = {{kind: fetch(job) for kind, job in made.items()}}
    if name == "all records taken away":
        out["asked again"] = {{kind: fetch(job) for kind, job in packs().items()}}
from pearnly_core.exports import service
give(ALL, [CO, OTHER])
use(CO)
SID = login()
params = json.dumps(DAYS)
waiting = {{kind: ask(method, held=True, params=params) for kind, method in (("purchase", "pearnly_erp_portal.purchasing.api.api_purchase_export"),
            ("sales", "pearnly_erp_portal.sales.api.api_sales_export"), ("collections", "pearnly_erp_portal.collection.api.api_collections_export"))}}
use(OTHER)
for job in waiting.values():
    service.run(job)
frappe.set_user("Administrator")
out["switched while waiting"] = {{kind: fetch(job) for kind, job in waiting.items()}}
use(CO)
print(json.dumps(out, ensure_ascii=False))
"""
    seen = lab.python(site, body)
    mine, theirs = params["words"]
    whole = {"status": 200, "said": "done", "download": 200, "has": [mine, theirs]}
    checks = [{"case": f"{name}: the four files are still given, whole", "seen": seen.get(name), "ok": seen.get(name) == {kind: whole for kind in KINDS}}
              for name in KEPT]
    for name in GONE:
        got = seen.get(name) or {}
        checks.append({"case": f"{name}: none of the four files is given any more", "seen": got,
                       "ok": set(got) == set(KINDS) and all(isinstance(row, dict) and row["download"] in (401, 403) and row["status"] in (401, 403)
                                                            for row in got.values())})
    checks.append({"case": "the refusal says to export again", "seen": seen.get("all records taken away"),
                   "ok": all("权限已变更，请重新导出" in str(row.get("said")) for row in (seen.get("all records taken away") or {"": {}}).values())})
    checks.append({"case": "D-67: switched to another company before the worker got to it: still the company it was asked in",
                   "seen": seen.get("switched while waiting"),
                   "ok": seen.get("switched while waiting") == {kind: whole for kind in ("purchase", "sales", "collections")}})
    checks.append({"case": "exporting again gives only their own", "seen": seen.get("asked again"),
                   "ok": seen.get("asked again") == {kind: {**whole, "has": [mine]} for kind in KINDS}})
    return checks
