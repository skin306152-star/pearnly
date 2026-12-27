"""流程用例：ERP LINE 上写账失败的单再点卡片「保存」，就再交一次（D-165，12-28 三星真机；原来只把旧的失败再说一遍）。造数据同
`line_mrerp_held_choice`（编造的连接与账套，不带凭据、不连网、不发 LINE、不调模型），导入那一步换成替身，真站点真库。

1. 出卡 → 点「保存」→ 导入失败（账号在别处登录）→ 这张停在失败；
2. 点【查看结果】、点「取消」：不重交；
3. 再点「保存」：同一张回到排队中、重新排上一次、清掉账号的「被踢」标记，不另存一张；
4. 结果不明的、写成了的再点「保存」：都不交。
"""
from __future__ import annotations

import erp_cc_guide_mrerp_lib as base
import line_mrerp_held_choice as held
import line_mrerp_setting as setting

TITLE = "ERP LINE 写账失败的单再点「保存」就再交一次；结果不明、写成了的不交，「取消」「查看结果」不交（12-28 D-165）"

prepare, steps, judge, cleanup = held.prepare, held.steps, held.judge, held.cleanup


def verify(lab, manifest, params, camera_code=None):
    uid, name = params["uid"], params["intake"]
    got = lab.python(manifest["site"], setting.CHART + setting.SEEN + held.QUIET + f"""
from pearnly_core import line_session
from pearnly_core.mrerp import kick_mark
from pearnly_core.mrerp.session import lock_key
from pearnly_erp_portal.express import push
from pearnly_erp_portal.integrations import handlers, line_flow, line_out, line_questions
from pearnly_erp_portal.mrerp import connection as connections, push as mr_push
frappe.set_user({base.USER!r})
setattr(frappe.local, line_out.USER, {uid!r})
line_session.set_session({uid!r}, line_flow.STATE, {{"direction": "purchase", "entry": "upload", "company": {params['company']!r}, "party": "@doc",
                         "is_paid": 0, "payment_method": ""}}, ttl_minutes=30)
frappe.db.commit()
lease = connections.lease({params['connection']!r})
account = lock_key(lease["system_url"], lease["username"])
state = lambda: frappe.db.get_value(push.PURCHASE, doc, ["ledger_state", "ledger_reason", "ledger_docnum"], as_dict=True)
queued, out = [], {{}}
def settle(**values):
    frappe.db.set_value(push.PURCHASE, doc, {{"ledger_needed": None, "ledger_docnum": None, "ledger_target": "mrerp", **values}}, update_modified=False)
    frappe.db.commit()
def tap(function, *args):
    before = len(queued)
    function({name!r}, "t", *args)
    frappe.db.commit()
    return {{"queued": len(queued) - before, **state()}}
one, two, three = line()
with one, two, three, quiet, mock.patch.object(mr_push, "dispatch", side_effect=lambda *a: queued.append(a)):
    line_questions.begin({uid!r}, [{name!r}])
    frappe.db.commit()
    handlers._save_card({name!r}, "t1")
    frappe.db.commit()
    doc = frappe.db.get_value("ERP LINE Intake", {name!r}, "purchase")
    settle(ledger_state="failed", ledger_reason="ERR_MRERP_ACCOUNT_IN_USE")
    kick_mark.mark(account)
    out["looked"] = tap(handlers._show_result)
    out["cancelled"] = tap(handlers._save_card, handlers.intake.cancel_card)
    out["marked"] = bool(kick_mark.state(account))
    out["again"] = tap(handlers._save_card)
    out["cleared"] = not kick_mark.state(account)
    out["twice"] = tap(handlers._save_card)
    settle(ledger_state="held", ledger_reason="mrerp.result_unknown: ERR_TECHNICAL")
    out["unknown"] = tap(handlers._save_card)
    settle(ledger_state="written", ledger_reason="", ledger_docnum="PG1")
    out["written"] = tap(handlers._save_card)
    settle(ledger_state="queued", ledger_reason="")
kick_mark.clear(account)
print(json.dumps({{**out, "doc": doc, "documents": frappe.db.count(push.PURCHASE, {{"company": {params['company']!r}}})}}, ensure_ascii=False, default=str))
""")
    params["docs"] = [got.get("doc")]
    failed = {"queued": 0, "ledger_state": "failed", "ledger_reason": "ERR_MRERP_ACCOUNT_IN_USE", "ledger_docnum": None}
    return [
        {"case": "点【查看结果】、点「取消」：不重交，状态不动", "seen": [got["looked"], got["cancelled"]], "ok": got["looked"] == got["cancelled"] == failed},
        {"case": "再点「保存」：同一张回到排队中、重新排一次，被踢标记清掉", "seen": got,
         "ok": got["marked"] and got["cleared"] and (got["again"]["queued"], got["again"]["ledger_state"], got["again"]["ledger_reason"] or "") == (1, "queued", "")},
        {"case": "接着又点一次：已在排队，不再排", "seen": got["twice"], "ok": got["twice"]["queued"] == 0 and got["twice"]["ledger_state"] == "queued"},
        {"case": "结果不明的、写成了的：不交", "seen": [got["unknown"], got["written"]],
         "ok": [got["unknown"]["queued"], got["unknown"]["ledger_state"], got["written"]["queued"], got["written"]["ledger_state"]] == [0, "held", 0, "written"]},
        {"case": "没有另存一张", "seen": got["documents"], "ok": got["documents"] == 1},
    ]
