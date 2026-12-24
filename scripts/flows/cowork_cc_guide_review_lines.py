"""流程用例：Cowork 版 CC 采购引导（documents 源，直写对话）复核卡加一行 / 删一行（共用复核卡，评估 2026-11-30-cc-erp-parity-docs P3：
Cowork 改识别结果同样能用）真页面：题卡逐题点 → 复核卡上加一行填说明 / 数量 / 单价 / 金额，再加一行又删掉（主按钮变「确定」，
先填票面）→「确定」→ 判定卡问新行的入账方式 → 回到复核卡。库里：单据主页上的明细就是卡上留下的那一行（写回主页、记改动）。
造数与点法同 `cowork_cc_guide_docs_lib.py`（这张票识别出来没有明细）。

不点「立即录入」：实验账套 T.8 没报记账画像（``inventory_usage`` 未知），引导里带明细的票答了「入账方式」仍按预选留下
（Cowork 既有走法，11-30 P3 报主会话另查）；不带明细的票写入由 `cowork.cc.guide.purchase` 守住。"""
from __future__ import annotations

import cowork_cc_guide_docs_lib as lib
from cc_guide_review_lines_lib import answer_questions, edit_review, edit_then_press, press_confirm
from cc_lib import placed_case

TITLE = "Cowork 版 CC 采购引导复核卡：加一行填好、再加一行删掉 → 确定 → 新行的题 → 回到复核 → 改品名不失焦点写入 → 问改名那一行的科目 → 写入；单据主页明细是留下的那一行"
BUSINESS = "purchase"


def prepare(lab, manifest):
    return lib.prepare(lab, manifest, BUSINESS)


def steps(params, camera_code=None):
    base = lib.steps(params, camera_code)
    lines = edit_review("加删行", [["add"], ["fill", "lines.0.description", "flow extra"], ["fill", "lines.0.qty", "1"],
                                   ["fill", "lines.0.unit", "ลัง"],
                                   ["fill", "lines.0.unit_price", "100"], ["fill", "lines.0.amount", "100"], ["add"], ["remove", 1]],
                        shot="1-lines")
    # 加删行之后先填票面（引擎转成 at=fill，主按钮「确定」）：确定后新行的题（入不入账）在判定卡上问，再回复核「立即录入」
    # 回到复核后改说明、不失焦直接点「写入」（手机触屏同样）：最后这一改要先交、再确认（12-04 真机 C2）。品名改了＝这家对方没记过的
    # 「对方 × 品名」，确认时先按行问这一行的科目（12-14 同行判定口径，同 Express 一行一件物料），答完回复核再写入
    return [*base[:2], lines, press_confirm("加完确定"), answer_questions(),
            edit_then_press("改完马上写入", "lines.0.description", " C2", wait_for="asked"),
            answer_questions("改名后的题"), press_confirm("写入", wait_for="result", shot="2-written")]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    edited = by.get("加删行") or {}
    pressed, written = by.get("改完马上写入") or {}, by.get("写入") or {}
    return [
        {"case": "复核卡能加行、能删行：加一行填好、再加一行删掉，最后一行、不挡写入", "seen": edited,
         "ok": bool(edited.get("ok")) and edited.get("lines") == 1 and bool(edited.get("enabled"))
         and not any(d.get("blocking") for d in edited.get("docs") or []) and edited.get("confirm") == "确定"},
        {"case": "加完点「确定」不写：新行的题在判定卡上问，答完回到复核", "seen": {"next": by.get("加完确定"), "asked": by.get("判定卡")},
         "ok": not (by.get("加完确定") or {}).get("result") and bool((by.get("判定卡") or {}).get("review"))
         and not (by.get("判定卡") or {}).get("stuck")},
        {"case": "改说明后不失焦当场点「写入」：先交这一格（问的就是改完的那一行），答完这一行的科目再写入成功（手机点按钮不一定失焦）",
         "seen": {"pressed": pressed, "asked": by.get("改名后的题"), "written": written},
         "ok": pressed.get("typed") == "flow extra C2" and "flow extra C2" in str(pressed.get("asked") or "")
         and bool((by.get("改名后的题") or {}).get("review")) and written.get("status") == "done"},
        placed_case("写入", written),
    ]


def verify(lab, manifest, params, camera_code=None):
    items = lab.python(manifest["site"], f"""
from pearnly_cowork.history import storage
doc = storage.project(storage.read({params['doc']!r}))
pages = doc.get("pages") or []
fields = (pages[0].get("fields") or {{}}) if pages else {{}}
print(json.dumps({{"items": [{{k: row.get(k) for k in ("name", "qty", "unit", "price", "subtotal")}} for row in fields.get("items") or []]}}, default=str))
""")
    return [
        {"case": "单据主页上的明细就是卡上留下的那一行（加的写回主页，单位也在，删掉的那行不在，写入前最后那一改也在）", "seen": items,
         "ok": items.get("items") == [{"name": "flow extra C2", "qty": "1", "unit": "ลัง", "price": "100", "subtotal": "100"}]},
    ]


cleanup = lib.cleanup
