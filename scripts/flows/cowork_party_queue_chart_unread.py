"""流程用例：Cowork 从没读过主档的账套（新年度账套：科目表、客户 / 供应商都没读到），电脑关着时推的单照旧排队；电脑上线、先读主档，
读回后领到、写成——不再因为「读回后本单用到的科目行与排队时不同」被转人工「推送目标已变更」（12-15 a，`push.native.service.masters_gate`）。

造法同 `cowork_party_queue_lib.py`（录入人 B 一台电脑、心跳真实入口、正式领单与回执入口），另把这份账套的科目表也去掉；付款与费用科目
已有账套记忆（同新年度账套沿用以前选过的 / 公司规则），推送准备不停下出题。没有页面步骤。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cowork_party_queue_lib as lib  # noqa: E402
from cowork_office_writer import A, B  # noqa: E402

TITLE = "Cowork 没读过主档的账套离线排队 → 上线先读主档 → 读回后领到写成（不转人工「推送目标已变更」）"

UNREAD = f'''
frappe.set_user({B!r})
doc_name = recognized("FLOW-PU-{{tag}}")      # 先在有科目表时记下付款 / 费用科目（账套记忆）
frappe.set_user({A!r})
_facts = frappe.get_doc(pool.FACTS, pool.facts_name(conn["name"], "flowop"))
_body = _json.loads(_facts.body or "{{}}")
_body.pop("reported_accounts", None)               # 科目表也没读到：从没读过主档的账套
frappe.db.set_value(pool.FACTS, _facts.name, "body", _json.dumps(_body), update_modified=False)
frappe.db.commit()
frappe.set_user({B!r})
_doc = storage.read(doc_name)
_made = app_service.submit(doc_name, conn["name"], uuid4().hex, _doc.record_version,
                           connections.detail(conn["name"])["revision"], "FLOWOP", manual=True)
frappe.db.commit()
pushed_one = {{"doc": doc_name, "status": _made.get("status"), "reason": _made.get("reason") or ""}}
if _made.get("status") == "prepared":
    from pearnly_cowork.companion import submission
    _got = submission.confirm(_made["name"], _made["revision"], "confirm:" + uuid4().hex)
    pushed_one.update(status=_got.get("status"), reason=_got.get("reason") or "", record=_made["name"])
    frappe.db.commit()
frappe.set_user({A!r})
queued = record(pushed_one.get("record"))
queued["masters_unread"] = _json.loads(frappe.db.get_value("Cowork Push Record", pushed_one.get("record") or "", "target_json")
                                       or "{{}}").get("masters_unread")
beat(mine["machine"])                                   # 电脑上线：例行心跳带科目表（客户 / 供应商目录 30 分钟一次）
first_take = take(mine["machine"])
second_take = take(mine["machine"])
waiting = {{"record": record(pushed_one.get("record")), "reads": [{{k: v for k, v in row.items() if k != "lease_handle"}} for row in reads()],
           "takes": [first_take[0], second_take[0]]}}
beat(mine["machine"])
leased = {{"request_id": (reads() or [{{}}])[-1].get("lease_handle")}}
'''


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    code = lib.CLEANUP + lib.QUEUE + UNREAD.replace("{tag}", tag) + lib.finish_read(lib.SINGLE) + """
jobs, handles = take(mine["machine"])
taken = {"jobs": jobs, "record": record(pushed_one.get("record"))}
for handle in handles:   # 照电脑写完那样回执
    transport.acknowledge(receipt_auth.authenticate(tokens[mine["machine"].credential_id], handle), {"log_id": handle, "result": "success"})
    frappe.db.commit()
done = record(pushed_one.get("record"))
print(json.dumps({"pushed": pushed_one, "queued": queued, "waiting": waiting, "taken": taken, "done": done}, default=str))
"""
    out = lab.python(manifest["site"], code)
    return {**out, "cases": []}


def steps(params, camera_code=None):
    return []


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    queued, taken, done = params.get("queued") or {}, params.get("taken") or {}, params.get("done") or {}
    doc = (params.get("pushed") or {}).get("doc")
    waiting = params.get("waiting") or {}
    return [
        {"case": "电脑关着、科目表都没读过时推一张：照旧排队，冻结了「主档未读」", "seen": {"pushed": params.get("pushed"), "queued": queued},
         "ok": (params.get("pushed") or {}).get("status") == "pending" and queued.get("status") == "pending"
         and "reported_accounts" in (queued.get("masters_unread") or [])},
        {"case": "电脑上线、只读回科目表时来领：先不交、照旧排队、只排一次按账套读（不转人工「推送目标已变更」）", "seen": waiting,
         "ok": waiting.get("takes") == [[], []] and (waiting.get("record") or {}).get("status") == "pending"
         and len(waiting.get("reads") or []) == 1},
        {"case": "读回一个对方档后：电脑领到这张（照常交、不出题）", "seen": taken,
         "ok": taken.get("jobs") == [doc] and (taken.get("record") or {}).get("status") == "leased"},
        {"case": "写完回执：推送成功，票上是成功", "seen": done,
         "ok": done.get("status") == "success" and (done.get("ticket") or {}).get("last_push_status") == "success"},
    ]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], lib.cleanup_code())
