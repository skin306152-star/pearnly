"""流程用例：ERP 版 CC 直写对话里的「单据」引导打印（点菜单 → 操作「打印」→ 方向「销售」→ 选这张已提交的单 → 打印「打印」→ 复核 → 确定 →
结果卡成功带一份 PDF；对话里真有这份文件）。打印格式同网页「打印」（框架原生，Pearnly Sales Document）。做法见 `erp_cc_guide_documents_lib.py`。"""
from __future__ import annotations

import erp_cc_guide_documents_lib as lib
import erp_cc_guide_form_lib as form_lib

TITLE = "ERP 版 CC「单据」引导（直写）：选打印 → 选销售 → 选已提交的单 → 确定 → 结果卡带一份 PDF；对话里真有这份文件"


def prepare(lab, manifest):
    return lib.prepare(lab, manifest)


def steps(params, camera_code=None):
    return [lib.open_conversation(params), lib.open_business("documents"),
            lib.answer({"action": "print", "direction": "sales"}), lib.pick(params["doc"], key="item"),
            lib.answer({"kind": "document"}, name="选打印"), lib.confirm(shot="1-result")]


def _filename(params) -> str:
    return f"{params['system_no']}-document.pdf"


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    opened, kind, done = (by.get(k) or {} for k in ("点菜单", "选打印", "确定"))
    return [
        {"case": "业务菜单有「单据」，点了出引导卡、先问操作", "seen": opened,
         "ok": bool(opened.get("clicked")) and opened.get("business") == "documents" and opened.get("keys") == ["action"]},
        {"case": "选单后问打什么（销售单），答完到复核卡", "seen": kind, "ok": kind.get("status") == "reviewing"},
        {"case": "确定 → 结果卡成功、带这份 PDF", "seen": done,
         "ok": done.get("status") == "done" and done.get("result") in ("entered", "ready") and _filename(params) in (done.get("text") or "")},
    ]


def verify(lab, manifest, params, camera_code=None):
    out = lib.runs(lab, manifest, params)
    runs = out.get("runs") or []
    names = form_lib.chat_files(lab, manifest, {**params, "session": params["clean"]})
    return [
        {"case": "引导运行办完（done）", "seen": runs, "ok": len(runs) == 1 and runs[0].get("status") == "done"},
        {"case": "对话里真有这份 PDF", "seen": names, "ok": _filename(params) in (names or [])},
    ]


cleanup = lib.cleanup
