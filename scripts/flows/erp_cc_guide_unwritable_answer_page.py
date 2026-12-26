"""流程用例（页面版）：同 `erp_cc_guide_unwritable_answer` 的三张票（甲没供应商缺仓库、乙没供应商缺物料和仓库、丙有供应商缺仓库），
在 ERP 对话页上真点引导卡（D-111，12-25 真机：仓库题来回跳，「提交」永远点不动）。

逐题照推荐或第一项点、点「下一题」：每道题只出一次（标题不重复），不卡住；点完到复核卡，复核卡只列丙，甲、乙按写不了的原因留下；
库里三张的仓库都记下了。不点确定（这条只管出题与交上去；确定以后的写账由 `erp.cc.guide.purchase` 管）。造数据、收尾同站点版。
"""
from __future__ import annotations

import json

import erp_cc_guide_unwritable_answer as base
from cc_lib import JS

TITLE = "ERP CC 引导采购真页面：几张没读到供应商的票各缺仓库、物料加仓库，逐题点每题只出一次、不卡住，到复核卡写不了的按原因留下（12-25 D-111）"
CARD = "qa('[data-slot=\"cc-guide-run\"]').pop()"
HELP = "const card=()=>" + CARD + "; "

prepare, cleanup = base.prepare, base.cleanup


def steps(params, camera_code=None):
    return [
        {"name": "打开直写对话", "wait_ms": 6000, "js": JS +
         f"setTimeout(()=>location.assign('/assistant?c='+encodeURIComponent({json.dumps(params['session'])})),0); return true;"},
        {"name": "题卡", "js": JS + HELP +
         "await until(()=>card()&&(card().querySelector('[data-slot=\"cc-askq-option\"]')||card().querySelector('[data-slot=\"cc-guide-review\"]')),200); "
         "await sleep(600); const asked=[]; for(let k=0;k<12;k++){const c=card(); const opts=[...(c?.querySelectorAll('[data-slot=\"cc-askq-option\"]')||[])]; "
         " if(!opts.length) break; const title=c.querySelector('[data-slot=\"cc-askq-question\"]')?.innerText.trim()||''; "
         " const hit=opts.find(o=>o.querySelector('[data-slot=\"badge\"]'))||opts[0]; asked.push((c.querySelector('[data-slot=\"cc-askq-pager\"]')?.innerText.trim()||'')+' '+title); "
         " if(!hit.hasAttribute('data-checked')) hit.click(); await sleep(250); "
         " await until(()=>!c.querySelector('[data-slot=\"cc-askq-option\"] input[disabled]'),80); "
         " if((c.querySelector('[data-slot=\"cc-askq-question\"]')?.innerText.trim()||'')!==(title)) continue; "
         " const next=c.querySelector('[data-slot=\"cc-askq-next\"]'); if(!next||next.disabled) return {asked, stuck: title}; "
         " const before=c.innerText; next.click(); await turned(card,before); await sleep(500);} "
         "return {asked, left: !!card()?.querySelector('[data-slot=\"cc-askq-option\"]')};"},
        {"name": "复核", "shot": True, "file": "1-review", "js": JS + HELP +
         "await until(()=>card()?.querySelector('[data-slot=\"cc-guide-review\"][data-source=\"documents\"]'),200); await sleep(1200); "
         "const r=card()?.querySelector('[data-slot=\"cc-guide-review\"]'); "
         "return {review: !!r, docs: [...(r?.querySelectorAll('[data-slot=\"cc-guide-doc\"]')||[])].map(d=>d.dataset.doc), text: r?.innerText||''};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    asked, review = by.get("题卡") or {}, by.get("复核") or {}
    titles = asked.get("asked") or []   # 「第几题 / 共几题」加标题
    return [
        # 丙可写，仓库定了以后可能接着问账本那边的依赖题（同站点别的流程改过账套主档时），题数不写死；甲、乙的题不许跳回来
        {"case": "逐题点：甲仓库、乙物料和仓库、丙仓库（及丙的依赖题）每道只出一次，没有卡住、点完不再出题", "seen": asked,
         "ok": len(titles) >= 4 and len(set(titles)) == len(titles) and not asked.get("stuck") and not asked.get("left")},
        {"case": "复核卡：只列丙（有供应商的那张）", "seen": review,
         "ok": bool(review.get("review")) and review.get("docs") == [params["ids"][2]]},
        {"case": "留下的甲、乙写明缺的是供应商，不再只说「部分字段无法确认」（用户 12-26）", "seen": review.get("text"),
         "ok": "缺少供应商" in (review.get("text") or "") and "部分字段无法确认" not in (review.get("text") or "")},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from pearnly_erp_portal.integrations import intake
print(json.dumps({{which: json.loads(frappe.db.get_value(intake.DOCTYPE, record, "line_choices") or "{{}}").get("warehouse") or ""
                  for which, record in {params['names']!r}.items()}}))
""")
    return [{"case": "三张的仓库都记到了收单记录上", "seen": got, "ok": all(got.get(which) for which in "abc")}]
