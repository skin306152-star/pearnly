"""流程用例：Cowork 版 CC 采购引导（documents 源，直写对话）复核卡加一行 / 删一行（共用复核卡，评估 2026-11-30-cc-erp-parity-docs P3：
Cowork 改识别结果同样能用）真页面：题卡逐题点 → 复核卡上加一行填说明 / 数量 / 单价 / 金额，再加一行又删掉 →「立即录入」→ 结果卡。
库里：单据主页上的明细就是卡上留下的那一行（写回主页、记改动），引导运行 done、票照常推向本对话账套。造数与点法同
`cowork_cc_guide_docs_lib.py`（这张票识别出来没有明细）。"""
from __future__ import annotations

import cowork_cc_guide_docs_lib as lib
from cc_guide_review_lines_lib import answer_questions, edit_review, press_confirm

TITLE = "Cowork 版 CC 采购引导复核卡：加一行填好、再加一行删掉 → 立即录入；单据主页明细是留下的那一行，运行 done、推向本对话 T.8"
BUSINESS = "purchase"


def prepare(lab, manifest):
    return lib.prepare(lab, manifest, BUSINESS)


def steps(params, camera_code=None):
    base = lib.steps(params, camera_code)
    lines = edit_review("加删行", [["add"], ["fill", "lines.0.description", "flow extra"], ["fill", "lines.0.qty", "1"],
                                   ["fill", "lines.0.unit_price", "100"], ["fill", "lines.0.amount", "100"], ["add"], ["remove", 1]],
                        shot="1-lines")
    # 加删行之后先填票面（引擎转成 at=fill，主按钮「确定」）：确定后新行的题（入不入账）在判定卡上问，再回复核「立即录入」
    return [*base[:2], lines, press_confirm("加完确定"), answer_questions(), *base[2:]]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    edited = by.get("加删行") or {}
    return [
        {"case": "复核卡能加行、能删行：加一行填好、再加一行删掉，最后一行、不挡写入", "seen": edited,
         "ok": bool(edited.get("ok")) and edited.get("lines") == 1 and bool(edited.get("enabled"))
         and not any(d.get("blocking") for d in edited.get("docs") or []) and edited.get("confirm") == "确定"},
        {"case": "加完点「确定」不写：新行的题在判定卡上问，答完回到复核", "seen": {"next": by.get("加完确定"), "asked": by.get("判定卡")},
         "ok": not (by.get("加完确定") or {}).get("result") and bool((by.get("判定卡") or {}).get("review"))
         and not (by.get("判定卡") or {}).get("stuck")},
        *lib.judge(params, results, camera_code),
    ]


def verify(lab, manifest, params, camera_code=None):
    items = lab.python(manifest["site"], f"""
from pearnly_cowork.history import storage
doc = storage.project(storage.read({params['doc']!r}))
pages = doc.get("pages") or []
fields = (pages[0].get("fields") or {{}}) if pages else {{}}
print(json.dumps({{"items": [{{k: row.get(k) for k in ("name", "qty", "price", "subtotal")}} for row in fields.get("items") or []]}}, default=str))
""")
    return [
        {"case": "单据主页上的明细就是卡上留下的那一行（加的写回主页，删掉的那行不在）", "seen": items,
         "ok": items.get("items") == [{"name": "flow extra", "qty": "1", "price": "100", "subtotal": "100"}]},
        *lib.verify(lab, manifest, params, camera_code),
    ]


cleanup = lib.cleanup
