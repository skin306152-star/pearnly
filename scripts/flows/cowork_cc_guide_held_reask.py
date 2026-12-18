"""流程用例：引导卡上这次没答的题留下的票（复核卡「待选择」），点那一行重新出题，答了票回到复核、能写入。

12-03 窗口 5 拼车实测：多页题卡第 2 页还在读就按了 Ctrl↵，整张卡按没答提交，票被留下，复核卡只剩「待选择」、没有再答的入口，
只能拒绝重来。现在「待选择」那组是一个按钮（``cc-guide-held[data-reason=held]``），点了只把这几张的题重新出（`run.reopen(…, "held")`）。

造数据与开卡同 `cowork_cc_guide_docs_lib`（一张识别完成的采购税票，付款方式不记、题卡会问）。写账题现在必选、卡上没有「跳过」
（提问重做 12-16），页面点不出「没答」：准备时由服务端替这张卡交一份空答案（同旧版卡片 / 中途提交交来的「这次没答」），票留在
「待选择」；之后全在页面上点：
1. 打开对话：复核卡上「待选择 1」是能点的按钮、这张票不在可写的行里；
2. 点「待选择」那行 → 回到题卡，题又出来；
3. 逐题点推荐 / 第一项、提交 → 复核卡这张票在行里，没有「待选择」。
"""
from __future__ import annotations

import json

import cowork_cc_guide_docs_lib as lib
from cc_lib import JS

TITLE = "Cowork 版 CC 采购引导：这次没答、票留在「待选择」→ 点那一行重新出题 → 作答后票回到复核卡（12-03 窗口 5 拼车所见）"
BUSINESS = "purchase"
HELP = lib.HELP


def prepare(lab, manifest):
    params = lib.prepare(lab, manifest, BUSINESS)
    if not params.get("run"):
        return params
    # 这次没答：交一份空答案（题都问过、一题没定），票留在「待选择」
    held = lab.python(manifest["site"], f"""
from pearnly_core.assistant.guide import run
frappe.set_user({lib.USER!r})  # 引导运行只认本人（`run._locked`）：同建会话的那个用户
shown = run.answer({params["run"]!r}, {{"answers": []}})
frappe.db.commit()
print(json.dumps({{"outcome": shown.get("outcome") or "", "status": shown.get("status") or ""}}, default=str))
""")
    return {**params, "held_answer": held}


def steps(params, camera_code=None):
    prefer = json.dumps(lib.PREFER[BUSINESS])
    return [
        {"name": "打开对话", "wait_ms": 6000, "js": JS +
         f"setTimeout(()=>location.assign('/assistant?c='+encodeURIComponent({json.dumps(params['session'])})),0); return true;"},
        {"name": "待选择", "shot": True, "file": "1-held", "js": JS + HELP +
         "await until(()=>card()?.querySelector('[data-slot=\"cc-guide-review\"]'),160); await sleep(800); "
         "const held=card()?.querySelector('[data-slot=\"cc-guide-held\"][data-reason=\"held\"]'); "
         "return {held: held?held.innerText.trim():'', button: held?.tagName||'', "
         "docs: [...(card()?.querySelectorAll('[data-slot=\"cc-guide-doc\"]')||[])].map(d=>d.dataset.doc)};"},
        {"name": "点待选择", "shot": True, "file": "2-asked-again", "js": JS + HELP +
         "const held=card()?.querySelector('[data-slot=\"cc-guide-held\"][data-reason=\"held\"]'); held?.click(); "
         "const back=await until(()=>card()?.querySelector('[data-slot=\"cc-askq-option\"]'),120); "
         "return {clicked: !!held, back: !!back, title: card()?.querySelector('[data-slot=\"cc-askq-question\"]')?.innerText.trim()||''};"},
        {"name": "作答", "shot": True, "file": "3-review", "js": JS + HELP + f"const PREFER={prefer}; " +
         "for(let k=0;k<12;k++){const c=card(); const opts=[...(c?.querySelectorAll('[data-slot=\"cc-askq-option\"]')||[])]; if(!opts.length) break; "
         " const hit=opts.find(o=>o.querySelector('[data-slot=\"badge\"]'))||opts.find(o=>PREFER.includes(o.innerText.trim().split('\\n')[0]))||opts[0]; "
         " if(!hit.hasAttribute('data-checked')) hit.click(); await sleep(250); const next=c.querySelector('[data-slot=\"cc-askq-next\"]'); "
         " if(!next||next.disabled) return {stuck: true}; const before=c.innerText; next.click(); await until(()=>!card()||card().innerText!==before,80); await sleep(500);} "
         "await until(()=>card()?.querySelector('[data-slot=\"cc-guide-review\"]'),160); await sleep(800); "
         "return {docs: [...(card()?.querySelectorAll('[data-slot=\"cc-guide-doc\"]')||[])].map(d=>d.dataset.doc), "
         "held: !!card()?.querySelector('[data-slot=\"cc-guide-held\"][data-reason=\"held\"]')};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    held, again, done = (by.get(k) or {} for k in ("待选择", "点待选择", "作答"))
    doc = params["doc"]
    return [
        {"case": "这次没答：这张票留在「待选择」，那一行是能点的按钮，票不在可写的行里", "seen": {**held, "answer": params.get("held_answer")},
         "ok": bool(held.get("held")) and held.get("button") == "BUTTON" and doc not in (held.get("docs") or [])},
        {"case": "点「待选择」：回到题卡、题又出来", "seen": again, "ok": again.get("clicked") is True and again.get("back") is True},
        {"case": "作答后：这张票回到复核卡的行里，没有「待选择」", "seen": done,
         "ok": not done.get("stuck") and doc in (done.get("docs") or []) and done.get("held") is False},
    ]


def verify(lab, manifest, params, camera_code=None):
    return []


cleanup = lib.cleanup
