"""流程用例：LINE 收款的三种等待——放行后等写入结果、撤回中等结论、等电脑读完客户的未收发票——结论落在登记等待的前面、中间、后面，
都当场回，不干等到第 55 秒的兜底（12-28 D-198 的同类；放行与撤回原来登记之后没有再看一眼）。

造数据同 `erp_line_collection`（`collection_lib`：收款员、一位客户两张未收发票），走模拟 LINE 事件到放行，得一笔待写入的收款；
时刻怎么摆见 `line_wake_race_lib`。结论由回执那一步的产品函数写（`collection.push._set` / `_tell`、`requests._wake` 的主题）。
"""
from __future__ import annotations

import sys
import uuid
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from collection_lib import COLLECTOR, COLLECTOR_LINE, line_events, restore, seed  # noqa: E402
from line_wake_race_lib import RACE, TIMES, told_once  # noqa: E402

TITLE = "LINE 收款放行、撤回、等读取：结论一到当场回，不干等到兜底（12-28 D-198 同类）"


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    seeded = seed(lab, manifest, tag)
    ran = line_events(lab, manifest["site"], [
        ["postback", "a=col&s=start"], ["text", seeded["customer"]], ["postback", f"a=col&s=inv&v={seeded['invoices'][0]}"],
        ["postback", "a=col&s=invoices&v=done"], ["postback", "a=col&s=method&v=%40cash"], ["text", "1000"],
        ["pick", date.today().isoformat()], ["text", "ok"]])["events"]
    name = next((row["session"].get("name") for row in reversed(ran) if row["session"].get("name")), "")
    return {**seeded, "tag": tag, "name": name, "errors": [row["error"] for row in ran if row["error"]], "cases": []}


def steps(params, camera_code=None):
    return []


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    lab.keep_fields(manifest["site"], "ERP Company", params["company"], ["modified"])  # 下面借它当「读完那一步还没提交的写」
    got = lab.python(manifest["site"], RACE + f"""
from pearnly_core import line_session
from pearnly_erp_portal.collection import contracts, push, service, snapshot
from pearnly_erp_portal.integrations import line_collection as lc
uid, name, code = {COLLECTOR_LINE!r}, {params['name']!r}, {params['customer']!r}
frappe.set_user({COLLECTOR!r})
def reset(**values):
    lc._untold(name, service.status(name))
    frappe.db.set_value(push.DOCTYPE, name, {{"status": contracts.QUEUED, "reason": "", "docnum": None, "withdraw_requested": 0, **values}}, update_modified=False)
    frappe.db.commit()
def land(**values):
    push._set(name, values)
    push._tell(frappe.get_doc(push.DOCTYPE, name))
out = {{"release": [], "refused": [], "withdraw": [], "read": []}}
for when in {TIMES!r}:
    reset()
    out["release"].append(race(when, lambda: lc._await_result(uid, name, "t"), lambda: land(status=contracts.WRITTEN, docnum="RE1" + when)))
    reset()
    out["refused"].append(race(when, lambda: lc._await_result(uid, name, "t"), lambda: land(status=contracts.FAILED, reason="ERR_FLOW_" + when)))
    reset(withdraw_requested=1)
    out["withdraw"].append(race(when, lambda: lc._withdraw_reply(name, uid, "t", service.status(name)),
                                lambda: land(status=contracts.WITHDRAWN, withdraw_requested=0)))
    # 等电脑按这位客户读完：读完那一步把状态改成读好、按请求号叫醒
    reset()
    now = {{"state": "reading"}}
    def read_done():
        now["state"] = snapshot.READY
        frappe.db.set_value("ERP Company", {params['company']!r}, "modified", frappe.utils.now(), update_modified=False)
        line_receipt.wake_topic("cc-request:" + snapshot.request_key({params['book']!r}, code))
    def picking():
        line_session.forget_seen()  # 同每条 LINE 事件的开头（`line_lane`）
        with line_session.serialized(uid):
            lc._pick_customer(uid, {{"step": "customer", "company": {params['company']!r}, "offered": {{code: "flow"}}}}, code, "t")
    with mock.patch.object(snapshot, "request", side_effect=lambda *a, **k: now["state"]):
        out["read"].append(race(when, picking, read_done))
reset()
line_session.clear_session(uid)
frappe.db.commit()
print(json.dumps({{"out": out, "broken": broken, "waiting": frappe._(contracts.status_word(contracts.QUEUED))}}, ensure_ascii=False, default=str))
""")
    texts = [{"case": "放行得一笔待写入的收款；第二条连接没出错", "seen": [params["name"], params["errors"], got["broken"]],
              "ok": bool(params["name"]) and not params["errors"] and not got["broken"]}]
    for kind, rows in got["out"].items():
        clean = all(not str(row["replies"][0][0]).startswith(got["waiting"]) for row in rows if row["replies"] and row["replies"][0])
        texts.append({"case": f"{kind}：各个时刻都当场回一次结论", "seen": rows, "ok": told_once(rows) and clean})
    return texts


def cleanup(lab, manifest, params):
    restore(lab, manifest, params)
