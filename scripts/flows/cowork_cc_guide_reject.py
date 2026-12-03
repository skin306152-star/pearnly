"""流程用例：复核卡上点「拒绝」= 这几张这次不入账；结束的卡上「已拒绝 N」带「撤回」，点了回到待录（12-03 主会话口径）。

造数据与开卡同 `cowork_cc_guide_docs_lib`（一张识别完成的采购税票）；页面上：
1. 题卡逐题点完 → 复核卡（同采购引导）；
2. 点「拒绝」→ 卡收成一行「已拒绝 1」带「撤回」；单据上「已拒绝」标记是 1（读单据资源）；
3. 点「撤回」→ 那一行没有了「已拒绝」；标记回 0。
读回（实验栈库里）：这张票标「已拒绝」时 `cowork_list_documents` 的「等着录入」不列它，清掉后又列出；引导运行是 cancelled。
"""
from __future__ import annotations

import json

import cowork_cc_guide_docs_lib as lib
from cc_lib import JS

TITLE = "Cowork 版 CC 采购引导：复核卡点「拒绝」→ 卡上「已拒绝 1」、这张票不进等着录入 → 点「撤回」→ 回到等着录入"
BUSINESS = "purchase"
HELP = lib.HELP
FLAG = ("const flag=async(d)=>{try{const r=await fetch('/api/resource/'+encodeURIComponent('Cowork OCR History')+'/'+encodeURIComponent(d),"
        "{headers:{'Accept':'application/json'}}); const j=await r.json(); return (j.data||{}).guide_rejected;}catch(e){return 'err';}}; ")


def prepare(lab, manifest):
    return lib.prepare(lab, manifest, BUSINESS)


def steps(params, camera_code=None):
    base = lib.steps(params)
    doc = json.dumps(params["doc"])
    return [
        base[0], base[1], base[2],
        {"name": "拒绝", "shot": True, "file": "2-rejected", "js": JS + HELP + FLAG +
         "const b=card()?.querySelector('[data-slot=\"cc-guide-cancel\"]'); b?.click(); "
         "await until(()=>card()?.dataset.rejected,160); await sleep(600); "
         f"return {{clicked: !!b, rejected: card()?.dataset.rejected||'', text: card()?.innerText||'', "
         f"restore: !!card()?.querySelector('[data-slot=\"cc-guide-restore\"]'), flag: await flag({doc})}};"},
        {"name": "撤回", "shot": True, "file": "3-withdrawn", "js": JS + HELP + FLAG +
         "const b=card()?.querySelector('[data-slot=\"cc-guide-restore\"]'); b?.click(); "
         "await until(()=>card()&&!card().dataset.rejected,160); await sleep(600); "
         f"return {{clicked: !!b, rejected: card()?.dataset.rejected||'', status: card()?.dataset.status||'', flag: await flag({doc})}};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    review, rejected, back = (by.get(k) or {} for k in ("复核", "拒绝", "撤回"))
    doc = params["doc"]
    return [
        {"case": "复核卡：只有这一张票", "seen": review,
         "ok": bool(review.get("review")) and [d.get("doc") for d in review.get("docs") or []] == [doc]},
        {"case": "点「拒绝」：卡收成一行写「已拒绝 1」、带「撤回」；单据上的拒绝标记是 1", "seen": rejected,
         "ok": rejected.get("clicked") is True and rejected.get("rejected") == "1" and "已拒绝 1" in rejected.get("text", "")
         and rejected.get("restore") is True and str(rejected.get("flag")) == "1"},
        {"case": "点「撤回」：那一行没有了「已拒绝」，单据上的拒绝标记回 0", "seen": back,
         "ok": back.get("clicked") is True and not back.get("rejected") and back.get("status") == "cancelled"
         and str(back.get("flag")) == "0"},
    ]


def verify(lab, manifest, params, camera_code=None):
    # 「等着录入」真查一遍库：标上时不列、清掉后列出（同代录待录 / 资料区用的那个列表）
    out = lab.python(manifest["site"], f"""
from pearnly_cowork.assistant import tools
frappe.set_user({lib.USER!r})
run = frappe.db.get_value("Pearnly Assistant Guide Run", {params['run']!r}, "status")
def listed():
    found = json.loads(tools.list_documents({{"company": {params['company']!r}, "push_state": "waiting", "search": {params['number']!r}}}))
    return [row.get("name") for row in found.get("documents") or []]
frappe.db.set_value("Cowork OCR History", {params['doc']!r}, "guide_rejected", 1)
while_rejected = listed()
frappe.db.set_value("Cowork OCR History", {params['doc']!r}, "guide_rejected", 0)
after = listed()
frappe.db.commit()
print(json.dumps({{"run": run, "while_rejected": while_rejected, "after": after}}, default=str))
""")
    doc = params["doc"]
    return [
        {"case": "引导运行结束（cancelled）", "seen": out, "ok": out.get("run") == "cancelled"},
        {"case": "等着录入：标「已拒绝」时不列这张，清掉后列出", "seen": out,
         "ok": doc not in (out.get("while_rejected") or []) and doc in (out.get("after") or [])},
    ]


cleanup = lib.cleanup
