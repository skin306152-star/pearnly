"""写入时才停在要人选的票回到原来那张引导卡（D-70，12-24）：ERP 版 CC 直写采购，写进 MR.ERP 与写进本地 Express 各一条流程，共用这里。

造数据与会话照 `erp_cc_guide_mrerp_lib` / `erp_cc_guide_direct_lib`；第一次写入在服务端替人走完（出题照推荐或第一项答、确定），
后台写账在备数的进程里做，停在「要人选」：
- MR.ERP：公司刚接上、导入菜单与默认值从没读回来过，开始前问不出来 → 导入那一刻读到了、要选（`mrerp.push._conclude`，真代码；不连网）；
- Express：票上是新物料、账套有两个合格的存货科目组；确定之后把这次记住的选择清掉 → 写账准备停在要选（`express.push.send`，真代码）。
之后全在页面上：打开对话 → 同一张卡转回出题、问停下的那几项 → 复核卡（这张票能写）→ 确定 → 结果卡。
verify：没有多出第二张单；这张重新交去写账，不再停在要人选。
"""
from __future__ import annotations

DRIVE = '''
from pearnly_core.assistant.guide import run
from pearnly_erp_portal.express import choices, push
from pearnly_erp_portal.mrerp import choices as mr_choices, contracts as mr_contracts, push as mr_push

def drive(name):
    """替人走到确定：逐轮把卡上的题照推荐或第一项答掉。"""
    for _ in range(8):
        now = run.view_of(name)
        if now["stage"] != "asking":
            break
        given = []
        for question in now["card"]["questions"]:
            options = question.get("options") or []
            hit = next((o for o in options if o.get("recommended")), options[0] if options else None)
            if hit:
                given.append({"key": question["key"], "value": hit["code"]})
        run.answer(name, {"answers": given}, now["version"])
        frappe.db.commit()
    now = run.view_of(name)
    return run.confirm(name, now["version"], (now.get("review") or {}).get("seen"))
'''


def made(params, doctype):
    return f"""
row = frappe.db.get_value("ERP LINE Intake", {params['intake']!r}, ["purchase", "sales_document"], as_dict=True)
name = row.purchase or row.sales_document
"""


def judge(params, results):
    by = {r.get("step"): r.get("value") or {} for r in results}
    asked, review, done = (by.get(k) or {} for k in ("题卡", "复核", "确定"))
    doc = params["doc_id"]
    return [
        {"case": "备数：第一次写入停在要人选", "seen": params.get("stopped"),
         "ok": (params.get("stopped") or {}).get("ledger_state") == "held"
         and str((params.get("stopped") or {}).get("ledger_reason") or "").startswith("choice_needed")},
        {"case": "打开对话：同一张卡转回出题，问停下的那几项，逐题点完没有卡住", "seen": asked,
         "ok": bool(asked.get("asked")) and not asked.get("stuck")},
        {"case": "复核卡：这张票列着、确定那一下能点，没有「无法写入」", "seen": review,
         "ok": [d.get("doc") for d in review.get("docs") or []] == [doc] and not any(d.get("blocking") for d in review.get("docs") or [])
         and bool(review.get("enabled")) and "无法写入" not in (review.get("text") or "")},
        {"case": "再确定：结果卡列这一张", "seen": done, "ok": done.get("status") == "done" and [r.get("doc") for r in done.get("rows") or []] == [doc]},
    ]


def verify(lab, manifest, params, doctype):
    got = lab.python(manifest["site"], made(params, doctype) + f"""
import time
for _ in range(20):
    frappe.db.rollback()
    now = frappe.db.get_value({doctype!r}, name, ["ledger_state", "ledger_reason", "ledger_job", "ledger_needed"], as_dict=True)
    if not str(now.ledger_reason or "").startswith("choice_needed"):
        break
    time.sleep(1)
same = frappe.get_all({doctype!r}, filters={{"company": {params['company']!r}, "creation": [">=", {params['began']!r}]}}, pluck="name", limit_page_length=5)
print(json.dumps({{"name": name, "first": {params['document']!r}, "now": now, "same": same}}, default=str))
""")
    now = got.get("now") or {}
    return [
        {"case": "还是原来那一张 ERP 单，没有多出第二张", "seen": got, "ok": got["name"] == got["first"] and got["same"] == [got["name"]]},
        {"case": "答完再确定：这张重新交去写账，不再停在要人选", "seen": now,
         "ok": not str(now.get("ledger_reason") or "").startswith("choice_needed") and not now.get("ledger_needed")},
    ]
