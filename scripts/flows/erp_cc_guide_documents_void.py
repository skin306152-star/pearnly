"""流程用例：ERP 版 CC 直写对话里的「单据」引导作废（点菜单 → 操作「作废」→ 方向「销售」→ 选这张已提交、没接账本的单 → 作废原因 →
复核 → 允许卡「允许」→ 结果卡「成功 · 单号 · 对方」带「已作废」；单子状态成了已作废、原因一致）。同网页「作废」同一个 `entry.cancel`。
做法见 `erp_cc_guide_documents_lib.py`。"""
from __future__ import annotations

import erp_cc_guide_documents_lib as lib

TITLE = "ERP 版 CC「单据」引导（直写）：选作废 → 选销售 → 选已提交的单 → 填原因 → 允许 → 结果卡已作废；单子已作废、原因一致"
REASON = "flow void"


def prepare(lab, manifest):
    return lib.prepare(lab, manifest)


def steps(params, camera_code=None):
    return [lib.open_conversation(params), lib.open_business("documents"),
            lib.answer({"action": "void", "direction": "sales"}), lib.pick(params["doc"], key="item"),
            lib.answer({"reason": REASON}, name="填原因"), lib.confirm(shot="1-result")]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    opened, chose, reason, done = (by.get(k) or {} for k in ("点菜单", "选单", "填原因", "确定"))
    return [
        {"case": "业务菜单有「单据」，点了出引导卡、先问操作", "seen": opened,
         "ok": bool(opened.get("clicked")) and opened.get("business") == "documents" and opened.get("keys") == ["action"]},
        {"case": "作废的清单里有这张（已提交、没接账本），选上后问作废原因，答完到复核卡", "seen": {"pick": chose, "reason": reason},
         "ok": (bool(chose.get("picked")) or chose.get("skipped")) and reason.get("status") == "reviewing"},
        {"case": "允许卡点「允许」→ 结果卡成功，带「已作废」", "seen": done,
         "ok": bool(done.get("enabled")) and done.get("status") == "done" and done.get("result") in ("entered", "ready")
         and "已作废" in (done.get("text") or "")},
    ]


def verify(lab, manifest, params, camera_code=None):
    out = lib.runs(lab, manifest, params)
    runs = out.get("runs") or []
    doc = lab.python(manifest["site"], f"""
print(json.dumps(frappe.db.get_value("ERP Sales Document", {params['document']!r}, ["status", "void_reason"], as_dict=True), default=str))
""") or {}
    return [
        {"case": "引导运行办完（done），同意是页面上这一下", "seen": runs,
         "ok": len(runs) == 1 and runs[0].get("status") == "done" and str(runs[0].get("consent") or "").startswith("guide:")},
        {"case": "单子已作废、作废原因是卡上填的", "seen": doc, "ok": doc.get("status") == "void" and doc.get("void_reason") == REASON},
    ]


cleanup = lib.cleanup
