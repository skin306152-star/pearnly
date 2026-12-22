"""流程用例：Cowork 主档「有 → 空」是没读出来还是真清空（12-20 / 12-22，`pearnly_core.ledger_sync.emptied_masters`）。

造数据沿用 `cowork_party_queue_lib`（录入人 B 自己一台电脑，心跳、领单都走真实入口）。同一份账套依次：
- 1.12.27 报来完整主档，再报一次客户 / 供应商 / 物料 / 部门全空（读不了表时的样子）→ 四张都沿用上次；此时 B 推一张票照样配上
  供应商档、电脑领得到；
- 升到 1.12.49 报客户、部门空 → 客户当场清空（这一版读不到会报失败），部门先沿用；第一次读空满一天后再报空 → 部门清空；
- 回到 1.12.27 报完整，再点「重新读取」（`ensure_account_masters` 的 ``force``），电脑按账套读回空供应商 → 照落。
没有页面步骤。cleanup 按连接删掉造的数据与电脑。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cowork_operator_lib import CLEANUP  # noqa: E402
from cowork_party_queue_lib import QUEUE, SINGLE  # noqa: E402

TITLE = "Cowork 主档「有 → 空」：旧版误报沿用上次且照样能推；新版报空、连续读空满一天、点「重新读取」三种真清空照落"


def prepare(lab, manifest):
    return lab.python(manifest["site"], CLEANUP + QUEUE + f"""
full = {{"products": [{{"code": "P1", "name": "Soap", "kind": "stock"}}], "customers": [{{"code": "C1", "name": "Flow customer"}}],
         "suppliers": {SINGLE!r}, "departments": [{{"code": "BKK", "name": "Bangkok"}}]}}
def held():
    found = pool.facts(conn["name"], "flowop") or {{}}
    return {{key: len(found.get("reported_" + key) or []) for key in full}}
seen = {{}}
beat(mine["machine"], catalog=full); seen["full"] = held()
beat(mine["machine"], catalog={{key: [] for key in full}}); seen["broken"] = held()
sent = pushed("FLOW-EMPTIED"); sent["taken"] = len(take(mine["machine"])[0]); sent["after"] = record(sent.get("record")); seen["push"] = sent
new = {{"companion_version": "1.12.49"}}
beat(mine["machine"], catalog={{**full, "customers": [], "departments": []}}, **new); seen["new_version"] = held()
frappe.set_user("Administrator")
pool.set_fact_notes(conn["name"], "flowop", {{"empty_since:reported_departments":
                    (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=25)).isoformat(timespec="seconds")}})
frappe.db.commit()
beat(mine["machine"], catalog={{**full, "departments": []}}, **new); seen["after_a_day"] = held()
beat(mine["machine"], catalog=full, companion_version="1.12.27"); seen["back"] = held()
frappe.set_user({"admin@cowork.regression"!r})
seen["asked"] = bool(connections.ensure_account_masters(conn["name"], "FLOWOP", force=True).get("requested")); frappe.db.commit()
handed = beat(mine["machine"]).get("master_refresh") or {{}}
handle = handed.get("request_id") or (reads() or [{{}}])[-1].get("lease_handle")
beat(mine["machine"], master_refresh_request_id=handle, master_refresh_scope="account_set", master_refresh_account_set="FLOWOP",
     catalog={{**full, "suppliers": []}})
seen["reread"] = held(); seen["reads"] = [row.status for row in reads()]
print(_json.dumps(seen, default=str))
""")


def steps(params, camera_code=None):
    return []


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    whole = {"products": 1, "customers": 1, "suppliers": 1, "departments": 1}
    push = params.get("push") or {}
    return [
        {"case": "旧版把四张表都报成空：全部沿用上次", "seen": [params.get("full"), params.get("broken")],
         "ok": params.get("full") == whole and params.get("broken") == whole},
        {"case": "空窗里推一张：照样排队，电脑领得到", "seen": push, "ok": push.get("status") == "pending" and push.get("taken") == 1},
        {"case": "1.12.49 报客户空当场清空，部门先沿用", "seen": params.get("new_version"),
         "ok": params.get("new_version") == {**whole, "customers": 0}},
        {"case": "部门连续读空满一天：清空", "seen": params.get("after_a_day"), "ok": params.get("after_a_day") == {**whole, "departments": 0}},
        {"case": "再读回不空：照常换成那份", "seen": params.get("back"), "ok": params.get("back") == whole},
        {"case": "点「重新读取」读回空供应商：照落，这次读成功收尾", "seen": [params.get("asked"), params.get("reread"), params.get("reads")],
         "ok": params.get("asked") and params.get("reread") == {**whole, "suppliers": 0} and (params.get("reads") or [""])[-1] == "succeeded"},
    ]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], CLEANUP + """
cleanup()
print("{}")
""")
