"""流程用例：ERP 代录单只到发起的那台电脑（用户 10-16「谁的活谁的电脑做」；12-22 真机：同一本账套挂在两台测试机上，单子落到另一台）。

按 CC 桌面版的样子登记三台电脑、报同一本账套（造法同 `erp_writer_at_claim.py`）：B 登录两台（one 的 CC 窗口开着他的对话页，two 是他
另一台）、同事 A 一台，都在线。B 开销售单、开一段代录对话，经产品交单入口（`express.operator.submit`）交出去：

1. 两张都钉在 one：two、A 那台按领单同一个函数来领都空手；one 领到第一张；没录成退回排队后 two 仍领不到，还是 one 领。
2. one 关着再交一张：钉在 one、排着，单据页写「等待电脑 · 名称」；two、A 那台领不到。
3. 从浏览器发起、one 关着：钉在他在线的 two。
4. 从浏览器发起、他两台都关着：钉在他上次录单的 two、排队等它，同事 A 那台在线也领不到；two 上线领走、走正式回执录成，单据收尾。
5. 被钉的 two 在 CC 里断开：排着的那张停下（状态词「未完成」，不是「录入中」）、不给同事；重交钉到他自己的 one，录成收尾。

6. 上线迁移（12-22 代录不含云端）：排着队时报这本账的电脑都成了云端的 → 没领走的撤掉、单据停在「已停止」、每分钟那一轮不会改成直写交出去。

没有页面步骤、不调模型。cleanup：撤写账件、作废单据、删对话、移除三台电脑与账套行、删主档种子。
"""
from __future__ import annotations

import uuid

from erp_lib import codes, company, void_documents, warehouses

TITLE = "ERP 代录单只到发起的那台电脑：同一本账套挂两台时另一台与同事的都领不到、没录成重来也不换台；那台关着就排队等、写明在等哪台；从浏览器发起用他自己的电脑、都关着也不让同事替"
A, B = "admin@erp.regression", "sales@erp.regression"

REST = f'''
import types
from datetime import timedelta
from pearnly_core.assistant import attention, sessions
from pearnly_core.cc_desktop import books, devices, documents, jobs
from pearnly_core.cc_desktop.wire import route_contracts
from pearnly_core.express_operator import tasks
from pearnly_erp_portal.express import facts, operator, push, target
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.sales import entry as sales
def online(device, on):
    frappe.db.set_value("Pearnly CC Device", device, "last_seen_at", devices.now() if on else devices.now() - timedelta(days=1),
                        update_modified=False)
    frappe.db.commit()
def post(n):
    made = sales.post({{"company": CO, "doc_date": frappe.utils.today(), "has_vat": 1, "vat_rate": 7, "source": "manual",
                       "doc_kind": "receipt", "buyer_name": "flow pinned " + TAG[:6] + str(n), "warehouse": HOUSE, "paid_amount": 107,
                       "payment_method": "cash", "payment_date": frappe.utils.today(),
                       "lines": [{{"product": PRODUCT, "item_type": "goods", "description": "flow", "qty": 1, "unit": "ชิ้น",
                                  "unit_price": 100, "vat_rate": 7, "vat_applicable": 1, "warehouse": HOUSE}}]}},
                      request_id="flow-pinned-" + TAG + str(n))
    frappe.db.commit()
    return made["name"]
def start(*numbers):
    frappe.set_user({B!r})
    companies.set_active_company(CO)
    docs = [post(n) for n in numbers]
    made = sessions.create(project=CO, period=frappe.utils.today()[:7], mode="operator")
    SESSIONS.append(made["id"])
    frappe.db.commit()
    ids = [next(key for key, (doctype, _c) in operator.KINDS.items() if doctype == push.SALES) + ":" + name for name in docs]
    results = operator.submit(CO, ids, {{"id": made["task"], "total": len(ids), "start_at": 0, "task": made["task"]}}, "", None)
    frappe.db.commit()
    rows = [frappe.db.get_value(push.SALES, name, ["ledger_job", "ledger_reason"], as_dict=True) for name in docs]
    JOBS.extend(row.ledger_job for row in rows if row.ledger_job)
    out = {{"docs": docs, "task": made["task"], "results": results, "notes": [row.ledger_reason or "" for row in rows], "jobs": [row.ledger_job for row in rows],
            "routes": [frappe.db.get_value("Pearnly CC Job", row.ledger_job or "", "route_device") for row in rows]}}
    frappe.set_user("Administrator")
    return out
def take(device):
    # 让 15 秒早过了：钉住的靠归属，不靠这 15 秒
    for name in JOBS:
        frappe.db.sql("update `tabPearnly CC Job` set modified = modified - interval 60 second where name = %s and status = 'queued'", (name,))
    got = jobs._claim(types.SimpleNamespace(device=device), {{}}, devices.now())
    frappe.db.commit()
    return [job["log_id"] for job in got if job["log_id"] in JOBS]
def finish(name, status):
    values = {{"status": status, "writing_key": None, "lease_device": None, "lease_expires_at": None}}
    if status == "queued":  # 电脑回「没录成」：走正式回执
        jobs.acknowledge(LAST, {{"log_id": name, "result": "failed", "error": "boom", "agent_id": "flow", "meta": {{}}}})
    else:
        frappe.db.set_value("Pearnly CC Job", name, values, update_modified=False)
    frappe.db.commit()
SESSIONS, JOBS = [], []
'''


def prepare(lab, manifest):
    co, tag = company(manifest), uuid.uuid4().hex
    product = codes(manifest)["by_express"]["product"]
    house = next(row["name"] for row in warehouses(manifest) if row.get("express_code"))
    head = f"CO, TAG, PRODUCT, HOUSE = {co!r}, {tag!r}, {product!r}, {house!r}\n" + REST
    params = {"company": co, "tag": tag, "cases": []}
    try:
        return {**params, **lab.python(manifest["site"], head + f"""
key = target.pick(push._company(CO), frappe.utils.today())["book"]["key"]
book = frappe.get_all("Pearnly CC Book", filters={{"book_key": key}}, fields=["path", "company", "tax_id", "branch", "period_start",
                                                                            "period_end", "uid"], limit_page_length=1)[0]
raw = {{"path": book.path, "company": book.company, "tax_id": book.tax_id, "branch": book.branch, "writable": True,
        "period_start": str(book.period_start), "period_end": str(book.period_end), "uid": book.uid}}
seeded = facts.load(key) is None
if seeded:
    mapping = {{"fallback_acc": "51-03-00-00", "vat_input_acc": "11-06-01-00", "ap_acc": "21-01-01-00", "revenue_acc": "41-01-00-00",
               "vat_output_acc": "21-04-01-00", "ar_acc": "11-03-01-00"}}
    facts.save(key, {{"version": 2, "customers": [], "suppliers": [], "products": [{{"code": "EXP-0001", "name": "สินค้าจาก Express",
                     "kind": "stock", "unit": "ชิ้น", "prices": ["50"]}}], "warehouses": [{{"code": "01", "name": "คลัง 1"}}],
                     "settings": {{"mainloc": "01"}}, "stock": [], "departments": [],
                     "facts": {{"accounts": [{{"code": c, "name": c, "type": c[0]}} for c in mapping.values()],
                               "mapping": mapping, "catalog": {{"isacc_candidates": []}}}}}})
at = {{}}
for label, user in (("one", {B!r}), ("two", {B!r}), ("office", {A!r})):
    frappe.set_user(user)
    at[label] = devices.register(device_key="flow-pin-" + label + "-" + TAG, device_name="flow pinned " + label)["device"]
    books.replace(at[label], [raw], devices.now())
    frappe.db.set_value("Pearnly CC Device", at[label], {{"last_seen_at": devices.now(), "max_payload_version": 99,
                                                           "page_device": "flow-page-one" if label == "one" else ""}}, update_modified=False)
frappe.db.commit()
LAST = devices.Context(frappe.local.site, at["one"], {B!r})
frappe.cache.set_value(attention.LAST + {B!r}, "flow-page-one", expires_in_sec=600)
out = {{"key": key, "seeded": seeded, "devices": at}}
# 1. 都在线：两张都只到 one；没录成也不换台
both = start(1, 2)
claims = [["two", take(at["two"])], ["office", take(at["office"])], ["one", take(at["one"])]]
finish(both["jobs"][0], "queued")
claims += [["two", take(at["two"])], ["one", take(at["one"])]]
finish(both["jobs"][0], "success")
claims += [["two", take(at["two"])], ["one", take(at["one"])]]
finish(both["jobs"][1], "success")
out["both"] = {{**both, "claims": claims}}
# 2. one 关着：排队等它
online(at["one"], False)
off = start(3)
out["off"] = {{**off, "claims": [["two", take(at["two"])], ["office", take(at["office"])]]}}
finish(off["jobs"][0], "success")
# 3. 浏览器发起、one 关着：他在线的 two
frappe.cache.set_value(attention.LAST + {B!r}, "flow-page-browser", expires_in_sec=600)
browser = start(4)
out["browser"] = {{**browser, "claims": [["office", take(at["office"])], ["two", take(at["two"])]]}}
finish(browser["jobs"][0], "success")
online(at["two"], False)
dark = start(5)
out["dark"] = {{**dark, "claims": [["office", take(at["office"])]]}}
def saved(device, job):
    if not job:
        return  # 没排上件：下面核对时照实不通过
    jobs.acknowledge(devices.Context(frappe.local.site, device, {B!r}), {{"log_id": job, "result": "success",
        "error": None, "agent_id": "flow", "meta": {{"verify": {{"state": "ok"}}}}}})
    frappe.db.commit()
def shown(name):
    from pearnly_erp_portal.express import contracts
    row = frappe.db.get_value(push.SALES, name, ["ledger_state", "ledger_reason", "ledger_docnum", "ledger_job"], as_dict=True)
    return {{**row, "word": contracts.ledger_word(row.ledger_state, row.ledger_reason)}}
online(at["two"], True)
out["dark"]["claims"].append(["two", take(at["two"])])
saved(at["two"], dark["jobs"][0])
out["dark"]["end"] = shown(dark["docs"][0])
# 5. 被钉的 two 在 CC 里断开
online(at["two"], False)
left = start(6)
devices.leave(devices.Context(frappe.local.site, at["two"], {B!r}))
frappe.db.commit()
stopped = shown(left["docs"][0])
claims = [["office", take(at["office"])]]
frappe.set_user({B!r})
again = operator.submit(CO, [next(key for key, (doctype, _c) in operator.KINDS.items() if doctype == push.SALES) + ":" + left["docs"][0]],
                        {{"id": left["task"], "total": 1, "start_at": 0, "task": left["task"]}}, at["two"], None)
frappe.db.commit()
frappe.set_user("Administrator")
job = shown(left["docs"][0])["ledger_job"]
JOBS.append(job)
claims.append(["office", take(at["office"])])
online(at["one"], True)
claims.append(["one", take(at["one"])])
saved(at["one"], job)
out["left"] = {{**left, "stopped": stopped, "again": again, "job": job, "claims": claims, "end": shown(left["docs"][0])}}
# 6. 上线迁移：报这本账的电脑都是云端的（原样记下、跑完换回）
from pearnly_erp_portal.patches import v1_38_no_cloud_operator as patch
online(at["one"], False)
queued = start(7)
# 数据集自带的那行账套没有对应的电脑行（按本地算）：先挂到临时登记的一台上，跑完换回
stray = [row for row in frappe.get_all("Pearnly CC Book", filters={{"book_key": key}}, fields=["name", "device"])
         if not frappe.db.exists("Pearnly CC Device", row.device)]
frappe.set_user({A!r})
spare = devices.register(device_key="flow-pin-spare-" + TAG, device_name="flow pinned spare")["device"]
frappe.set_user("Administrator")
for row in stray:
    frappe.db.set_value("Pearnly CC Book", row.name, "device", spare, update_modified=False)
reporters = frappe.get_all("Pearnly CC Book", filters={{"book_key": key}}, pluck="device")
kinds = {{device: frappe.db.get_value("Pearnly CC Device", device, "link_kind") for device in reporters}}
try:
    for device in reporters:
        frappe.db.set_value("Pearnly CC Device", device, "link_kind", "cloud", update_modified=False)
    frappe.db.commit()
    patch.execute()
    patch.execute()
    frappe.db.commit()
    after = shown(queued["docs"][0])
    polled = push._send(push.SALES, queued["docs"][0], None, poll=True)
    frappe.db.commit()
    out["cloud"] = {{**queued, "job": frappe.db.get_value("Pearnly CC Job", queued["jobs"][0], ["status", "reason"]), "after": after, "polled": polled,
                    "again": shown(queued["docs"][0]), "pin": jobs.pin({B!r}, key)}}
finally:
    for device, kind in kinds.items():
        frappe.db.set_value("Pearnly CC Device", device, "link_kind", kind, update_modified=False)
    for row in stray:
        frappe.db.set_value("Pearnly CC Book", row.name, "device", row.device, update_modified=False)
    frappe.db.commit()
frappe.cache.delete_value(attention.LAST + {B!r})
print(json.dumps({{**out, "sessions": SESSIONS}}, default=str))
""")}
    except Exception:
        cleanup(lab, manifest, params)
        raise


def steps(params, camera_code=None):
    return []


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    at, both, off, browser = params["devices"], params["both"], params["off"], params["browser"]
    first, second = both["jobs"]
    return [
        {"case": "一次交两张：都钉在发起的那台", "saved": both,
         "ok": both["routes"] == [at["one"]] * 2 and [row.get("computer") for row in both["results"]] == [at["one"]] * 2},
        {"case": "另一台、同事那台都领不到；没录成退回排队也不换台，还是那台领；第二张同样", "saved": both["claims"],
         "ok": both["claims"] == [["two", []], ["office", []], ["one", [first]], ["two", []], ["one", [first]], ["two", []], ["one", [second]]]},
        {"case": "发起的那台关着：钉着排队、写明在等哪台，别的电脑领不到", "saved": off,
         "ok": off["routes"] == [at["one"]] and "flow pinned one" in (off["notes"] or [""])[0] and off["claims"] == [["two", []], ["office", []]]},
        {"case": "浏览器发起、那台关着：钉在他在线的另一台", "saved": browser,
         "ok": browser["routes"] == [at["two"]] and browser["claims"] == [["office", []], ["two", browser["jobs"]]]},
        {"case": "他两台都关着：钉在他上次录单的那台、写明在等哪台，同事在线也领不到", "saved": params["dark"],
         "ok": params["dark"]["routes"] == [at["two"]] and "flow pinned two" in (params["dark"]["notes"] or [""])[0]
         and params["dark"]["claims"] == [["office", []], ["two", params["dark"]["jobs"]]]
         and params["dark"]["end"]["ledger_state"] == "written"},
        {"case": "被钉的电脑在 CC 里断开：单据写未完成、同事领不到；重交钉他自己的另一台、录成", "saved": params["left"],
         "ok": params["left"]["routes"] == [at["two"]] and params["left"]["stopped"]["ledger_reason"] == "express.no_writer"
         and params["left"]["stopped"]["ledger_state"] == "failed" and params["left"]["again"][0].get("computer") == at["one"]
         and params["left"]["claims"] == [["office", []], ["office", []], ["one", [params["left"]["job"]]]]
         and params["left"]["end"]["ledger_state"] == "written"},
        {"case": "上线迁移：云端账套还排着的代录单撤掉、单据停在已停止，巡检不改成直写；云端电脑不再钉", "saved": params["cloud"],
         "ok": params["cloud"]["job"] == ["cancelled", "[OPERATOR_STOPPED]"] and params["cloud"]["pin"] is None
         and (params["cloud"]["after"]["ledger_state"], params["cloud"]["after"]["ledger_reason"], params["cloud"]["after"]["ledger_job"])
         == ("held", "[OPERATOR_STOPPED]", None) and params["cloud"]["polled"]["status"] in ("skipped", "held") and params["cloud"]["again"] == params["cloud"]["after"]},
    ]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
import os
from frappe.utils import now_datetime
from pearnly_core.assistant import sessions
from pearnly_core.cc_desktop import books
from pearnly_core.express_operator import tasks
from pearnly_erp_portal.express import facts
if {bool(params.get('seeded'))!r}:
    path = facts._path({params.get('key', '')!r})
    if os.path.exists(path):
        os.remove(path)
for device in frappe.get_all("Pearnly CC Device", filters={{"device_label": ["like", "flow pinned %"], "retired_at": ["is", "not set"]}}, pluck="name"):
    for name in frappe.get_all("Pearnly CC Job", filters={{"route_device": device, "status": ["in", ["queued", "leased", "manual"]]}}, pluck="name"):
        frappe.db.set_value("Pearnly CC Job", name, {{"status": "cancelled", "writing_key": None, "reason": "flow cleanup"}}, update_modified=False)
    books.replace(device, [], now_datetime())
    frappe.db.set_value("Pearnly CC Device", device, {{"retired_at": now_datetime(), "token_digest": None}}, update_modified=False)
frappe.set_user({B!r})
for sid in {list(params.get('sessions') or [])!r}:
    task = frappe.db.get_value("Pearnly Assistant Session", {{"session_id": sid}}, "operator_task")
    if task:
        frappe.db.set_value(tasks.DOCTYPE, task, "status", "stopped")
        sessions.delete(sid)
frappe.db.commit()
print("{{}}")
""")
    docs = [name for key in ("both", "off", "browser", "dark", "left", "cloud") for name in (params.get(key) or {}).get("docs") or []]
    if docs:
        void_documents(lab, manifest["site"], docs, doctype="ERP Sales Document")
