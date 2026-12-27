"""流程用例：ERP CC 引导采购，一张卡上几张没读到供应商的票各缺不同的记录自己的题（仓库 / 物料），答了以后交得上（D-111，12-25 真机：
仓库题来回跳，「提交」永远点不动）。

原因：按卡上的暂答判，答了的那张就判成写不了（缺供应商），它的题从卡上撤掉；点了甲甲的题消失、点了乙甲又回来，交上去这条答案
「对不上此刻的卡」一条不记。应有：答过的题留在卡上（只看那一下也不跳）、照记；每道题只问一次；都答完交得上，缺供应商的那几张在复核卡上
标着供应商那一格、当场可补，没补的这次不写（12-28 A10；原来按原因留在外面）；有供应商的那张照常可写。

造数据（只用 new 数据集：那家公司有 7 个仓库，仓库不预选）：一段直写会话，三条识别完的收单记录（直接造记录，不调识别）——
甲：没有供应商，行物料已定、仓库没定；乙：没有供应商，行物料、仓库都没定（仓库定了时 ERP 不先停下问物料，直接判写不了）；丙：有供应商，行物料已定、仓库没定。
用 documents 源的公开入口 ``run.start(doc_ids=…)`` 开这次引导，在站点里照页面的调法走 ``view_of`` → ``peek`` → ``answer``（同一个服务端函数），
不点页面。用完删会话、引导运行与收单记录，主档种子还原。
"""
from __future__ import annotations

import json
import uuid

from erp_lib import company

TITLE = "ERP CC 引导采购：一张卡上几张没读到供应商的票各缺仓库、物料加仓库，答过的题不跳、不丢，都答完交得上，缺供应商的在复核卡上标着那一格（12-25 D-111、12-28 A10）"
USER = "admin@erp.regression"


def prepare(lab, manifest):
    co, tag = company(manifest), "d111" + uuid.uuid4().hex[:6]
    return {**lab.python(manifest["site"], f"""
import base64, hashlib, copy
from pearnly_core.assistant import sessions
from pearnly_core.assistant.guide import run
from pearnly_erp_portal.express import facts, push, target
from pearnly_erp_portal.integrations import intake
frappe.db.set_value("User", {USER!r}, "language", "zh")
frappe.set_user({USER!r})
co, tag, day = {co!r}, {tag!r}, frappe.utils.today()
made = sessions.create(project=co, period=day[:7], mode="chat")
frappe.db.set_value("Pearnly Assistant Session", {{"session_id": made["id"]}}, "title", tag)
product = frappe.db.get_value("ERP Product", {{"express_company": co, "express_code": ["is", "set"], "is_active": 1}}, "name")
store = frappe.get_all("ERP Warehouse", filters={{"company": co, "is_active": 1}}, pluck="name", order_by="express_code asc", limit_page_length=1)[0]
pixel = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
names = {{}}
for which, party, line_known, store_known in (("a", "", True, False), ("b", "", False, False), ("c", "flow supplier " + tag, True, False)):
    file = frappe.get_doc({{"doctype": "File", "file_name": f"{{tag}}-{{which}}.png", "is_private": 1, "content": pixel}}).insert()
    lines = [{{"item_type": "goods", "description": f"ของ {{tag}} {{which}}", "qty": 2, "unit_price": 100, "vat_rate": 7}}]
    result = {{"doc_no": f"{{tag.upper()}}-{{which}}", "doc_date": day, "doc_kind": "purchase_invoice", "has_vat": 1, "lines": lines,
              "printed": {{"total": "214.00"}}, **({{"supplier_name": party}} if party else {{}})}}
    doc = frappe.get_doc({{"doctype": intake.DOCTYPE, "status": intake.READY, "direction": "purchase", "owner": frappe.session.user,
                           "sent_by": frappe.session.user, "source": intake.SOURCE_CC, "session_id": made["id"],
                           "request_key": f"flow-{{tag}}-{{which}}", "language": "zh", "media_type": "image", "company": co,
                           "party": "@doc", "is_paid": 1, "payment_method": "cash", "source_file": file.file_url,
                           "source_file_name": file.name, "file_hash": hashlib.sha256((tag + which).encode()).hexdigest(),
                           "received_at": frappe.utils.now(), "result": json.dumps(result, ensure_ascii=False)}}).insert(ignore_permissions=True)
    # 行选择直接写成要的样子（同识别后预选存下的形状），不走识别后的预选：这条不开单据
    value = {{"lines": [{{"item_type": "goods", "product": product if line_known else None, "new": False, "decided": line_known}}],
              "warehouse": store if store_known else "", "payment_decided": True}}
    frappe.db.set_value(intake.DOCTYPE, doc.name, "line_choices", json.dumps(value))
    names[which] = doc.name
# 账套主档：同 `erp_cc_operator_intake`，没落地就放一份最小的，已在就补两个合格的存货科目组（物料答「新建」时要），收尾按原样还原
key = target.pick(push._company(co), day)["book"]["key"]
before = facts.load(key)
groups = [{{"code": "DM", "desc": "วัตถุดิบ", "inv_acc": "11-04-01-00", "fit": True, "used_by": 0}},
          {{"code": "P002", "desc": "สินค้า", "inv_acc": "11-04-02-00", "fit": True, "used_by": 0}}]
if before is None:
    mapping = {{"fallback_acc": "51-03-00-00", "vat_input_acc": "11-06-01-00", "ap_acc": "21-01-01-00", "revenue_acc": "41-01-00-00",
               "vat_output_acc": "21-04-01-00", "ar_acc": "11-03-01-00"}}
    facts.save(key, {{"version": 2, "customers": [], "suppliers": [], "products": [], "warehouses": [{{"code": "01", "name": "คลัง Flow"}}],
                     "settings": {{"mainloc": "01"}}, "stock": [], "departments": [],
                     "facts": {{"accounts": [{{"code": code, "name": code, "type": code[0]}} for code in (*mapping.values(), "11-01-01-00",
                                                                                                    "11-04-01-00", "11-04-02-00")],
                               "mapping": mapping, "catalog": {{"isacc_candidates": groups}}}}}})
else:
    data = copy.deepcopy(before)
    book = data.setdefault("facts", {{}})
    accounts = book.setdefault("accounts", [])
    have = {{str(row.get("code")) for row in accounts if isinstance(row, dict)}}
    accounts.extend({{"code": row["inv_acc"], "name": row["inv_acc"], "type": "1"}} for row in groups if row["inv_acc"] not in have)
    book.setdefault("catalog", {{}})["isacc_candidates"] = groups
    facts.save(key, data)
frappe.db.commit()
ids = ["I:" + names[which] for which in "abc"]
started = run.start(made["id"], "purchase", doc_ids=ids, at="asking")
frappe.db.commit()
print(json.dumps({{"session": made["id"], "names": names, "ids": ids, "run": started["run"], "book": key, "facts_before": before}},
                 ensure_ascii=False, default=str))
"""), "company": co, "tag": tag}


def steps(params, camera_code=None):
    return []


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from pearnly_core.assistant.guide import run
from pearnly_erp_portal.integrations import intake
frappe.set_user({USER!r})
name, ids = {params['run']!r}, {params['ids']!r}

def card(found):
    return [[q["key"], q["kind"], q.get("docs") or [], [str(o.get("code") or "") for o in q.get("options") or ()][:3]]
            for q in ((found.get("card") or {{}}).get("questions") or ())]

def pick(question):
    kind, options = question[1], question[3]
    if kind == "item":
        return "__new__" if "__new__" in options else (options[0] if options else "__new__")
    return options[0]

out = {{"rounds": []}}
seen = run.view_of(name)
first = card(seen)
out["first"] = first
mine = [q for q in first if set(q[2]) & set(ids)]
# 一道一道点（只看，不交）：每点一道看整张卡，答过的不许消失、别的不许冒回来
given = []
for question in mine:
    given.append({{"key": question[0], "value": pick(question)}})
    peeked = run.peek(name, {{"answers": list(given)}}, seen["version"])
    out["rounds"].append({{"answered": [g["key"] for g in given], "card": [q[0] for q in card(peeked)], "changed": peeked.get("changed")}})
    frappe.db.rollback()
# 按此刻的卡把新冒出来的题（依赖题）也答上，一次交
last = run.peek(name, {{"answers": list(given)}}, seen["version"])
frappe.db.rollback()
for question in card(last):
    if question[0] not in {{g["key"] for g in given}}:
        given.append({{"key": question[0], "value": pick(question)}})
done = run.answer(name, {{"answers": given}}, seen["version"])
frappe.db.commit()
out["done"] = {{"outcome": done.get("outcome") or "", "stage": done.get("stage"), "card": [q[0] for q in card(done)],
               "review": [r.get("doc_id") for r in (done.get("review") or {{}}).get("rows") or ()],
               "blocking": {{r.get("doc_id"): r.get("blocking") for r in (done.get("review") or {{}}).get("rows") or ()}},
               "held": (done.get("review") or {{}}).get("held"), "reasons": [[g.get("reason"), g.get("docs")]
                                                                            for g in (done.get("review") or {{}}).get("held_reasons") or ()]}}
out["asked"] = [q[0] for q in mine]
out["stored"] = {{which: json.loads(frappe.db.get_value(intake.DOCTYPE, record, "line_choices") or "{{}}").get("warehouse") or ""
                 for which, record in {params['names']!r}.items()}}
again = run.view_of(name)
out["again"] = {{"stage": again.get("stage"), "card": [q[0] for q in card(again)]}}
print(json.dumps(out, ensure_ascii=False, default=str))
""")
    first, rounds, done, ids = got.get("first") or [], got.get("rounds") or [], got.get("done") or {}, params["ids"]
    asked = got.get("asked") or []
    by_doc = {doc: [q[1] for q in first if doc in q[2]] for doc in ids}
    a, b, c = ids
    return [
        {"case": "卡上：甲问仓库、乙问物料和仓库、丙问仓库（没读到供应商的两张也照常出它们自己的题）", "seen": first,
         "ok": "location" in by_doc[a] and "item" in by_doc[b] and "location" in by_doc[b] and "location" in by_doc[c]},
        {"case": "一道一道点（只看）：答过的题都还在卡上，没有一道消失又冒回来", "seen": rounds,
         "ok": bool(rounds) and all(not r.get("changed") and set(r["answered"]) <= set(r["card"]) and set(asked) <= set(r["card"])
                                    for r in rounds)},
        {"case": "都答完一次交上：收下（不是「卡变了」），进复核，不再出题", "seen": done,
         "ok": not done.get("outcome") and done.get("stage") == "review" and not done.get("card")},
        {"case": "复核：三张都在复核行里，甲、乙只标着缺供应商那一格，丙没有挡着的格；没有留在外面的（12-28 A10）", "seen": done,
         "ok": sorted(done.get("review") or []) == sorted(ids) and not done.get("held")
         and done.get("blocking") == {a: ["party_name"], b: ["party_name"], c: []}},
        {"case": "答案记到了收单记录上：甲、丙的仓库都存下了", "seen": got.get("stored"),
         "ok": bool((got.get("stored") or {}).get("a")) and bool((got.get("stored") or {}).get("c"))},
        {"case": "再取一次还是复核卡，不回到出题", "seen": got.get("again"),
         "ok": (got.get("again") or {}).get("stage") == "review" and not (got.get("again") or {}).get("card")},
    ]


def cleanup(lab, manifest, params):
    """成功、失败、超时都跑（`run.run_flow`）：主档种子先还原，再删会话（连引导运行）与收单记录；这条不提交单据、不排写账。"""
    lab.python(manifest["site"], f"""
import os
from pearnly_core.assistant import sessions
from pearnly_erp_portal.express import facts
from pearnly_erp_portal.integrations import intake
book, before = {params.get("book") or ""!r}, json.loads({json.dumps(params.get("facts_before"), ensure_ascii=False)!r})
if book and before is None and os.path.exists(facts._path(book)):
    os.remove(facts._path(book))
elif book and before is not None:
    facts.save(book, before)
frappe.set_user({USER!r})
if {params.get("session") or ""!r} and frappe.db.exists("Pearnly Assistant Session", {{"session_id": {params.get("session") or ""!r}}}):
    sessions.delete({params.get("session") or ""!r})
frappe.set_user("Administrator")
for record in {list((params.get("names") or {}).values())!r}:
    if frappe.db.exists(intake.DOCTYPE, record):
        frappe.delete_doc(intake.DOCTYPE, record, ignore_permissions=True, force=True)
frappe.db.commit()
print("{{}}")
""")
