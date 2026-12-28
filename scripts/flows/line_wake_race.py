"""流程用例：LINE 点「保存」以后立刻有结论的单，结论不论落在登记等待的前面、中间还是后面，都当场回，不干等到第 55 秒的「录入中」
（12-28 三星真机 D-198）。ERP 与 Cowork 共用这一个模块（登记表里各一行）。

造数据同 `line_mrerp_held_choice`（编造的连接与账套，不带凭据、不连网、不发 LINE、不调模型）；时刻怎么摆见 `line_wake_race_lib`。
- ERP：单据的账本栏由产品自己的 `express.push._set` / `mrerp.push._set` 写成停下、失败、写成、等人处理；
- Cowork：票的推送状态写成失败、成功，走产品自己的通知（`push_state._announce`）；另有「在等科目表读完」的那种等待。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cowork_mrerp_lib as mr  # noqa: E402
import erp_cc_guide_mrerp_lib as base  # noqa: E402
import line_mrerp_held_choice as held  # noqa: E402
from line_wake_race_lib import RACE, TIMES, told_once  # noqa: E402

TITLE = "LINE 保存后立刻有结论的单当场回结果，不干等到「录入中」（12-28 D-198）"

prepare, steps, judge, cleanup = held.prepare, held.steps, held.judge, held.cleanup


def verify(lab, manifest, params, camera_code=None):
    return (_verify_cowork if params.get("cowork") else _verify_erp)(lab, manifest, params)


def _verify_erp(lab, manifest, params):
    uid, name = params["uid"], params["intake"]
    got = lab.python(manifest["site"], RACE + f"""
from pearnly_core import line_session
from pearnly_erp_portal.express import contracts, push
from pearnly_erp_portal.integrations import handlers, line_cards, line_flow, line_out, line_questions
from pearnly_erp_portal.mrerp import push as mr_push
frappe.set_user({base.USER!r})
setattr(frappe.local, line_out.USER, {uid!r})
line_session.set_session({uid!r}, line_flow.STATE, {{"direction": "purchase", "entry": "upload", "company": {params['company']!r}, "party": "@doc",
                         "is_paid": 0, "payment_method": ""}}, ttl_minutes=30)
frappe.db.commit()
saving = lambda: handlers._save_card({name!r}, "t1")
with mock.patch("pearnly_core.line.reply_or_push", return_value=True), mock.patch("pearnly_core.line.reply", return_value=True), \\
        mock.patch.object(mr_push, "dispatch", return_value=None), mock.patch("pearnly_core.line.start_loading", return_value=True):
    line_questions.begin({uid!r}, [{name!r}])
    frappe.db.commit()
document = lambda: frappe.db.get_value("ERP LINE Intake", {name!r}, "purchase")
stopped = {{"ledger_state": contracts.HELD, "ledger_reason": "express.printed_total_mismatch"}}
out = {{}}
with mock.patch.object(mr_push, "dispatch", return_value=None):
    out["save"] = [race("before", saving, lambda: push._set(push.PURCHASE, document(), stopped))]
doc = document()
kinds = {{
    "stopped": (push._set, stopped),
    "mrerp_stopped": (mr_push._set, stopped),
    "failed": (mr_push._set, {{"ledger_state": contracts.FAILED, "ledger_reason": "ERR_MRERP_ACCOUNT_IN_USE"}}),
    "unknown": (push._set, {{"ledger_state": contracts.HELD, "ledger_reason": "mrerp.result_unknown: ERR_TECHNICAL"}}),
    "needs_person": (push._set, {{"ledger_state": contracts.HELD, "ledger_reason": sorted(contracts.NEEDS_PERSON_WAIT)[0]}}),
    "offline": (push._set, {{"ledger_state": contracts.QUEUED, "ledger_reason": sorted(contracts.QUEUED_PERSON_WAITS)[0]}}),
    "written": (push._set, {{"ledger_state": contracts.WRITTEN, "ledger_reason": "", "ledger_docnum": "PG1"}}),
}}
for kind, (write, values) in kinds.items():
    out[kind] = []
    for when in {TIMES!r}:
        frappe.db.set_value(push.PURCHASE, doc, {{"ledger_state": contracts.QUEUED, "ledger_reason": "", "ledger_docnum": None, "ledger_needed": None}},
                            update_modified=False)
        frappe.db.commit()
        intake = frappe.get_doc("ERP LINE Intake", {name!r})
        out[kind].append(race(when, lambda: handlers._await(intake, "t-" + when, doc), lambda: write(push.PURCHASE, doc, values)))
frappe.db.set_value(push.PURCHASE, doc, {{"ledger_state": contracts.QUEUED, "ledger_reason": "", "ledger_docnum": None}}, update_modified=False)
frappe.db.commit()
entering = line_cards.entering(frappe.get_doc("ERP LINE Intake", {name!r}))["text"]
print(json.dumps({{"doc": doc, "out": out, "entering": entering, "broken": broken}}, ensure_ascii=False, default=str))
""")
    params["docs"] = [got.get("doc")]
    return [{"case": "第二条连接没出错", "seen": got["broken"], "ok": not got["broken"]},
            *({"case": f"{kind}：各个时刻都当场回一次结论", "seen": rows, "ok": told_once(rows, {got["entering"]})}
              for kind, rows in got["out"].items())]


def _verify_cowork(lab, manifest, params):
    uid, ticket = params["uid"], params["ticket"]
    got = lab.python(manifest["site"], RACE + f"""
from pearnly_cowork.history import push_state
from pearnly_cowork.line import save
frappe.set_user({mr.USER!r})
TICKET = "Cowork OCR History"
def put(**values):
    frappe.db.set_value(TICKET, {ticket!r}, {{"last_push_reason": "", "last_push_record": None, **values}}, update_modified=False)
def handed(*args):
    put(last_push_status="pending")
    frappe.db.commit()
    return {{}}, save._outcome({ticket!r})
def land(**values):
    put(**values)
    push_state._announce({ticket!r})
out = {{}}
tapped = lambda: save.reply({ticket!r}, "t")
with mock.patch.object(save, "_line_user", return_value={uid!r}), mock.patch.object(save, "_save", side_effect=handed):
    for kind, values in {{"failed": {{"last_push_status": "failed", "last_push_reason": "ERR_MRERP_ACCOUNT_IN_USE"}},
                         "success": {{"last_push_status": "success"}}}}.items():
        out[kind] = [race(when, tapped, lambda: land(**values)) for when in {TIMES!r}]
# 在等科目表读完：读完的那一刻摆在各个时刻；读完以后接着保存，这里保存回一句停下的原因
read = []
def waiting(name, cancel=False):
    frappe.db.commit()
    if frappe.db.get_value(TICKET, name, "last_push_reason") == "read":
        return {{"stop": "stopped"}}, {{"type": "text", "text": "stopped"}}
    return {{"wait": 1, "connection": {params['connection']!r}}}, {{"type": "text", "text": "reading"}}
def read_done():
    put(last_push_status="", last_push_reason="read")
    line_receipt.wake_topic("cowork:refresh:" + {params['connection']!r})
with mock.patch.object(save, "_line_user", return_value={uid!r}), mock.patch.object(save, "_save", side_effect=waiting), \\
        mock.patch.object(save, "_taken_since", return_value=None), mock.patch.object(save, "taken_back", return_value=""):
    out["reading"] = []
    for when in {TIMES!r}:
        put(last_push_status="")
        frappe.db.commit()
        out["reading"].append(race(when, tapped, read_done))
put(last_push_status="")
frappe.db.commit()
print(json.dumps({{"out": out, "entering": save._entering({ticket!r})["text"], "broken": broken}}, ensure_ascii=False, default=str))
""")
    return [{"case": "第二条连接没出错", "seen": got["broken"], "ok": not got["broken"]},
            *({"case": f"{kind}：各个时刻都当场回一次结论", "seen": rows, "ok": told_once(rows, {got["entering"], "reading"})}
              for kind, rows in got["out"].items())]
