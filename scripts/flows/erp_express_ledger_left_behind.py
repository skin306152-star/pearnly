"""流程用例：公司换了账本、或单据被人撤回以后，晚到的那一下不许改坏（12-28 D-170、D-171、D-172）。真站点真库，走产品函数；造数据同
`erp_express_answer_concurrency`（几张停在要人选的 Express 采购单），没有页面步骤，不连电脑、不连 MR.ERP。

1. D-172：乙还没答完，甲答完排了件、丙撤回：乙这时答完、或 CC 推单撞锁后标回排队，单仍是「已撤回」、没有写账件；人点【重试】才写，只有一件；
2. D-171：公司接着 Express，单据账本是 MR.ERP、停在要人选或还排着：答完、巡检都标「已断开」，不留在「录入中」；结果不明的不动；
3. D-170：写的时候接着 MR.ERP，回执到时公司已接 Express：「新建」换成的编码记在 MR.ERP 名下，Express 里照旧要答；对方档不挂那个编码。
"""
from __future__ import annotations

from unittest import mock

import erp_express_answer_concurrency as base

TITLE = "ERP 换了账本、撤回以后晚到的一下：撤回的不重写，留在 MR.ERP 的单标已断开，编码不记到另一种账本名下（12-28 D-170 / D-171 / D-172）"
cleanup = base.cleanup
DOCS = {"back": 1, "left": 3}


def prepare(lab, manifest):
    with mock.patch.object(base, "DOCS", DOCS):
        return base.prepare(lab, manifest)


def steps(params, camera_code=None):
    return []


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    back, left = params["made"]["back"][0], [item["doc"] for item in params["made"]["left"]]
    lab.keep_fields(manifest["site"], "ERP Company", params["company"], ["mrerp_connection"])  # 下面临时改一下；中途出错也由框架还原
    got = lab.python(manifest["site"], f"""
from pearnly_core.express_rules.push import choices as rules
from pearnly_erp_portal.express import book_match, api, choices, precheck, push, withdraw
from pearnly_erp_portal.mrerp import push as mr_push
frappe.set_user({base.ADMIN!r})
co, back, left = {params['company']!r}, {back['doc']!r}, {left!r}
def state(name):
    row = frappe.db.get_value(push.PURCHASE, name, ["ledger_state", "ledger_reason", "ledger_job"], as_dict=True)
    live = frappe.get_all("Pearnly CC Job", filters={{"source_doctype": push.PURCHASE, "source_name": name, "status": ["!=", "cancelled"]}}, pluck="name")
    waits = push.contracts.QUEUED_PERSON_WAITS   # 站点上没有开着的电脑时，排着的单会带上「等电脑」的原因：看前面跑过哪些流程，不归这里管
    return [row.ledger_state, "" if row.ledger_reason in waits else row.ledger_reason or "", len(live)]
out = {{}}
# 1
api.answer(push.PURCHASE, back, json.dumps({back['answers']!r}))
out["answered"] = state(back)
withdraw.pull_back(push.PURCHASE, back, push.contracts.WITHDRAWN)
frappe.db.commit()
out["taken"] = state(back)
out["late"] = [push.requeue_answered(push.PURCHASE, back), precheck.resume(co, ["P:" + back])]
frappe.db.commit()
out["still"] = state(back)
out["requeued"] = [push.requeue(push.PURCHASE, back), *state(back)]   # CC 对话推单撞上撤回的锁、整笔回滚以后
api.retry(push.PURCHASE, back)
out["retried"] = state(back)
# 2
for name, (was, reason) in zip(left, (("held", "choice_needed:mrerp"), ("queued", ""), ("held", "mrerp.result_unknown: ERR_TECHNICAL"))):
    frappe.db.set_value(push.PURCHASE, name, {{"ledger_state": was, "ledger_reason": reason, "ledger_needed": None, "ledger_target": "mrerp"}}, update_modified=False)
frappe.db.commit()
out["asks"] = precheck.held_for_choice(push.PURCHASE, left[0])
api.answer(push.PURCHASE, left[0], json.dumps([{{"kind": "party", "subject": "flow-old", "value": "V1"}}]))
out["remembered"] = frappe.db.count(choices.CHOICE, {{"company": co, "subject": "flow-old"}})
frappe.db.commit()
out["answered_left"] = state(left[0])
was = frappe.db.get_value("ERP Company", co, "mrerp_connection")
frappe.db.set_value("ERP Company", co, "mrerp_connection", was or "flow", update_modified=False)  # 接过 MR.ERP 的公司（巡检只看有这种公司的站点）
frappe.db.commit()
mr_push.poll()
frappe.db.set_value("ERP Company", co, "mrerp_connection", was, update_modified=False)
frappe.db.commit()
out["left"] = [state(name) for name in left]
# 3
subject = rules.supplier_subject("purchase", "", "flow late " + {params['tag']!r})
choices.remember(co, "party", subject, rules.NEW, book="flow-mrerp")
row = choices._name(co, "party", subject, "flow-mrerp")
frappe.db.set_value(choices.CHOICE, row, "ledger", "mrerp")   # 接着 MR.ERP 时答的：记在那本账套名下，现在这一本里不算
out["replaced"] = [choices.replace(co, "party", subject, rules.NEW, "V-7", "express", "flow-mrerp"), choices.replace(co, "party", subject, rules.NEW, "V-7", "mrerp", "flow-mrerp")]
out["kept"] = [*frappe.db.get_value(choices.CHOICE, row, ["value", "ledger"]), choices.chosen(co, "party", subject, book_match.answer_key(co))]
supplier = frappe.db.get_value(push.PURCHASE, left[1], "supplier")
before = frappe.db.get_value("ERP Supplier", supplier, "express_code") or ""
push.link_party(push.PURCHASE, left[1], co, "V-7", "mrerp")
out["code"] = [before, frappe.db.get_value("ERP Supplier", supplier, "express_code") or ""]
frappe.delete_doc(choices.CHOICE, row, force=True, ignore_permissions=True)
frappe.db.commit()
print(json.dumps(out, ensure_ascii=False, default=str))
""")
    gone = ["detached", "mrerp.disconnected", 0]
    return [
        {"case": "答完排了件，撤回后没有件", "saved": [got["answered"], got["taken"]], "ok": got["answered"] == ["queued", "", 1] and got["taken"] == ["held", "express.withdrawn", 0]},
        {"case": "D-172：别人这时才答完，单仍是已撤回、没有件", "saved": [got["late"], got["still"]], "ok": got["late"] == [False, []] and got["still"] == got["taken"]},
        {"case": "D-172 同类：CC 推单撞锁后标回排队，也不盖回撤回的", "saved": got["requeued"], "ok": got["requeued"] == [False, *got["taken"]]},
        {"case": "人点【重试】才写，只有一件", "saved": got["retried"], "ok": got["retried"] == ["queued", "", 1]},
        {"case": "D-171：不再出题；硬答也不记，标已断开", "saved": [got["asks"], got["answered_left"], got["remembered"]],
         "ok": got["asks"] is False and got["answered_left"] == gone and got["remembered"] == 0},
        {"case": "巡检把排着的也标出来，结果不明的不动", "saved": got["left"], "ok": got["left"] == [gone, gone, ["held", "mrerp.result_unknown: ERR_TECHNICAL", 0]]},
        {"case": "D-170：只有写成的那种账本改得动，编码记在它名下，Express 里照旧要答", "saved": [got["replaced"], got["kept"]],
         "ok": got["replaced"] == [False, True] and got["kept"] == ["V-7", "mrerp", ""]},
        {"case": "对方档不挂另一种账本的编码", "saved": got["code"], "ok": got["code"][0] == got["code"][1]},
    ]
