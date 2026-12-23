"""流程共用片段：代录待录清单的开始前卡上，有已写进账本的同一张票（用户 12-23「也问一句，两个入口保持一致」「合并和逐张做成可选」）。
原来这张卡不问、直接跳过。备数照对话里交票那几条（`{erp,cowork}_cc_guide_operator_same_ticket.prepare`），把它开的引导卡取消——
票留在待录清单里，只剩开始前卡。页面上：

- 说一句要录 → 开始前卡先出「已入账」：一张出原题；几张先出总题，选「逐张选择」才出每张那题；都不预选；
- 答完接着别的题（付款），选了「再写一次」的那几张没定的项也照问；
- 说写入 → 计划里：再写一次的与没录过的在要写的里，不入账的列在跳过里、原因「已入账」；说录吧 → 交进代录。
只记库、不真写账本；实验栈没有电脑来领、不调识别，模型换成实验室的假智能体。
"""
from __future__ import annotations

import json

import cc_guide_same_ticket_lib as same
from cc_lib import JS

ASK = "[data-slot=\"cc-op-before-ask\"]"


def prepare(base, lab, manifest, entered):
    params = base.prepare(lab, manifest, entered=entered, plain=1)
    lab.python(manifest["site"], f"""
from pearnly_core.assistant.guide import run
for name in frappe.get_all(run.DOCTYPE, filters={{"session_id": {params['session']!r}}}, pluck="name"):
    frappe.db.set_value(run.DOCTYPE, name, "status", "cancelled")
frappe.db.commit()
print("{{}}")
""")
    return params


def steps(params, pick, each=None):
    plan = "写入 [lab-tool]" + json.dumps({"name": "pearnly_write_plan", "input": {"documents": [*params["entered"], *params["plain"]]}}) + "[/lab-tool]"
    return [
        {"name": "打开代录对话", "wait_ms": 6000, "js": JS +
         f"setTimeout(()=>location.assign('/assistant?c='+encodeURIComponent({json.dumps(params['session'])})),0); return true;"},
        {"name": "开始前卡", "shot": True, "file": "1-question", "js": JS +
         "await until(composerReady,240); const said=await say('把待录的票录进 Express'); "
         f"const got=await until(()=>q('{ASK} [data-slot=\"cc-askq-option\"]'),240); await sleep(800); return {{said: !!said, got: !!got}};"},
        {"name": "作答", "shot": True, "file": "2-answered", "js": JS +
         f"const PICK={json.dumps(pick)}, EACH={json.dumps(each or {})}; const card=()=>q('{ASK}'); const asked=[]; "
         "for(let k=0;k<24;k++){ await until(()=>!card()||card().querySelector('[data-slot=\"cc-askq-next\"]'),80); const c=card(); "
         " const opts=[...(c?.querySelectorAll('[data-slot=\"cc-askq-option\"]')||[])]; if(!opts.length) break; "
         " const title=c.querySelector('[data-slot=\"cc-askq-question\"]')?.innerText.trim()||'', text=c.innerText; "
         " const label=o=>o.querySelector('.cc-askq-label')?.innerText.trim()||''; const on=o=>o.hasAttribute('data-checked')||o.getAttribute('aria-checked')==='true'; "
         " const preset=opts.some(on); const whole=opts.some(o=>label(o)==='逐张选择'); "
         " const mine=whole?'':Object.entries(EACH).find(([n])=>text.includes(n+' · '))?.[1]||''; "
         " const hit=opts.find(o=>label(o)===(mine||PICK))||opts.find(on)||opts[0]; asked.push({title, text, options: opts.map(label), picked: label(hit), preset}); "
         " if(!on(hit)) hit.click(); await sleep(700); "
         " if(card()?.innerText===text||card()?.querySelector('[data-slot=\"cc-askq-option\"][data-checked]')){ const n=card()?.querySelector('[data-slot=\"cc-askq-next\"]'); if(n&&!n.disabled) n.click(); } "
         " await sleep(1500); } "
         "await until(()=>q('[data-slot=\"cc-op-before\"]'),120); await sleep(800); "
         "return {asked, left: !!card(), written: qa('[data-slot=\"cc-op-written\"]').map(e=>e.innerText.trim())};"},
        {"name": "建写入计划", "js": JS + f"await say({json.dumps(plan)}); await until(()=>!!toolResult('pearnly_write_plan'),240); "
         "const r=toolResult('pearnly_write_plan')||{}; return {status: r.status||'', plan: r.plan||'', documents: r.documents||[], "
         "skipped: (r.skipped||[]).map(s=>({doc_id:s.doc_id, reason:s.reason, docnum:s.docnum||''}))};"},
        {"name": "开始", "shot": True, "file": "3-started", "js": JS +
         "const planId=(toolResult('pearnly_write_plan')||{}).plan||''; if(!planId) return {error:'no plan'}; "
         "await until(()=>!!q('button.aui-composer-send'),80); "
         "await say('录吧 [lab-tool]'+JSON.stringify({name:'pearnly_write_start', input:{plan:planId}})+'[/lab-tool]'); "
         "await until(()=>!!toolResult('pearnly_write_start'),240); const r=toolResult('pearnly_write_start')||{}; "
         "return {status: r.status||'', documents: r.documents||[], handed: ((r.handed||{}).results||[]).map(x=>({doc_id:x.doc_id, status:x.status}))};"},
    ]


def chosen(params, pick, each=None):
    return {doc: pick for doc in params["entered"]} if pick in (same.SKIP, same.AGAIN) else same.answers_of(params, pick, each)


def judge(params, results, pick, each=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    card, plan, started = by.get("作答") or {}, by.get("建写入计划") or {}, by.get("开始") or {}
    asked = [q for q in card.get("asked") or [] if q.get("title") == "已入账"]
    several = len(params["entered"]) > 1
    whole, singles = (asked[:1], asked[1:]) if several else ([], asked)
    want = chosen(params, pick, each)
    write = {doc for doc, value in want.items() if value == same.AGAIN} | set(params["plain"])
    skip = {doc: "already_entered" for doc, value in want.items() if value == same.SKIP}
    listed = "\n".join(card.get("written") or [])
    return [
        {"case": "开始前卡先问「已入账」、不预选、题下有票号与单号：一张出原题，几张先出总题", "seen": asked,
         "ok": bool(asked) and not any(q["preset"] for q in asked) and all(f"{n} · {same.DOCNUM}" in asked[0]["text"] for n in params["entered"].values())
         and asked[0]["options"] == ([same.ALL_SKIP, same.ALL_AGAIN, same.EACH] if several else [same.SKIP, same.AGAIN])},
        {"case": "选「逐张选择」每张接着一题，选「全部…」不再逐张问", "seen": singles,
         "ok": len(singles) == (len(params["entered"]) if pick == same.EACH or not several else 0)
         and all(q["options"] == [same.SKIP, same.AGAIN] for q in singles)},
        {"case": "题都答完、没有卡住；卡上只剩不入账的写着单号", "seen": {"left": card.get("left"), "written": card.get("written")},
         "ok": not card.get("left") and len(card.get("written") or []) == len(skip)
         and all((params["entered"][doc] + " " in listed.replace("\n", " ")) for doc in skip)},
        {"case": "写入计划：再写一次的与没录过的要写；不入账的列在跳过里，原因已入账、带单号", "seen": plan,
         "ok": plan.get("status") == "ready" and set(plan.get("documents") or []) == write
         and {s["doc_id"]: s["reason"] for s in plan.get("skipped") or []} == skip and all(s["docnum"] == same.DOCNUM for s in plan.get("skipped") or [])},
        {"case": "开始：正好这几张交进代录", "seen": started,
         "ok": started.get("status") == "started" and {h["doc_id"] for h in started.get("handed") or []} == write},
    ]


def verified(params, got, pick, each=None):
    want = {**{doc: int(value == same.AGAIN) for doc, value in chosen(params, pick, each).items()}, **{doc: 1 for doc in params["plain"]}}
    return [{"case": "库里：再写一次的与没录过的各只有一件写账件，不入账的没有", "seen": got, "ok": got == want}]


def flow(base, pick, entered=3, choose=None):
    each = lambda params: choose(list(params["entered"].values())) if choose else None
    return (lambda lab, manifest: prepare(base, lab, manifest, entered),
            lambda params, camera_code=None: steps(params, pick, each(params)),
            lambda params, results, camera_code=None: judge(params, results, pick, each(params)),
            lambda lab, manifest, params, camera_code=None: verified(params, base.written(lab, manifest, params), pick, each(params)),
            base.cleanup)
