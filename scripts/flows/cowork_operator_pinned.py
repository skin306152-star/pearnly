"""流程用例：Cowork 代录单只到发起的那台电脑（用户 10-16「谁的活谁的电脑做」；12-22 真机：同一本账套挂在两台测试机上，单子落到另一台）。

实验栈里没有真的 CC 桌面版：电脑沿用 `cowork_office_writer.py` 的造法（每台带自己的设备密钥登记、按心跳真实入口报够得到同一本
FLOWOP）。B 登录两台（one 的 CC 窗口开着他的对话页，two 是他另一台）、同事 A 一台，都在线。B 开一段代录对话，走交单正式入口
（`express_operator.api.hand_in`）：

1. 一次交两张：推送记录都钉在 one；two、A 那台来领都空手；one 依次领到两张。任务记下 one。
2. one 关着再交一张（另一段代录对话）：照样钉在 one、排着；two、A 那台领不到；任务状态给出在等的电脑名称；one 一上线就领到。
3. 从浏览器发起（他最后在用的页面不在任何一台 CC 里）、one 关着：钉在他在线的 two。
4. 从浏览器发起、他两台都关着：钉在他上次录单的 two、排队等它，同事 A 那台在线也领不到；two 上线就领。
5. 每台电脑各配一条连接，同事那条上是另一本账：同事那台在线、他的都关着，票上原来指着同事那条、对话选他那条上的账套，仍写进他那一处；
   他那台上线领走、回执成功，推送记录与任务都收尾。对话选的是只在同事那条上的那本：当场说没有能写的电脑，不给同事。
6. 被钉的电脑在 CC 里断开：排着的那张转人工、不给同事；重交钉到他自己的另一台，录完收尾。

7. 上线迁移（12-22 代录不含云端）：排着队时这本账的电脑都成了云端的 → 没领走的撤回、票回到没推、任务收尾写原因；代录不再钉、不再出这本。

没有页面步骤、不调模型。cleanup 按连接删掉造的数据、对话、任务与电脑。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cowork_office_writer import A, B, DEVICES, SEED  # noqa: E402
from cowork_operator_lib import CLEANUP, LABEL  # noqa: E402

TITLE = "Cowork 代录单只到发起的那台电脑：同一本账套挂两台时另一台与同事的都领不到，那台关着就排队等、说明在等哪台；从浏览器发起用他自己的电脑、都关着也不让同事替"

TASKS = f'''
def drop_tasks():
    from pearnly_core.assistant import sessions
    from pearnly_core.express_operator import tasks
    frappe.set_user({B!r})
    for name, sid in frappe.get_all(tasks.DOCTYPE, filters={{"owner": {B!r}, "company_title": "Flow Operator Co"}}, fields=["name", "session_id"],
                                    as_list=True, limit_page_length=50):
        frappe.db.set_value(tasks.DOCTYPE, name, "status", "stopped")
        if sid and frappe.db.exists("Pearnly Assistant Session", {{"session_id": sid}}):
            sessions.delete(sid)
    frappe.db.commit()
'''


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    out = lab.python(manifest["site"], CLEANUP + TASKS + "drop_tasks()\n" + SEED + f"""
from datetime import timedelta
from pearnly_core.assistant import attention, sessions
from pearnly_core.express_operator import api, products, tasks
from pearnly_cowork.companion import receipt_auth, transport
tokens, held = {{}}, {{}}
def seen(machine, online):
    frappe.db.set_value(credentials.DOCTYPE, machine["machine"].credential_id, "last_seen_at",
                        frappe.utils.now_datetime() - timedelta(hours=0 if online else 1), update_modified=False)
    frappe.db.commit()
def take(machine):
    got = transport.lease(machine["machine"], {{}})
    frappe.db.commit()
    held[machine["device"]] = [job.get("log_id") for job in (got.get("jobs") or [])]
    return [job.get("history_id") for job in (got.get("jobs") or [])]
def done(machine):
    for handle in held.pop(machine["device"], []):
        context = receipt_auth.authenticate(tokens[machine["machine"].credential_id], handle)
        transport.acknowledge(context, {{"log_id": handle, "result": "success"}})
        frappe.db.commit()
def start(*numbers, ledger=None):
    frappe.set_user({B!r})
    names = [recognized(number) for number in numbers]
    made = sessions.create(project=company["id"], period=period, mode="operator", ledger=ledger)
    frappe.db.commit()
    handed = api.hand_in(company["id"], made["task"], names)
    frappe.db.commit()
    records = [frappe.db.get_value("Cowork OCR History", name, "last_push_record") for name in names]
    out = {{"docs": names, "results": handed.get("results"), "task": tasks.read(made["task"])["computer"], "task_name": made["task"],
            "routes": [frappe.db.get_value("Cowork Push Record", record or "", "route_device") for record in records]}}
    out["waiting"] = products.waiting_on(company["id"], {B!r}, out["task"])
    frappe.set_user({A!r})
    return out
one, two, office = computer([{B!r}]), computer([{B!r}]), computer([{A!r}])
frappe.db.set_value({DEVICES!r}, one["device"], "page_device", "flow-page-one", update_modified=False)
frappe.db.commit()
frappe.cache.set_value(attention.LAST + {B!r}, "flow-page-one", expires_in_sec=600)
result = {{"devices": {{"one": one["device"], "two": two["device"], "office": office["device"]}}}}
# 1. 两台都在线：两张都只到 one
first = start("FLOW-PIN-{tag}-1", "FLOW-PIN-{tag}-2")
claims = [["two", take(two)], ["office", take(office)], ["one", take(one)]]
done(one)
claims += [["two", take(two)], ["office", take(office)], ["one", take(one)]]
done(one)
result["both"] = {{**first, "claims": claims}}
# 2. one 关着：排队等它，不外流；上线就领
seen(one, False)
waiting = start("FLOW-PIN-{tag}-3")
claims = [["two", take(two)], ["office", take(office)]]
seen(one, True)
claims.append(["one", take(one)])
done(one)
result["off"] = {{**waiting, "claims": claims}}
# 3. 浏览器发起、one 关着：他在线的 two
frappe.cache.set_value(attention.LAST + {B!r}, "flow-page-browser", expires_in_sec=600)
seen(one, False)
browser = start("FLOW-PIN-{tag}-4")
result["browser"] = {{**browser, "claims": [["office", take(office)], ["two", take(two)]]}}
done(two)
# 4. 两台都关着：不让同事替
seen(two, False)
dark = start("FLOW-PIN-{tag}-5")
claims = [["office", take(office)]]
seen(two, True)
claims.append(["two", take(two)])
result["dark"] = {{**dark, "claims": claims}}
done(two)
# 5. 每台电脑各配一条连接：同事那台在另一条连接上在线、他的都关着，也写进他那一处；只看同事那条连接时说没有能写的电脑
seen(two, False)
first_conn = conn
conn = connections.configure(ws, "express", uuid4().hex, {LABEL!r}, conf, users=[{A!r}, {B!r}])
frappe.db.commit()
colleague = computer([{A!r}], uid="f10f0069-00000002")  # 另一本：同一个文件号两条连接报的是同一本，见 `cowork_one_book_two_computers.py`
places = [(conn["name"], "flowop"), (first_conn["name"], "flowop")]
other = frappe.get_doc("Cowork ERP Connection", conn["name"])
result["places"] = {{"writers": pool.writers(other, "flowop"), "colleague": colleague["device"],
                    "mine": pool.operating_place(places, {B!r}), "none": pool.operating_place(places, "nobody@cowork.regression"),
                    "alone": pool.pin(other, "flowop", {B!r}), "phone": pool.pin(other, "flowop", "nobody@cowork.regression"),
                    "first": first_conn["name"]}}
def ended(started):
    record = frappe.db.get_value("Cowork OCR History", started["docs"][0], "last_push_record")
    frappe.set_user({B!r})
    task = tasks.settle(started["task_name"])
    frappe.db.commit()
    frappe.set_user({A!r})
    row = frappe.db.get_value("Cowork Push Record", record or "", ["connection", "status", "reason", "route_device", "written_by_device"], as_dict=True) or {{}}
    return {{**row, "task": task["status"]}}
from pearnly_cowork.companies import service as company_service
books = company_service.listed_books(company_service.get(company["id"]), None)
ledgers = {{place[0]: book["identity"] for book in books for place in book.get("places") or []}}
foreign = start("FLOW-PIN-{tag}-8", ledger=ledgers[conn["name"]])
result["foreign"] = {{**foreign, "claims": [["office", take(office)], ["colleague", take(colleague)]]}}
split = start("FLOW-PIN-{tag}-6", ledger=ledgers[first_conn["name"]])
claims = [["office", take(office)], ["colleague", take(colleague)]]
seen(two, True)
claims.append(["two", take(two)])
done(two)
result["split"] = {{**split, "claims": claims, "end": ended(split)}}
# 6. 被钉的那台在 CC 里断开：转人工、不给同事；重交钉他自己的另一台
seen(two, False)
left = start("FLOW-PIN-{tag}-7", ledger=ledgers[first_conn["name"]])
credentials.leave(two["machine"])
frappe.db.commit()
stopped = ended(left)
claims = [["office", take(office)], ["colleague", take(colleague)]]
frappe.set_user({B!r})
from pearnly_core.transaction import conflicts
conflicts.attempt(tasks.answer, left["task_name"], left["docs"][0], [])  # 同页面接口：撞上后台收尾整笔重来
frappe.db.commit()
frappe.set_user({A!r})
claims += [["office", take(office)], ["colleague", take(colleague)]]
seen(one, True)
claims.append(["one", take(one)])
done(one)
result["left"] = {{**left, "stopped": stopped, "claims": claims, "end": ended(left)}}
# 7. 上线迁移：这本账的电脑都是云端的
from pearnly_cowork.patches import v0_0_33_no_cloud_operator as patch
seen(one, False)
queued = start("FLOW-PIN-{tag}-9", ledger=ledgers[first_conn["name"]])
frappe.db.sql("update `tab" + {DEVICES!r} + "` set link_kind = 'cloud' where label = %s", ({LABEL!r},))
frappe.db.commit()
patch.execute()
patch.execute()
frappe.db.commit()
record = frappe.db.get_value("Cowork Push Record", {{"history": queued["docs"][0]}}, ["status", "reason"], as_dict=True)
frappe.set_user({B!r})
gone = tasks.read(queued["task_name"])
frappe.local.cache = {{}}
result["cloud"] = {{**queued, "record": record, "ticket": frappe.db.get_value("Cowork OCR History", queued["docs"][0], ["last_push_status", "last_push_record"]),
                   "status": gone["status"], "rows": [[row["state"], row["reason"]] for row in gone["documents"]],
                   "pin": pool.pin(frappe.get_doc("Cowork ERP Connection", first_conn["name"]), "flowop", {B!r}),
                   "off": products.unavailable(company["id"], {B!r})}}
frappe.set_user({A!r})
frappe.cache.delete_value(attention.LAST + {B!r})
print(json.dumps(result, default=str))
""")
    return {**out, "tag": tag, "cases": []}


def steps(params, camera_code=None):
    return []  # 没有页面：交单与领单在 prepare 里按正式入口走完，verify 判


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    left = lab.python(manifest["site"], CLEANUP + TASKS + f"""
drop_tasks()
cleanup()
frappe.db.delete({DEVICES!r}, {{"label": {LABEL!r}}})
frappe.db.commit()
print(json.dumps({{**leftovers(), "devices": frappe.db.count({DEVICES!r}, {{"label": {LABEL!r}}})}}))
""")
    where = params["devices"]
    both, off, browser = params["both"], params["off"], params["browser"]
    a, b = both["docs"]
    return [
        {"case": "一次交两张：都钉在发起的那台，任务也记着它", "seen": both,
         "ok": both["routes"] == [where["one"]] * 2 and both["task"] == where["one"] and both["waiting"] == ""},
        {"case": "另一台、同事那台都领不到，发起的那台依次领到两张", "seen": both["claims"],
         "ok": both["claims"][:2] == [["two", []], ["office", []]] and both["claims"][3:5] == [["two", []], ["office", []]]
         and sorted(both["claims"][2][1] + both["claims"][5][1]) == sorted([a, b])},
        {"case": "发起的那台关着：钉着排队、说明在等哪台，别的电脑领不到，它上线就领到", "seen": off,
         "ok": off["routes"] == [where["one"]] and off["waiting"] == LABEL
         and off["claims"] == [["two", []], ["office", []], ["one", off["docs"]]]},
        {"case": "浏览器发起、那台关着：钉在他在线的另一台，同事的领不到", "seen": browser,
         "ok": browser["routes"] == [where["two"]] and browser["claims"] == [["office", []], ["two", browser["docs"]]]},
        {"case": "他两台都关着：钉在他上次录单的那台、说明在等哪台，同事在线也领不到，上线就领", "seen": params["dark"],
         "ok": params["dark"]["routes"] == [where["two"]] and params["dark"]["waiting"] == LABEL
         and params["dark"]["claims"] == [["office", []], ["two", params["dark"]["docs"]]]},
        {"case": "每台电脑各配一条连接：同事的在线、他的都关着，仍写进他那一处；只剩同事那条时说没有能写的，没登记过电脑的才照直写", "seen": params["places"],
         "ok": params["places"]["writers"] == [params["places"]["colleague"]] and params["places"]["mine"] == [params["places"]["first"], "flowop"]
         and params["places"]["none"] is None and params["places"]["alone"] is None and params["places"]["phone"] == ""},
        {"case": "对话选的账套只在同事那条连接上：当场说没有能写的电脑，同事两台都领不到", "seen": params["foreign"],
         "ok": [(row["status"], row["reason"]) for row in params["foreign"]["results"]] == [("failed", "push.no_writer")]
         and params["foreign"]["routes"] == [None] and params["foreign"]["claims"] == [["office", []], ["colleague", []]]},
        {"case": "每台电脑各配一条连接，走完整张单：交在他那条连接、同事两台都领不到、他的上线领走录成，记录与任务都收尾", "seen": params["split"],
         "ok": params["split"]["routes"] == [where["two"]] and params["split"]["waiting"] == LABEL
         and params["split"]["claims"] == [["office", []], ["colleague", []], ["two", params["split"]["docs"]]]
         and params["split"]["end"] == {"connection": params["places"]["first"], "status": "success", "reason": params["split"]["end"]["reason"],
                                        "route_device": where["two"], "written_by_device": where["two"], "task": "finished"}},
        {"case": "被钉的电脑在 CC 里断开：转人工说明没有能写的、同事领不到；重交钉他自己的另一台、录成", "seen": params["left"],
         "ok": params["left"]["routes"] == [where["two"]] and (params["left"]["stopped"]["status"], params["left"]["stopped"]["reason"],
                                                               params["left"]["stopped"]["task"]) == ("manual", "push.no_writer", "attention")
         and params["left"]["claims"] == [["office", []], ["colleague", []]] * 2 + [["one", params["left"]["docs"]]]
         and (params["left"]["end"]["status"], params["left"]["end"]["written_by_device"], params["left"]["end"]["task"])
         == ("success", where["one"], "finished")},
        {"case": "上线迁移：云端账套还排着的代录单撤回、票回到没推、任务收尾写明原因；这家不再能代录", "seen": params["cloud"],
         "ok": len(params["cloud"]["routes"]) == 1 and bool(params["cloud"]["routes"][0])
         and params["cloud"]["record"] == {"status": "cancelled", "reason": "push.withdrawn"} and params["cloud"]["ticket"] == [None, None]
         and (params["cloud"]["status"], params["cloud"]["rows"]) == ("attention", [["not_done", "operator_cloud"]])
         and params["cloud"]["pin"] is None and params["cloud"]["off"] == "operator_cloud"},
        {"case": "造的连接、公司、锁、电脑都清掉了", "seen": left, "ok": not any((left or {}).values())},
    ]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], CLEANUP + TASKS + f"""
drop_tasks()
cleanup()
frappe.db.delete({DEVICES!r}, {{"label": {LABEL!r}}})
frappe.db.commit()
print("{{}}")
""")
