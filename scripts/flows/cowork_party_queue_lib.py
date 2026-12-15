"""三条流程共用：Cowork 对方资料没读到时照旧排队、电脑来领时再判（12-15 主会话定 A，`push.native.service.masters_gate`）。

造数据沿用 `cowork_office_writer.py`（录入人 B 自己一台电脑，按心跳真实入口报够得到 FLOWOP；推单走 `application.submit` +
`submission.confirm`；电脑来领走正式入口 `transport.lease`，写完回执走 `transport.acknowledge`）。电脑先关着、这份账套只读到科目表
（客户 / 供应商没读到：换了所选账套后、目录读失败），B 推一张进项票（卖方 = 对方）：
- 推出去是「排队中」，冻结目标里记着对方待领单时判（``party_unread``）；
- 电脑上线，例行心跳只带科目表；来领：先不交、记录照旧排队、请电脑按账套读一次（反复来领不重复排读）；
- 之后按各流程：读回一个档 → 领到、写成；读回两个同税号档 → 转人工「要人选」，再推出题；读失败 → 转人工「读不到」。
没有页面步骤。cleanup 按连接删掉造的数据与电脑。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cowork_office_writer import B, DEVICES, SEED  # noqa: E402
from cowork_operator_lib import CLEANUP, LABEL, SELLER_TAX  # noqa: E402

# 读回的供应商：一个档 / 同税号两个档（编造）
SINGLE = [{"code": "S-001", "name": "Flow seller", "tax_id": SELLER_TAX, "branch": "00000"}]
TWINS = [{"code": "S-001", "name": "Flow seller HQ", "tax_id": SELLER_TAX, "branch": "00000"},
         {"code": "S-002", "name": "Flow seller BR", "tax_id": SELLER_TAX, "branch": "00002"}]

QUEUE = SEED + f'''
from datetime import timedelta
from pearnly_cowork.companion import transport, receipt_auth
tokens = {{}}
def off(machine):
    frappe.db.set_value(credentials.DOCTYPE, machine.credential_id, "last_seen_at",
                        frappe.utils.now_datetime() - timedelta(hours=1), update_modified=False)
    frappe.db.commit()
def beat(machine, **more):
    """电脑一拍心跳（同 `computer` 里那一拍，只带科目表；``more`` 是这拍另带的读回 / 读失败）：回心跳回复。"""
    body = {{"account_set": "FLOWOP", "express_root": "D:\\\\FLOWOP", "companion_version": "1.12.27",
        "account_sets": [{{"code": "FLOWOP", "name": "Flow operator 69", "path": "FLOWOP", "root": "D:\\\\FLOWOP",
                           "uid": "f10f0069-00000001", "writable": True, "mapping": mapping, "company": "Flow Operator Co",
                           "tax_id": "0994000777001"}}],
        "accounts": [{{"code": code}} for code in ("A", "V", "P", "S", "O", "R", "5300")], "max_payload_version": 99, **more}}
    got = heartbeat._receive(machine, body)
    frappe.db.commit()
    return got or {{}}
def take(machine):
    got = transport.lease(machine, {{}})
    frappe.db.commit()
    return [job.get("history_id") for job in (got.get("jobs") or [])], [job.get("log_id") for job in (got.get("jobs") or [])]
def record(name):
    row = frappe.db.get_value("Cowork Push Record", name or "", ["status", "reason", "target_json", "history"], as_dict=True) or {{}}
    target = _json.loads(row.pop("target_json", None) or "{{}}")
    row["party_unread"] = target.get("party_unread")
    if row.get("history"):
        row["ticket"] = frappe.db.get_value("Cowork OCR History", row["history"], ["last_push_status", "last_push_reason"], as_dict=True)
    return row
def reads():
    return frappe.get_all("Cowork ERP Refresh", filters={{"connection": conn["name"], "scope_kind": "account_set",
                          "scope_key": "flowop"}}, fields=["name", "status", "error_code", "lease_handle"], order_by="creation")
mine = computer([{B!r}])
beat(mine["machine"])   # 照真 CC 桌面版报一拍带版本号（造电脑那一拍不带，会被判成读不了别的账套的旧版）
# 这份账套只读到科目表、客户 / 供应商没读到（换了所选账套后、目录读失败，12-15 复现）：从账套资料里去掉这两张
_facts = frappe.get_doc(pool.FACTS, pool.facts_name(conn["name"], "flowop"))
_body = _json.loads(_facts.body or "{{}}")
for _key in ("reported_customers", "reported_suppliers"):
    _body.pop(_key, None)
frappe.db.set_value(pool.FACTS, _facts.name, "body", _json.dumps(_body), update_modified=False)
frappe.db.commit()
off(mine["machine"])                                                                  # 电脑关着
'''


def scenario(tag, after) -> str:
    """离线推一张 → 上线、例行心跳只带科目表 → 来领两次（先不交、只排一次读）→ ``after``（各流程自己的读回 / 读失败与后续）。"""
    return CLEANUP + QUEUE + f"""
pushed_one = pushed("FLOW-PQ-{tag}")
queued = record(pushed_one.get("record"))
beat(mine["machine"])                                   # 电脑上线：例行心跳只带科目表（目录 30 分钟一次）
first_take = take(mine["machine"])
second_take = take(mine["machine"])
waiting = {{"record": record(pushed_one.get("record")), "reads": [{{k: v for k, v in row.items() if k != "lease_handle"}} for row in reads()],
           "takes": [first_take[0], second_take[0]]}}
beat(mine["machine"])
# 电脑领到的这次按账套读（领单 / 心跳回复里交给它的那一个；照它回报读完或读失败）
leased = {{"request_id": (reads() or [{{}}])[-1].get("lease_handle")}}
{after}
"""


def finish_read(catalog_rows) -> str:
    """电脑读完交回（科目表与目录一起，同真 CC 按账套读）。"""
    return f"""
beat(mine["machine"], master_refresh_request_id=leased.get("request_id"), master_refresh_scope="account_set",
     master_refresh_account_set="FLOWOP",
     catalog={{"products": [], "customers": [], "suppliers": {catalog_rows!r}}})
"""


def common_cases(params) -> list:
    queued, waiting = params.get("queued") or {}, params.get("waiting") or {}
    pushed = params.get("pushed") or {}
    reads = waiting.get("reads") or []
    return [
        {"case": "电脑关着、账套没读过时推一张：照旧排队（不抛「电脑离线」），对方待领单时判", "seen": {"pushed": pushed, "queued": queued},
         "ok": pushed.get("status") == "pending" and queued.get("status") == "pending" and bool(queued.get("party_unread"))},
        {"case": "电脑上线后来领两次：对方资料没读回先不交、记录照旧排队；只排了一次按账套读（不重复排）", "seen": waiting,
         "ok": waiting.get("takes") == [[], []] and (waiting.get("record") or {}).get("status") == "pending" and len(reads) == 1},
    ]


def cleanup_code() -> str:
    return CLEANUP + f"""
cleanup()
frappe.db.delete({DEVICES!r}, {{"label": {LABEL!r}}})
frappe.db.commit()
print("{{}}")
"""
