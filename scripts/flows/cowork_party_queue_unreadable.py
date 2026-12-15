"""流程用例：Cowork 电脑关着时推的单照旧排队，上线后按账套读失败（账套打不开）→ 不会一直挂在排队，转人工「读不到」（主档那一句，
现有词条）；人确认 Express 能打开后再推（12-15 主会话第 4 条之三）。造法见 `cowork_party_queue_lib.py`。读请求领了不交回的那种由连接域
租约到期换台 / 记失败收尾（`refresh.expire`，单测 `test_cowork_any_set_catalog`），这里走电脑报读失败。"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cowork_party_queue_lib as lib  # noqa: E402

TITLE = "Cowork 离线排队 → 上线读主档失败 → 不一直排队，转人工「读不到」"


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    out = lab.python(manifest["site"], lib.scenario(tag, """
beat(mine["machine"], master_refresh_request_id=leased.get("request_id"), master_refresh_scope="account_set",
     master_refresh_account_set="FLOWOP", master_refresh_error="ERR_TARGET_CATALOG_SCAN_FAILED")
jobs, _handles = take(mine["machine"])
stopped = {"jobs": jobs, "record": record(pushed_one.get("record")),
           "reads": [{k: v for k, v in row.items() if k != "lease_handle"} for row in reads()]}
print(json.dumps({"pushed": pushed_one, "queued": queued, "waiting": waiting, "stopped": stopped}, default=str))
"""))
    return {**out, "cases": []}


def steps(params, camera_code=None):
    return []


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    stopped = params.get("stopped") or {}
    row = stopped.get("record") or {}
    return lib.common_cases(params) + [
        {"case": "读失败：这张不再排队，转人工，原因是「无法读取此账套…」那一句（现有词条），票上看得到", "seen": stopped,
         "ok": stopped.get("jobs") == [] and row.get("status") == "manual" and row.get("reason") == "cowork.masters.failed"
         and (row.get("ticket") or {}).get("last_push_status") == "manual"},
    ]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], lib.cleanup_code())
