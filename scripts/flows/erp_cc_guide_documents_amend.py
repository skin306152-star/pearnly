"""流程用例：ERP 版 CC「单据」引导修改采购单（作废重开，评估 2026-11-30-cc-erp-parity-docs P3）真页面：点菜单「单据」→ 修改 → 采购 →
选那张已提交、还没写进账本的单 → 确定交给采购引导 → 复核卡上改单号与第一行数量 →「确定」→ 判定卡（原单已定的物料、付款、仓库不再问）→
复核 →「写入」→ 结果卡。库里：原单已作废（作废原因「修改」）、新单已提交（来源同原单，``corrected_from`` = 原单），行上的物料 / 分类 /
预扣税 / 仓库与原单一致、只有改过的数量变了；网页列表里新单在、可接着作废。做法见 `erp_cc_guide_documents_manual_lib.py`。"""
from __future__ import annotations

import erp_cc_guide_documents_lib as documents_lib
import erp_cc_guide_documents_manual_lib as lib
from cc_guide_review_lines_lib import answer_questions, edit_review, press_confirm

TITLE = "ERP 版 CC「单据」修改采购单：选未写进账本的单 → 复核卡改单号与数量 → 确定 → 写入；原单已作废、新单已提交、行上物料分类预扣税仓库不丢"


def prepare(lab, manifest):
    params = lib.prepare(lab, manifest, original=True)
    return {**params, "doc_no": params["tag"].upper() + "-AM"}


def steps(params, camera_code=None):
    return [
        lib.open_clean(params), documents_lib.open_business("documents"),
        documents_lib.answer({"action": "amend", "direction": "purchase"}, name="选修改采购"),
        documents_lib.pick(params["doc"], key="item"),
        lib.hand_over(),
        edit_review("改票面", [["fill", "doc_no", params["doc_no"]], ["fill", "lines.0.qty", "3"]], shot="1-amended"),
        press_confirm("改完确定"),
        answer_questions(),
        press_confirm("写入", wait_for="result", shot="2-result"),
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    chose, handed, edited, nexted, asked, done = (by.get(k) or {} for k in ("选单", "交给采购引导", "改票面", "改完确定", "判定卡", "写入"))
    return [
        {"case": "修改的清单里有这张（已提交、还没写进账本），选上到复核", "seen": chose,
         "ok": bool(chose.get("picked")) or chose.get("skipped") is True},
        {"case": "确定后交给采购引导：先出复核卡改票面（原单的票面，主按钮「确定」）", "seen": handed,
         "ok": handed.get("business") == "purchase" and handed.get("confirm") == "确定" and "flow intake supplier" in (handed.get("text") or "")},
        {"case": "复核卡上改单号与第一行数量，不挡写入", "seen": edited,
         "ok": bool(edited.get("ok")) and not any(d.get("blocking") for d in edited.get("docs") or []) and bool(edited.get("enabled"))},
        {"case": "第一行写着原单的单位，只看不能改", "seen": edited.get("units"),
         "ok": [u.get("editable") for u in edited.get("units") or []] == [False] and bool(edited["units"][0].get("text"))},
        {"case": "改完点「确定」不写：接着出判定卡或复核", "seen": nexted,
         "ok": bool(nexted.get("clicked")) and nexted.get("status") not in ("done", "failed") and not nexted.get("result")},
        {"case": "判定卡不再问原单已定的物料与付款，回到复核卡，主按钮「写入」", "seen": asked,
         "ok": not asked.get("stuck") and bool(asked.get("review")) and asked.get("confirm") == "写入"
         and not any(word in (item.get("title") or "") for item in asked.get("asked") or [] for word in ("付款", "物料"))},
        {"case": "点「写入」：结果卡这一张已提交并排上写账", "seen": done,
         "ok": done.get("status") == "done" and len(done.get("rows") or []) == 1
         and all(r.get("status") not in ("failed", "withdrawn", "held", "") for r in done.get("rows") or [])},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lib.runs(lab, manifest, params)
    record = got.get("record") or {}
    made = record.get("purchase")
    old = lib.web_view(lab, manifest, params, params["original"])
    new = lib.web_view(lab, manifest, params, made) if made else {}
    before, head = params.get("original_lines") or [], params.get("original_head") or {}
    keep = ("product", "category", "warehouse", "wht_rate", "item_type")
    after = new.get("lines") or []
    voided = lib.web_void(lab, manifest, made) if made and new.get("status") == "submitted" else {}
    return [
        {"case": "交进采购引导的是一条记着原单的修改记录，已提交出新单", "seen": record,
         "ok": record.get("amends") == params["original"] and record.get("status") == "confirmed" and bool(made)},
        {"case": "原单已作废（网页「修改」同一条：作废原因「修改」）", "seen": old,
         "ok": old.get("status") == "void" and bool(old.get("void_reason"))},
        # 付款与来源对的是修改前的原单（原单作废后付款已冲回，is_paid 变 0）
        {"case": "新单已提交、修改自原单、来源同原单、单号是改过的、付款同修改前的原单", "seen": {"new": new, "before": head},
         "ok": new.get("status") == "submitted" and new.get("corrected_from") == params["original"] and new.get("source") == head.get("source")
         and new.get("doc_no") == params["doc_no"] and int(new.get("is_paid") or 0) == int(head.get("is_paid") or 0)
         and new.get("payment_method") == head.get("payment_method") and new.get("listed") is True},
        {"case": "行上的物料、分类、预扣税、仓库、入不入库与原单一致，只有改过的数量变成 3", "seen": {"before": before, "after": after},
         "ok": len(after) == len(before) == 1 and all(str(after[0].get(k) or "") == str(before[0].get(k) or "") for k in keep)
         and float(after[0].get("qty") or 0) == 3.0 and float(after[0].get("unit_price") or 0) == float(before[0].get("unit_price") or 0)},
        {"case": "新单网页「作废」同一个函数作废得了（能接着走后续动作）", "seen": voided, "ok": voided.get("status") == "void"},
    ]


cleanup = lib.cleanup
