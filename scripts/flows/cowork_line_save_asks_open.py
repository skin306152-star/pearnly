"""流程用例：Cowork LINE 卡片「保存」时还要人选，在 LINE 里接着问，答完照常保存（D-116，12-25；同 ERP D-115：原来只回「需要选择」+【编辑】）。

造数据沿用 `cowork_operator_lib`（换成本流程自己的连接名、账套键与公司税号，同 `cowork_line_face_stop`）：一张进项税票，科目与付款方式
都按这家卖方记住了——出卡时没有题。出卡以后撤掉记住的付款方式（同别处改了记忆），保存时才判出要人选。
在站点里照 LINE 回调的调法走（`line.save.reply` → 出题器的按钮 `line.ask.step`），LINE 的回复与等回执在脚本里截下、不连 LINE：
- 点保存：回的是付款方式那道题，不是「需要选择」+【编辑】；这时没有推送；
- 点第一个选项（Credit）：照卡片「保存」同一条存，回保存那一步的话（实验栈没有写账电脑，同直接点保存回「没有能写的电脑」），付款方式重新记住；
  会话里没有在问的票。
不连 Express、不发 LINE、不调模型。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cowork_operator_lib import BASE, CLEANUP, LABEL, TAX  # noqa: E402

TITLE = "Cowork LINE 卡片保存时还要人选（出卡后才有）：在 LINE 里接着问，答完照常保存（12-25 D-116）"
MY_LABEL = "Flow line save asks"
MY_TAX = "0994000777061"  # 合成公司的税号（实验室专用）
SELLER = "0107561000013"  # 编造（同 cowork_line_face_stop）

LINE = """
from unittest import mock
from pearnly_cowork.line import ask, save
def captured(run):
    sent, waits = [], []
    grab = lambda messages: sent.append([m for m in messages if isinstance(m, dict)]) or True
    with mock.patch("pearnly_core.line.reply", side_effect=lambda token, messages: grab(messages)), \\
            mock.patch("pearnly_core.line.reply_or_push", side_effect=lambda to, messages, token="", **kw: grab(messages)), \\
            mock.patch("pearnly_core.line.push", side_effect=lambda to, messages, **kw: grab(messages)), \\
            mock.patch("pearnly_core.line_ui.receipt.start", side_effect=lambda key, to, token, fallback, **kw: waits.append(
                [key, token, [m.get("text") for m in fallback]]) or True), \\
            mock.patch.object(save, "_line_user", return_value=UID):
        run()
    return sent, waits
"""


def _mine(snippet: str) -> str:
    return (snippet.replace(LABEL, MY_LABEL).replace("FLOWOP", "FLOWSA").replace("flowop", "flowsa")
            .replace(TAX, MY_TAX))


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    return {**lab.python(manifest["site"], _mine(CLEANUP + BASE) + f"""
fields = {{"direction": "purchase", "seller_name": "Flow seller", "seller_tax": {SELLER!r}, "buyer_tax": {MY_TAX!r},
          "buyer_name": "Flow Operator Co", "subtotal": "100", "vat": "7", "total_amount": "107", "date": period + "-01",
          "document_type": "tax_invoice", "doc_kind": "tax_invoice", "invoice_number": "FLOW-SA-{tag}"}}
pages = [{{"page_index": 1, "fields": fields}}]
made = storage.create_recognized(ws, pages, uuid4().hex, source="cowork_line", confidence="high", ai_raw=pages)
name = made["name"]
storage.set_push_targets([name], conn["name"], "FLOWSA", "express")
frappe.db.commit()
for kind, value in (("account", "5300"), ("payment", "credit")):
    application.save_choices(name, conn["name"], "FLOWSA", json.dumps([
        {{"kind": kind, "subject": "purchase|{SELLER}", "value": value, "label": "Flow seller"}}]))
    frappe.db.commit()
from pearnly_cowork.line import ask
payload, ticket, messages = {{}}, {{"name": name, "card": {{"target": "Express"}}}}, []
asking = bool(ask._start(payload, ticket, messages))
frappe.db.rollback()
# 出卡以后撤掉记住的付款方式（同别处改了记忆）：保存时才判出要人选
# （产品自己的删法 `push.choices.forget`，同主档页删一条记忆）
from pearnly_cowork.push import choices as remembered
sets = frappe.get_all("Cowork Express Choice", filters={{"connection": conn["name"], "kind": "payment", "subject": "purchase|{SELLER}"}},
                      pluck="account_set")
gone = remembered.forget(conn["name"], sets, "payment", ["purchase|{SELLER}"])
frappe.db.commit()
print(json.dumps({{"connection": conn["name"], "name": name, "asked_at_card": asking, "gone": gone, "uid": "U-flow-sa-" + {tag!r}}}, default=str))
"""), "cases": []}


def steps(params, camera_code=None):
    return []


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"UID = {params['uid']!r}\n" + LINE + f"""
frappe.set_user("admin@cowork.regression")
from pearnly_core import line_session
from pearnly_cowork.line import flow
name, uid = {params['name']!r}, {params['uid']!r}
out = {{}}
sent, waits = captured(lambda: save.reply(name, "flow-token-1"))
frappe.db.commit()
first = sent[-1][-1] if sent and sent[-1] else {{}}
options = [item["action"] for item in (first.get("quickReply") or {{}}).get("items") or ()]
out["first"] = {{"text": first.get("text") or "", "options": [o.get("label") for o in options],
                "edit": any(o.get("type") == "uri" for o in options)}}
out["pushed_after_first"] = frappe.db.get_value("Cowork OCR History", name, "last_push_status") or ""
pick = next((o for o in options if o.get("type") == "postback"), None)
out["picked"] = bool(pick)
if pick:
    sent2, waits2 = captured(lambda: ask.step(uid, pick["data"], "flow-token-2"))
    frappe.db.commit()
    out["second"] = [[m.get("text") or m.get("type") for m in batch] for batch in sent2]
    out["waits"] = waits2
out["pushed"] = frappe.db.get_value("Cowork OCR History", name, "last_push_status") or ""
out["remembered"] = frappe.db.get_value("Cowork Express Choice", {{"connection": {params['connection']!r}, "kind": "payment", "subject": "purchase|{SELLER}"}}, "value")
state = (flow.choices(uid).get("tickets") or {{}})
out["current"] = state.get("current")
line_session.clear_session(uid)
frappe.db.commit()
print(json.dumps(out, ensure_ascii=False, default=str))
""")
    first = got.get("first") or {}
    return [
        {"case": "准备：出卡时没有题（付款方式记住了），撤掉记忆后保存时才要人选", "seen": params,
         "ok": params.get("asked_at_card") is False and params.get("gone", 0) >= 1},
        {"case": "点保存：回的是付款方式那道题，不是「需要选择」+【编辑】；这时没有推送", "seen": got,
         "ok": len(first.get("options") or []) >= 2 and not first.get("edit") and not got.get("pushed_after_first")},
        # 实验栈没有能写这本账套的电脑：卡片「保存」在这里回「没有能写的电脑」那句（同直接点保存），所以看的是回的是保存那一步的话
        {"case": "答完：照卡片「保存」同一条存（回的是保存那一步的话，不是卡、不再问），付款方式重新记住；会话里没有在问的票", "seen": got,
         "ok": got.get("picked") is True and len(got.get("second") or []) == 1 and len(got["second"][0]) == 1
         and got["second"][0][0] not in ("flex", first.get("text")) and got.get("remembered") == "credit" and not got.get("current")},
    ]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], _mine(CLEANUP) + "\nprint(json.dumps(cleanup()))")
