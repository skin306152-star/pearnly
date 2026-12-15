"""流程用例：Cowork 电脑关着时推的单照旧排队，上线读回只有一个对方档 → 领到、写成（12-15 主会话第 4 条之一）。造法见
`cowork_party_queue_lib.py`。"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cowork_party_queue_lib as lib  # noqa: E402

TITLE = "Cowork 离线排队 → 上线读回一个对方档 → 领到写成（对方没读到时照旧排队、领单时再判）"


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    out = lab.python(manifest["site"], lib.scenario(tag, lib.finish_read(lib.SINGLE) + """
jobs, handles = take(mine["machine"])
taken = {"jobs": jobs, "record": record(pushed_one.get("record"))}
for handle in handles:   # 照电脑写完那样回执
    transport.acknowledge(receipt_auth.authenticate(tokens[mine["machine"].credential_id], handle), {"log_id": handle, "result": "success"})
    frappe.db.commit()
done = record(pushed_one.get("record"))
print(json.dumps({"pushed": pushed_one, "queued": queued, "waiting": waiting, "taken": taken, "done": done}, default=str))
"""))
    return {**out, "cases": []}


def steps(params, camera_code=None):
    return []


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    taken, done = params.get("taken") or {}, params.get("done") or {}
    doc = (params.get("pushed") or {}).get("doc")
    return lib.common_cases(params) + [
        {"case": "读回只有一个档：电脑领到这张（照常交、不出题）", "seen": taken,
         "ok": taken.get("jobs") == [doc] and (taken.get("record") or {}).get("status") == "leased"},
        {"case": "写完回执：推送成功，票上是成功", "seen": done,
         "ok": done.get("status") == "success" and (done.get("ticket") or {}).get("last_push_status") == "success"},
    ]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], lib.cleanup_code())
