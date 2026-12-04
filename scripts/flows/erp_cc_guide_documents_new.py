"""流程用例：ERP 版 CC「单据」引导手工新建采购（评估 2026-11-30-cc-erp-parity-docs P3）真页面：点菜单「单据」→ 新建 → 采购 → 确定交给
采购引导 → 复核卡上填空白票（单号、供应商、税号；加一行填说明 / 数量 / 单价；再加一行又删掉）→「确定」→ 判定卡（付款、行物料、Express
那几项）→ 复核 →「写入」→ 结果卡。库里：收单记录没有文件、提交成采购单（来源 cc、已提交、行与卡上填的一致）；网页采购列表里有它、
网页「作废」同一个函数作废得了（能接着走后续动作）。做法见 `erp_cc_guide_documents_manual_lib.py`。"""
from __future__ import annotations

import erp_cc_guide_documents_lib as documents_lib
import erp_cc_guide_documents_manual_lib as lib
from cc_guide_review_lines_lib import answer_questions, edit_review, press_confirm, try_refused

TITLE = "ERP 版 CC「单据」手工新建采购：空白票在复核卡上填（加行 / 删行）→ 确定 → 判定卡 → 写入；网页列表里已提交、行一致、可作废"
SUPPLIER, TAX = "flow manual supplier", "9999999999994"


def prepare(lab, manifest):
    params = lib.prepare(lab, manifest, original=False)
    return {**params, "doc_no": params["tag"].upper() + "-NEW"}


def steps(params, camera_code=None):
    return [
        lib.open_clean(params), documents_lib.open_business("documents"),
        documents_lib.answer({"action": "new", "direction": "purchase"}, name="选新建采购"),
        lib.hand_over(),
        edit_review("填票面", [["fill", "doc_no", params["doc_no"]], ["fill", "party_name", SUPPLIER], ["fill", "party_tax", TAX],
                              ["add"], ["fill", "lines.0.description", "flow pen"], ["fill", "lines.0.qty", "3"],
                              ["fill", "lines.0.unit_price", "20"], ["add"], ["fill", "lines.1.description", "flow drop"],
                              ["remove", 1]], shot="1-filled"),
        try_refused("数量填字母", "lines.0.qty", "abc"),
        press_confirm("填完确定"),
        answer_questions(),
        press_confirm("写入", wait_for="result", shot="2-result"),
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    chose, handed, filled, nexted, asked, done = (by.get(k) or {} for k in ("选新建采购", "交给采购引导", "填票面", "填完确定", "判定卡", "写入"))
    return [
        {"case": "「单据」卡选新建、采购，到复核（不选单）", "seen": chose, "ok": chose.get("status") in ("reviewing", "asking")},
        {"case": "确定后交给采购引导：先出复核卡填票面（一张空白票、能加行，主按钮「确定」不是「写入」）", "seen": handed,
         "ok": bool(handed.get("clicked")) and handed.get("business") == "purchase" and handed.get("source") == "documents"
         and len(handed.get("docs") or []) == 1 and handed.get("confirm") == "确定"},
        {"case": "复核卡上填好单号、供应商、税号，加一行填说明 / 数量 / 单价，再加一行删掉：最后一行、不挡写入", "seen": filled,
         "ok": bool(filled.get("ok")) and filled.get("lines") == 1 and bool(filled.get("enabled"))
         and not any(d.get("blocking") for d in filled.get("docs") or [])},
        {"case": "数量填字母：服务端拒收，卡上说「单号、日期或金额有误」，格子回到原来的数，不出「处理出错」（12-04 真机 E9）",
         "seen": by.get("数量填字母"),
         "ok": (by.get("数量填字母") or {}).get("said") == "单号、日期或金额有误" and (by.get("数量填字母") or {}).get("after") == "3"
         and not (by.get("数量填字母") or {}).get("errors")},
        {"case": "填完点「确定」不写：接着出判定卡（或没有题直接到复核）", "seen": nexted,
         "ok": bool(nexted.get("clicked")) and nexted.get("status") not in ("done", "failed") and not nexted.get("result")},
        {"case": "判定卡逐题点完回到复核卡，主按钮是「写入」", "seen": asked,
         "ok": not asked.get("stuck") and bool(asked.get("review")) and asked.get("confirm") == "写入"},
        {"case": "点「写入」：结果卡这一张已提交并排上写账（实验栈没有电脑来领，不说已录入）", "seen": done,
         "ok": done.get("status") == "done" and len(done.get("rows") or []) == 1
         and all(r.get("status") not in ("failed", "withdrawn", "held", "") for r in done.get("rows") or [])},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lib.runs(lab, manifest, params)
    runs, record = got.get("runs") or [], got.get("record") or {}
    by = {run.get("business"): run for run in runs}
    made = record.get("purchase")
    web = lib.web_view(lab, manifest, params, made) if made else {}
    voided = lib.web_void(lab, manifest, made) if made and web.get("status") == "submitted" else {}
    lines = web.get("lines") or []
    return [
        {"case": "单据卡与采购引导两次运行都办完，同意都是页面上那一下", "seen": runs,
         "ok": all((by.get(b) or {}).get("status") == "done"
                   and str((by.get(b) or {}).get("consent") or "").startswith(f"guide:{(by.get(b) or {}).get('name')}:")
                   for b in ("documents", "purchase"))},
        {"case": "收单记录没有文件（手工新建）、来源 cc、已提交出采购单", "seen": record,
         "ok": record.get("status") == "confirmed" and record.get("source") == "cc" and not record.get("source_file_name")
         and bool(made) and not record.get("amends")},
        {"case": "网页采购列表里有这张、已提交，单号 / 供应商 / 行与卡上填的一致（一行：flow pen × 3 @ 20）", "seen": web,
         "ok": web.get("listed") is True and web.get("status") == "submitted" and web.get("source") == "cc"
         and web.get("doc_no") == params["doc_no"] and web.get("supplier_name") == SUPPLIER
         and [(row.get("description"), float(row.get("qty") or 0), float(row.get("unit_price") or 0)) for row in lines]
         == [("flow pen", 3.0, 20.0)] and bool(lines[0].get("product"))},
        {"case": "网页「作废」同一个函数作废得了（能接着走后续动作）", "seen": voided, "ok": voided.get("status") == "void"},
    ]


cleanup = lib.cleanup
