"""流程用例：ERP CC 引导采购，账套是系统自动摆上的、没人选过，票日期该用的不是它（D-315，01-02 真写）。

场面：去年、今年各一本账套，从没选过；对话停在去年 12 月，系统摆上去年那本；传一张今年 1 月的票和一张去年 12 月的票。应有：
- 第一张卡最前面是账套题，只说 1 月那张、不预选；1 月那张的仓库题等账套定了再出；
- 卡上改选今年那本：卡片接着走（原来当场「已失效」，真正该用的那本选不了），对话的账套就是它、记着是人选的，引导记的也是它，不再问账套；
- 1 月那张接着问仓库；去年 12 月那张这时不在今年那本的期间里，写不了，不写进去；
- 对话在别处换成另一本，这张卡照旧失效（D-201）。

造数据（只用 new 数据集）：流程自己的公司（税号 + 分店）与一台合成电脑报的两本账套；一段直写会话、两条识别完的收单记录（直接造，不调识别）。
在站点里照页面的调法走 ``view_of`` → ``answer``，不点页面、不提交单据、不排写账。用完删会话（连引导运行）、收单记录与合成电脑的账套行。
"""
from __future__ import annotations

import json
import uuid

from erp_lib import company

TITLE = "ERP CC 引导采购：系统摆的账套不合票日期，先只问账套，改选另一本后卡片接着走、按新选的那本问，对话在别处换账套照旧失效（D-315）"
USER = "admin@erp.regression"
NAME, TAX, BRANCH = "Flow Placed Book Co", "0994000777043", "00003"   # 过泰国税号校验位；分店号是本流程自己的
DEVICE = "flow-erp-placed-book"


def prepare(lab, manifest):
    company(manifest)
    tag = "d315" + uuid.uuid4().hex[:6]
    return {**lab.python(manifest["site"], f"""
import base64, hashlib
from frappe.utils import now_datetime
from pearnly_core.assistant import sessions
from pearnly_core.assistant.guide import run
from pearnly_core.cc_desktop import books
from pearnly_erp_portal.express import facts, masters
from pearnly_erp_portal.integrations import intake
from pearnly_erp_portal.masters import cc_service, company as companies
frappe.db.set_value("User", {USER!r}, "language", "zh")
frappe.set_user({USER!r})
tag, this = {tag!r}, int(frappe.utils.today()[:4])
co = frappe.db.get_value("ERP Company", {{"tax_id": {TAX!r}, "branch": {BRANCH!r}}})
if not co:
    co = companies.create_company(company_name={NAME!r}, tax_id={TAX!r}, branch={BRANCH!r}, payment_methods=["cash"])["name"]
if not frappe.db.get_value("ERP Company", co, "express_enabled"):
    cc_service.link_express(co)
frappe.db.commit()
mapping = {{"fallback_acc": "51-03-00-00", "vat_input_acc": "11-06-01-00", "ap_acc": "21-01-01-00", "revenue_acc": "41-01-00-00",
           "vat_output_acc": "21-04-01-00", "ar_acc": "11-03-01-00"}}
def year(code, number):
    return {{"code": code, "name": "Same name", "company": {NAME!r}, "tax_id": {TAX!r}, "branch": {BRANCH!r}, "path": "D:\\\\FLOWP\\\\" + code,
            "root": "D:\\\\FLOWP", "row": 1, "writable": True, "uid": "flowp:" + code, "period_start": f"{{number}}-01-01",
            "period_end": f"{{number}}-12-31", "next_end": f"{{number + 1}}-12-31", "mapping": mapping}}
books.replace({DEVICE!r}, [year("OLD", this - 1), year("NOW", this)], now_datetime())
frappe.db.commit()
keys = {{row.path.rsplit("\\\\", 1)[-1]: row.book_key for row in frappe.get_all("Pearnly CC Book", filters={{"device": {DEVICE!r}}}, fields=["path", "book_key"])}}
data = {{"version": 2, "customers": [], "suppliers": [], "products": [], "warehouses": [{{"code": "01", "name": "W1"}}, {{"code": "02", "name": "W2"}}],
        "settings": {{"mainloc": "01"}}, "stock": [], "departments": [],
        "facts": {{"accounts": [{{"code": code, "name": code, "type": code[0]}} for code in mapping.values()], "mapping": mapping,
                  "catalog": {{"isacc_candidates": []}}}}}}
for key in keys.values():
    facts.save(key, data)
masters.apply(co, keys["NOW"], data)   # 两个仓从账套主档落下来（接了账本的公司不许手工建仓）
frappe.db.commit()
made = sessions.create(project=co, period=f"{{this - 1}}-12", mode="chat")
frappe.db.set_value("Pearnly Assistant Session", {{"session_id": made["id"]}}, "title", tag)
placed = frappe.db.get_value("Pearnly Assistant Session", {{"session_id": made["id"]}}, ["project_ledger", "project_ledger_by"])
pixel = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
names = {{}}
for which, day in (("new", f"{{this}}-01-01"), ("old", f"{{this - 1}}-12-20")):
    file = frappe.get_doc({{"doctype": "File", "file_name": f"{{tag}}-{{which}}.png", "is_private": 1, "content": pixel}}).insert()
    result = {{"doc_no": f"{{tag.upper()}}-{{which}}", "doc_date": day, "doc_kind": "purchase_invoice", "has_vat": 1, "supplier_name": "flow supplier " + tag,
              "lines": [{{"item_type": "goods", "description": f"ของ {{tag}} {{which}}", "qty": 2, "unit_price": 100, "vat_rate": 7}}], "printed": {{"total": "214.00"}}}}
    doc = frappe.get_doc({{"doctype": intake.DOCTYPE, "status": intake.READY, "direction": "purchase", "owner": frappe.session.user,
                           "sent_by": frappe.session.user, "source": intake.SOURCE_CC, "session_id": made["id"],
                           "request_key": f"flow-{{tag}}-{{which}}", "language": "zh", "media_type": "image", "company": co,
                           "party": "@doc", "is_paid": 1, "payment_method": "cash", "source_file": file.file_url,
                           "source_file_name": file.name, "file_hash": hashlib.sha256((tag + which).encode()).hexdigest(),
                           "received_at": frappe.utils.now(), "result": json.dumps(result, ensure_ascii=False)}}).insert(ignore_permissions=True)
    frappe.db.set_value(intake.DOCTYPE, doc.name, "line_choices", json.dumps({{"lines": [{{"item_type": "goods", "product": None, "new": False, "decided": False}}],
                        "warehouse": "", "payment_decided": True}}))
    names[which] = doc.name
frappe.db.commit()
ids = {{which: "I:" + name for which, name in names.items()}}
started = run.start(made["id"], "purchase", doc_ids=list(ids.values()), at="asking")
frappe.db.commit()
print(json.dumps({{"session": made["id"], "names": names, "ids": ids, "run": started["run"], "books": keys, "placed": placed, "company": co}}, default=str))
"""), "tag": tag}


def steps(params, camera_code=None):
    return []


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from pearnly_core.assistant import ledger
from pearnly_core.assistant.guide import run
frappe.set_user({USER!r})
name, sid, books = {params['run']!r}, {params['session']!r}, {params['books']!r}
def card(found):
    return [{{"key": q["key"], "kind": q["kind"], "docs": q.get("docs") or [], "detail": q.get("detail") or "", "preselected": q.get("preselected") or ""}}
            for q in ((found.get("card") or {{}}).get("questions") or ())]
def state():
    found = run.view_of(name)
    frappe.db.rollback()
    return {{"status": found.get("status"), "stale": bool(found.get("stale")), "ledger": found.get("ledger"), "card": card(found)}}
seen = run.view_of(name)
out = {{"first": card(seen)}}
book = next((q["key"] for q in out["first"] if q["kind"] == "account_set"), "")
done = run.answer(name, {{"answers": [{{"key": book, "value": books["NOW"]}}]}}, seen["version"], seen.get("ledger")) if book else {{}}
frappe.db.commit()
out["answered"] = {{"outcome": done.get("outcome") or "", "status": done.get("status"), "stage": done.get("stage")}}
out["after"] = state()
out["session"] = frappe.db.get_value("Pearnly Assistant Session", {{"session_id": sid}}, ["project_ledger", "project_ledger_by"])
back = ledger.choose(sid, books["OLD"], by="guide")   # 在别处换回另一本
frappe.db.commit()
seen = run.view_of(name)
late = run.answer(name, {{"answers": [{{"key": "x", "value": "x"}}]}}, seen["version"], books["NOW"])
frappe.db.commit()
out["elsewhere"] = {{"chosen": back.get("status"), "stale": bool(seen.get("stale")), "answered": late.get("status")}}
print(json.dumps(out, ensure_ascii=False, default=str))
""")
    first, after, ids, books = got["first"], got["after"], params["ids"], params["books"]
    asks = [q for q in first if q["kind"] == "account_set"]
    return [
        {"case": "新对话停在去年 12 月：摆着去年那本，记着是系统摆的", "seen": params["placed"], "ok": list(params["placed"]) == [books["OLD"], "system"]},
        {"case": "第一张卡最前面是账套题：只说 1 月那张、写出票号、不预选", "seen": first,
         "ok": len(asks) == 1 and first[0] is asks[0] and asks[0]["docs"] == [ids["new"]] and asks[0]["detail"] == f"{params['tag'].upper()}-new"
         and not asks[0]["preselected"]},
        {"case": "1 月那张别的题等账套定了再出", "seen": first, "ok": not any(ids["new"] in q["docs"] for q in first if q["kind"] != "account_set")},
        {"case": "改选今年那本：收下、卡片没失效，引导记的是它", "seen": {**got["answered"], **after},
         "ok": not got["answered"]["outcome"] and after["status"] not in ("expired", "cancelled") and not after["stale"] and after["ledger"] == books["NOW"]},
        {"case": "对话的账套是今年那本，记着是人选的", "seen": got["session"], "ok": list(got["session"]) == [books["NOW"], "person"]},
        {"case": "接着问 1 月那张自己的题，不再问账套", "seen": after["card"],
         "ok": any(ids["new"] in q["docs"] for q in after["card"]) and not any(q["kind"] == "account_set" for q in after["card"])},
        {"case": "对话在别处换了账套：这张卡照旧失效", "seen": got["elsewhere"], "ok": got["elsewhere"] == {"chosen": "set", "stale": True, "answered": "expired"}},
    ]


def cleanup(lab, manifest, params):
    """成功、失败、超时都跑：删会话（连引导运行）、收单记录、合成电脑报的账套行与它们的主档；公司与两个仓留着下次复用。"""
    lab.python(manifest["site"], f"""
import os
from pearnly_core.assistant import sessions
from pearnly_core.cc_desktop import books
from pearnly_erp_portal.express import facts
from pearnly_erp_portal.integrations import intake
frappe.set_user({USER!r})
sid = {params.get("session") or ""!r}
if sid and frappe.db.exists("Pearnly Assistant Session", {{"session_id": sid}}):
    sessions.delete(sid)
frappe.set_user("Administrator")
for record in {list((params.get("names") or {}).values())!r}:
    if frappe.db.exists(intake.DOCTYPE, record):
        frappe.delete_doc(intake.DOCTYPE, record, ignore_permissions=True, force=True)
books.drop_device({DEVICE!r})
for key in {list((params.get("books") or {}).values())!r}:
    if os.path.exists(facts._path(key)):
        os.remove(facts._path(key))
frappe.db.commit()
print("{{}}")
""")
