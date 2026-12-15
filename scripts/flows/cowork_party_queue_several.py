"""流程用例：Cowork 电脑关着时推的单照旧排队，上线读回同税号两个对方档 → 不写，转人工「要人选」（票上是现有原因「请先为此发票选择
Express 中的对应项，再重新提交」，不是「没推」）；再推时出「供应商编号」题（12-15 主会话第 4 条之二）。造法见 `cowork_party_queue_lib.py`。"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cowork_party_queue_lib as lib  # noqa: E402

TITLE = "Cowork 离线排队 → 上线读回同税号两个档 → 转人工要人选、不写；再推出「供应商编号」题"


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    out = lab.python(manifest["site"], lib.scenario(tag, lib.finish_read(lib.TWINS) + """
jobs, _handles = take(mine["machine"])
again, _ = take(mine["machine"])
held = {"jobs": [jobs, again], "record": record(pushed_one.get("record"))}
frappe.set_user(""" + repr(lib.B) + """)
view = app_service.choices_view(pushed_one["doc"], conn["name"], "FLOWOP")
asked = [{"kind": item["kind"], "options": [row.get("code") for row in item.get("options") or []]} for item in view.get("needed") or []]
frappe.db.rollback()
print(json.dumps({"pushed": pushed_one, "queued": queued, "waiting": waiting, "held": held, "asked": asked}, default=str))
"""))
    return {**out, "cases": []}


def steps(params, camera_code=None):
    return []


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    held = params.get("held") or {}
    row = held.get("record") or {}
    ticket = row.get("ticket") or {}
    asked = params.get("asked") or []
    return lib.common_cases(params) + [
        {"case": "读回同税号两个档：不交给电脑、转人工，原因同准备时要人选对方；再领也不交", "seen": held,
         "ok": held.get("jobs") == [[], []] and row.get("status") == "manual" and row.get("reason") == "choice_needed:party"},
        {"case": "票上是转人工、带「要人选」的原因（不清回没推）", "seen": ticket,
         "ok": ticket.get("last_push_status") == "manual" and ticket.get("last_push_reason") == "choice_needed:party"},
        {"case": "再推：出「供应商编号」题，选项是这两个档", "seen": asked,
         "ok": any(item["kind"] == "party" and sorted(item["options"]) == ["S-001", "S-002"] for item in asked)},
    ]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], lib.cleanup_code())
