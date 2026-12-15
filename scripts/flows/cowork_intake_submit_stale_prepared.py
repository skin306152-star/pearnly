"""流程用例：Cowork 录入编辑页「提交」，确认失败留下的「已准备」隔天再点同一个按钮能推出去（12-15 b）。

以前：确认失败（没有能写的电脑）的那条准备停在「已准备」、不抄到票上；网页请求键由意图 + 票上的上一次推送记录算，再点算出同一个键，
拿回那条旧准备去确认，隔天一律「推送目标已变更」，人没有出口。现在：回放出来的是没交出去、已经走不通的旧准备，就撤成「已被新准备替换」、
当场重新准备再确认（`push.native.service.retire_replayed`）。

造数据同 `cowork_office_writer`（连接给 admin 用）；admin 的电脑先造好、登录人设成没有使用权的人（造电脑会升连接版本，放在第一下之前）：
1. 页头「提交」：准备成功、确认失败（没有能写的电脑），记录停在「已准备」；
2. 约 40 秒后由跑流程这边把那条准备的准备日期拨成昨天（= 隔天），电脑的登录人换回 admin（只改电脑，不升连接版本，网页再点算出的请求键与第一下相同）；
3. 从列表再打开这张票，不改任何一格，点同一个「提交」：这次排进队列（录入中）。
库里：一条「已被新准备替换」、一条排队中；票上指向排队中那条；票面内容不变。不连 Express、不发 LINE、不调模型。
"""
from __future__ import annotations

import json
import sys
import threading
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cowork_office_writer import A, SEED  # noqa: E402
from cowork_operator_lib import CLEANUP, LABEL, TAX  # noqa: E402
from desk_list import ACTION  # noqa: E402
from erp_lib import JS, js_value  # noqa: E402

TITLE = "Cowork 录入编辑页「提交」：确认失败留下的已准备隔天再点同一按钮能推出去，旧的撤成已被新准备替换、只有一条在排队"
MY_LABEL = "Flow intake submit stale prepared"
MY_TAX = "0994000777041"
BACK_AFTER = 40


def _mine(snippet: str) -> str:
    return (snippet.replace(LABEL, MY_LABEL).replace("FLOWOP", "FLOWSP").replace("flowop", "flowsp")
            .replace(TAX, MY_TAX))


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    site = manifest["site"]
    out = lab.python(site, _mine(CLEANUP + SEED) + f"""
tokens = {{}}
# admin 的一台电脑：先造好（造电脑会升连接版本，放在第一下之前），登录人设成没有这条连接使用权的人 → 第一下确认「没有能写的电脑」
office = computer([{A!r}])
frappe.db.set_value("Cowork CC Desktop Device", office["device"], {{"signed_in_users": _json.dumps(["nobody@example.com"]),
                                                                   "signed_in_user": "nobody@example.com"}}, update_modified=False)
frappe.db.commit()
name = recognized("FLOW-SP-{tag}")
doc = frappe.db.get_value("Cowork OCR History", name, ["record_version", "pages"], as_dict=True)
print(json.dumps({{"record": name, "connection": conn["name"], "version": doc.record_version, "pages": doc.pages,
                  "device": office["device"]}}))
""")

    def later():
        # 隔天：那条准备的准备日期拨成昨天；电脑的登录人换回 admin（只改这台电脑，不升连接版本：网页再点算出的请求键不变）
        lab.python(site, f"""
import json as _json
for row in frappe.get_all("Cowork Push Record", filters={{"history": {out['record']!r}, "status": "prepared"}},
                          fields=["name", "target_json"]):
    target = _json.loads(row.target_json)
    target["preparation_evidence"]["date"] = "2026-01-01"
    target["preparation_date"] = "2026-01-01"
    frappe.db.set_value("Cowork Push Record", row.name, "target_json", _json.dumps(target), update_modified=False)
frappe.db.set_value("Cowork CC Desktop Device", {out['device']!r}, {{"signed_in_users": _json.dumps([{A!r}]),
                    "signed_in_user": {A!r}}}, update_modified=False)
frappe.db.commit()
print("{{}}")
""")

    timer = threading.Timer(BACK_AFTER, later)
    timer.daemon = True
    timer.start()
    return {**out, "cases": []}


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], _mine(CLEANUP) + f"""
cleanup()
frappe.db.delete("Cowork CC Desktop Device", {{"label": {MY_LABEL!r}}})
frappe.db.commit()
print(json.dumps({{}}))""")


def _submit(record, connection=None):
    peek = (f"""const peek=await call('pearnly_cowork.push.application.api.choices', {{history: {record}, connection: {js_value(connection)},
  account_set_key: 'FLOWSP'}}, 'GET'); const seen_wait=peek&&peek.wait||null; const seen_masters=peek&&peek.masters||null;"""
            if connection else "const seen_wait=null, seen_masters=null;")
    return peek + f"""
const via=await action(__('Submit')); if(!via) return {{error:'no Submit button', head: all('.page-head button').map(b=>b.innerText.trim())}};
await sleep(800); await until(()=>!document.querySelector('.freeze-message-container'), 30000); await idle(); await sleep(800);
const said=[...document.querySelectorAll('.modal.show .msgprint')].map(e=>e.innerText.trim()).filter(Boolean).join(' / ');
frappe.msg_dialog?.hide?.(); await sleep(300);
const detail=await call('pearnly_cowork.history.api.detail', {{name: {record}}}, 'GET');
return {{via, said: said.trim(), wait: seen_wait, masters: seen_masters, push: detail&&{{status: detail.last_push_status, reason: detail.last_push_reason,
  record: detail.last_push_record||''}}, route: frappe.get_route()}};"""




def steps(params, camera_code=None):
    record = js_value(params["record"])
    return [
        {"name": "第一下提交", "shot": True, "file": "1-first", "js": JS + ACTION + f"""
frappe.pearnly.intake_choice=null;
frappe.set_route('pearnly-intake', 'new', {record});
await until(()=>frappe.get_route()[2]==={record}&&all('.page-head .primary-action, .page-head .btn-primary')[0], 25000); await idle(); await sleep(800);
""" + _submit(record)},
        {"name": "隔天同一按钮再点", "shot": True, "file": "2-again", "js": JS + ACTION + f"""
await sleep({(BACK_AFTER + 10) * 1000}); // 等跑流程这边把准备日期拨成昨天、电脑上线
frappe.set_route('pearnly-intake', 'new', {record});
await until(()=>frappe.get_route()[2]==={record}&&all('.page-head .primary-action, .page-head .btn-primary')[0], 25000); await idle(); await sleep(800);
""" + _submit(record)},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    first, again = by.get("第一下提交") or {}, by.get("隔天同一按钮再点") or {}
    return [
        {"case": "第一下：确认失败（没有能写的电脑），没有推出去", "seen": first,
         "ok": bool(first.get("via")) and (first.get("push") or {}).get("status") in ("", None)},
        {"case": "隔天同一个「提交」再点：排进队列（不再「推送目标已变更」）", "seen": again,
         "ok": bool(again.get("via")) and (again.get("push") or {}).get("status") == "pending"},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
rows = frappe.get_all("Cowork Push Record", filters={{"history": {params['record']!r}}},
                      fields=["name", "status", "reason", "target_json"], order_by="creation asc")
for row in rows:
    row["intent"] = json.loads(row.pop("target_json") or "{{}}").get("request_intent")
doc = frappe.db.get_value("Cowork OCR History", {params['record']!r}, ["pages", "last_push_record"], as_dict=True) or {{}}
print(json.dumps({{"rows": rows, "ticket": doc.get("last_push_record"), "same_pages": doc.get("pages") == {params['pages']!r}}}, default=str))
""")
    rows = got["rows"]
    return [
        {"case": "旧准备撤成「已被新准备替换」，新的一条在排队，只有这一条在途", "saved": [(r["status"], r["reason"]) for r in rows],
         "ok": [(r["status"], r["reason"]) for r in rows] == [("cancelled", "push.preparation_superseded"), ("pending", "")]},
        {"case": "两下的请求意图相同（同一个请求键：走的是回放旧准备那条路）", "saved": [r.get("intent") for r in rows],
         "ok": len(rows) == 2 and rows[0].get("intent") == rows[1].get("intent")},
        {"case": "票上指向排队的那条（列表、待处理只看到最新的）", "saved": got["ticket"],
         "ok": bool(rows) and got["ticket"] == rows[-1]["name"]},
        {"case": "票面内容与第一次提交前相同（不用重填）", "saved": got["same_pages"], "ok": got["same_pages"] is True},
    ]
