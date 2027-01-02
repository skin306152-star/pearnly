"""流程用例：LINE 保存以后推 MR.ERP 停在「要人选」，直接在 LINE 里把题问出来，答完照原来的路径再写（12-27 三星真机）。ERP 与 Cowork 共用这一个
模块（登记表里各一行）：
- ERP（D-142）：公司第一次推 MR.ERP，导入菜单那时才读得到；原来只回「失败 · 待选择 · MR.ERP 导入菜单」+【编辑】，再点「保存」还是同一句；
- Cowork（D-138）：MR.ERP 里有同名的对方，导入那一步现读才知道；原来回「失败 · …相似…」，再点一次「保存」才出题。

造数据：同 `line_mrerp_setting`（编造的连接与账套，不带凭据、不连网、不发 LINE、不调模型）。ERP 的导入那一步换成替身，回「菜单要选」和读到的
菜单；Cowork 直接写成停下时票上的样子（原因、候选）。
1. ERP：出卡（不问菜单）→ 点「保存」→ 导入停下 → 回执那一步回的是菜单题，不是「失败」；点第二个 → 记在公司上、这张重新排上；
2. Cowork：回执那一步回的是对方题；点一个 → 照「保存」再推一次。
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cowork_mrerp_lib as mr  # noqa: E402
import erp_cc_guide_mrerp_lib as base  # noqa: E402
import line_mrerp_setting as setting  # noqa: E402

TITLE = "LINE 保存后推 MR.ERP 停在要人选：题直接在 LINE 里问出来，答完接着写（12-27 D-142 / D-138）"
MENU = "导入菜单"
PARTIES = [{"code": code, "name": "Flow MR seller", "tax_id": "0105561000046", "branch": "00000"} for code in ("OLD-1", "OLD-2")]

# 回执的计时线程不起（一个进程里跑完就退），三个点不发
QUIET = """
from pearnly_core.line_ui import receipt as line_receipt
line_receipt.Timer = lambda seconds, function: type("T", (), {"daemon": True, "start": lambda self: None})()
quiet = mock.patch("pearnly_core.line.start_loading", return_value=True)
"""


def prepare(lab, manifest):
    params = setting.prepare(lab, manifest)
    if params.get("cowork"):
        lab.python(manifest["site"], setting.CHART + f"""
from pearnly_core.mrerp.push import known_parties
from pearnly_cowork.connections import service as connections
connections.observe_mrerp_masters({params['connection']!r}, {mr.SET!r}, {{"suggested": {{"ap_account": "1000-01"}}, "parties": {{"suppliers": {PARTIES!r}}}}})
reason = known_parties.stop_reason({{"similar": False}}, "purchase")
frappe.db.set_value("Cowork OCR History", {params['ticket']!r}, {{"last_push_status": "manual", "last_push_reason": reason}}, update_modified=False)
frappe.db.commit()
print("{{}}")
""")
    else:
        # 菜单、主档都没读到过、刚读失败（没读过的会先读再问，D-301；读失败的照样出卡，保存后才停）；凭据是编造的，导入那一步换成替身
        lab.python(manifest["site"], f"""
frappe.db.set_value("ERP MRERP Connection", {params['connection']!r}, {{"menu_options": None, "master_options": None, "credential_username": "flow"}},
                    update_modified=False)
from pearnly_erp_portal.mrerp import choices as mr_choices
mr_choices.observe({params['connection']!r}, {base.SET!r}, None, None, error="ERR_LOGIN")
from frappe.utils.password import set_encrypted_password
set_encrypted_password("ERP MRERP Connection", {params['connection']!r}, frappe.generate_hash(length=12), "credential_password")
result = json.loads(frappe.db.get_value("ERP LINE Intake", {params['intake']!r}, "result"))
frappe.db.set_value("ERP LINE Intake", {params['intake']!r}, "result", json.dumps({{**result, "printed": {{"total": "107.00"}}}}, ensure_ascii=False), update_modified=False)
frappe.db.commit()
print("{{}}")
""")
    return params


def steps(params, camera_code=None):
    return []


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    return (_verify_cowork if params.get("cowork") else _verify_erp)(lab, manifest, params)


def _verify_cowork(lab, manifest, params):
    uid, ticket = params["uid"], params["ticket"]
    got = lab.python(manifest["site"], setting.CHART + setting.SEEN + QUIET + f"""
from pearnly_cowork.line import ask, save
frappe.set_user({mr.USER!r})
again = []
one, two, three = line()
with one, two, three, quiet:
    first = shown(save.resume({ticket!r}, {uid!r}))
    frappe.db.commit()
    twice = shown(save.resume({ticket!r}, {uid!r}))
    with mock.patch.object(save, "reply", side_effect=lambda name, token, **kw: again.append([name, kw])):
        ask.step({uid!r}, first[-1]["data"][0], "t1") if first and first[-1]["data"] else None
    frappe.db.commit()
# 第一次推才读到两个已关联的菜单、还没选过（同 ERP 那一半）：同样当场问
from pearnly_cowork.connections import service as connections
MR_PAGES["impaptran"] = [{{"idmenu": code, "label": "ซื้อ " + code, "linked": True}} for code in ("68", "454")]
connections.observe_mrerp_menus({params['connection']!r}, {mr.SET!r}, MR_PAGES)
frappe.db.set_value("Cowork OCR History", {ticket!r}, {{"last_push_status": "failed", "last_push_reason": "[ERR_MRERP_MENU_CHOICE_REQUIRED] impaptran"}}, update_modified=False)
frappe.db.commit()
menu = shown(save.resume({ticket!r}, {uid!r}))
frappe.db.commit()
kept = frappe.get_all("Cowork Express Choice", filters={{"connection": {params['connection']!r}, "kind": "party"}}, pluck="value", limit_page_length=5)
print(json.dumps({{"first": first, "twice": twice, "again": again, "menu": menu, "kept": kept, "failed": frappe._("Failed")}}, ensure_ascii=False, default=str))
""")
    first = got["first"]
    return [
        {"case": "回执回来的是对方题，不是「失败」", "seen": first,
         "ok": len(first) == 1 and len(first[0]["data"]) >= 3 and "OLD-1" in first[0]["text"] and got["failed"] not in first[0]["text"]},
        {"case": "再看一次结果还是这道题", "seen": got["twice"], "ok": [row["text"] for row in got["twice"]] == [row["text"] for row in first]},
        {"case": "第一次推才读到的导入菜单：同样当场问", "seen": got["menu"],
         "ok": len(got["menu"]) == 1 and MENU in got["menu"][0]["text"] and len(got["menu"][0]["data"]) == 3 and got["failed"] not in got["menu"][0]["text"]},
        {"case": "答了照「保存」再推这一张，答案记下", "seen": got, "ok": [row[0] for row in got["again"]] == [ticket] and got["kept"] == ["OLD-1"]},
    ]


def _verify_erp(lab, manifest, params):
    uid, name, site = params["uid"], params["intake"], manifest["site"]
    got = lab.python(site, setting.CHART + setting.SEEN + QUIET + f"""
from pearnly_core import line_session
from pearnly_erp_portal.express import push
from pearnly_erp_portal.integrations import handlers, line_cards, line_flow, line_out, line_questions
from pearnly_erp_portal.mrerp import push as mr_push
frappe.set_user({base.USER!r})
setattr(frappe.local, line_out.USER, {uid!r})
line_session.set_session({uid!r}, line_flow.STATE, {{"direction": "purchase", "entry": "upload", "company": {params['company']!r}, "party": "@doc",
                         "is_paid": 0, "payment_method": ""}}, ttl_minutes=30)
frappe.db.commit()
MR_PAGES["impaptran"] = [{{"idmenu": code, "label": "ซื้อ " + code, "linked": True}} for code in ("68", "454")]
stopped = {{"status": "failed", "reason": "[ERR_MRERP_MENU_CHOICE_REQUIRED] impaptran", "menus": MR_PAGES,
           "masters": {{**MR_FIELDS, "suggested": {{"ar_account": "1000-01", "ap_account": "1000-01"}}}}}}
state = lambda doc: frappe.db.get_value(push.PURCHASE, doc, ["ledger_state", "ledger_reason", "ledger_needed"], as_dict=True)
one, two, three = line()
with one, two, three, quiet, mock.patch.object(mr_push, "dispatch", return_value=None):
    card = shown(line_questions.begin({uid!r}, [{name!r}]))
    frappe.db.commit()
    handlers._save_card({name!r}, "t1")
    frappe.db.commit()
    doc = frappe.db.get_value("ERP LINE Intake", {name!r}, "purchase")
    with mock.patch("pearnly_core.mrerp.push.execute.execute", return_value=stopped):
        mr_push.run(push.PURCHASE, doc, push.document)
    held = state(doc)
    first = shown(line_cards.resume({name!r}, doc))
    frappe.db.commit()
    count = 0
    rows, seen = first, []
    while rows and rows[-1]["data"] and count < 6:   # 菜单两类、主档默认值：逐题点第二个（没有第二个点第一个）
        seen.append(rows[-1]["text"])
        options = [data for data in rows[-1]["data"] if "k=" in data]
        if not options:
            break
        before = len(sent)
        line_questions.answer({uid!r}, {base.USER!r}, options[min(1, len(options) - 1)], "t%d" % (count + 2))
        frappe.db.commit()
        rows, count = shown(sent[-1]) if len(sent) > before else [], count + 1
    after = state(doc)
menus = json.loads(frappe.db.get_value("ERP Company", {params['company']!r}, "mrerp_menus") or "{{}}")
print(json.dumps({{"card": card, "doc": doc, "held": held, "first": first, "asked": seen, "after": after, "menus": menus,
    "documents": frappe.db.count(push.PURCHASE, {{"company": {params['company']!r}}}), "failed": frappe._("Failed")}}, ensure_ascii=False, default=str))
""")
    params["docs"] = [got.get("doc")]
    first = got["first"] or []
    return [
        {"case": "出卡时没有菜单题（还没读到过菜单）", "seen": got["card"], "ok": len(got["card"]) == 1 and got["card"][0]["card"]},
        {"case": "导入那一步停在要人选", "seen": got["held"], "ok": (got["held"]["ledger_state"], got["held"]["ledger_reason"]) == ("held", "choice_needed:mrerp")},
        {"case": "回执回来的是菜单题，不是「失败」", "seen": first,
         "ok": len(first) == 1 and MENU in first[0]["text"] and len(first[0]["data"]) == 3 and got["failed"] not in first[0]["text"]},
        {"case": "答完重新排上同一张，不另存一张；选的菜单记在公司上", "seen": got,
         "ok": got["after"]["ledger_state"] == "queued" and got["documents"] == 1 and "454" in json.dumps(got["menus"])},
    ]


def cleanup(lab, manifest, params):
    if not params.get("cowork"):
        from erp_lib import void_documents

        docs = [name for name in params.get("docs") or () if name] or lab.python(manifest["site"], f"""
name = frappe.db.get_value("ERP LINE Intake", {params['intake']!r}, "purchase")
print(json.dumps([name] if name else []))
""")
        if docs:
            void_documents(lab, manifest["site"], docs)
    setting.cleanup(lab, manifest, params)
