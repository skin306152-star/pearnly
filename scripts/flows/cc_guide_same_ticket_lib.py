"""流程共用片段：代录对话里交票，其中有已写进账本的同一张票（D-24，用户 12-23「也问一句，两个入口保持一致」）。
ERP（`erp_cc_guide_operator_same_ticket.py` / `…_again.py`）与 Cowork（`cowork_cc_guide_operator_same_ticket.py` / `…_again.py`）
只差备数，页面点法与判据同一份：

- 交两张：一张录过、一张没录过。录过的那张出「已入账」一题（不入账 / 再写一次），题下有票号与账本里那张的单号，不预选；
- 选「不入账」：只留下那一张，复核卡写「票号 · 待选择 · 单号」，结果行「已入账 · 已跳过 · 单号」；没录过的照常交；
- 选「再写一次」：两张都交，录过的那张只有一件写账。

另一张不是写成的，而是还在排队、或就在这次一起交的几张里（D-209，``told``）：同一道题，标题「重复单据」。

录过的有几张时（``several_*``，用户 12-23「合并和逐张做成可选」）：前面先出一道总题「全部不入账 / 全部再写一次 / 逐张选择」，
选「全部…」只点这一题，选「逐张选择」接着出每张那题、各答各的。
只记库、不真写账本；实验栈没有电脑来领、不调识别、不经模型。
"""
from __future__ import annotations

import json

from cc_guide_review_lines_lib import HELP, press_confirm
from cc_lib import JS

SKIP, AGAIN = "不入账", "再写一次"
ALL_SKIP, ALL_AGAIN, EACH = "全部不入账", "全部再写一次", "逐张选择"
DOCNUM = "RR0009123"
# 同一张票的另一张此刻怎样 → (题的标题, 题下票号后面那句, 复核卡 / 结果行上的字)：已写成、还在排队、这次一起交的（D-209）
ENTERED, QUEUED, TWICE = ("已入账", DOCNUM, ("已入账", DOCNUM)), ("重复单据", "排队中", ("排队中",)), ("重复单据", "", ("重复单据",))


def steps(params, pick: str, each=None) -> list:
    """``pick``：「已入账」那题（几张时是总题）点哪一项；``each``：``{票号: 选项}``，总题选了逐张时每张各点哪一项。"""
    return [
        {"name": "打开代录对话", "wait_ms": 6000, "js": JS +
         f"setTimeout(()=>location.assign('/assistant?c='+encodeURIComponent({json.dumps(params['session'])})),0); return true;"},
        {"name": "题卡", "shot": True, "file": "1-question", "js": JS + HELP + f"const PICK={json.dumps(pick)}, EACH={json.dumps(each or {})}; "
         "await until(()=>card()&&card().querySelector('[data-slot=\"cc-askq-option\"]'),200); await sleep(800); const asked=[]; let clicks=0; "
         "for(let k=0;k<20;k++){ const c=card(); const opts=[...(c?.querySelectorAll('[data-slot=\"cc-askq-option\"]')||[])]; if(!opts.length) break; "
         "const title=c.querySelector('[data-slot=\"cc-askq-question\"]')?.innerText.trim()||''; const text=c.innerText; "
         "const label=o=>o.querySelector('.cc-askq-label')?.innerText.trim()||''; "
         "const preset=opts.some(o=>o.hasAttribute('data-checked')); "
         # 每张那题按题下的票号认（票号后面跟「 · 单号」，一张的票号是另一张的开头时不认错）；总题列着几张票号，只认 PICK
         "const mine=opts.some(o=>label(o)===\"逐张选择\")?'':Object.entries(EACH).find(([n])=>text.includes(n+' · '))?.[1]||''; "
         "const hit=opts.find(o=>label(o)===(mine||PICK))||opts.find(o=>o.querySelector('[data-slot=\"badge\"]'))||opts[0]; "
         "asked.push({title, text, options: opts.map(label), picked: label(hit), preset}); "
         "if(!hit.hasAttribute('data-checked')){ hit.click(); clicks++; } await sleep(700); "
         # 点了选项自己翻到下一题的不用再点；还停在这一题的点「下一步 / 提交」
         "if(card()?.innerText===text||card()?.querySelector('[data-slot=\"cc-askq-next\"]')&&card()?.querySelector('[data-slot=\"cc-askq-option\"][data-checked]')){ "
         " const next=card()?.querySelector('[data-slot=\"cc-askq-next\"]'); if(next&&!next.disabled){ const before=card().innerText; next.click(); clicks++; await turned(card,before); } } "
         "await sleep(700); } "
         "await until(()=>card()?.querySelector('[data-slot=\"cc-guide-review\"]'),200); await sleep(800); "
         "const held=[...(card()?.querySelectorAll('[data-slot=\"cc-guide-held\"]')||[])].map(e=>e.innerText.trim()); "
         "return {asked, clicks, held, docs: [...(card()?.querySelectorAll('[data-slot=\"cc-guide-doc\"]')||[])].map(d=>d.dataset.doc), review: !!card()?.querySelector('[data-slot=\"cc-guide-review\"]')};"},
        press_confirm("写入", wait_for="result", shot="2-result"),
    ]


def judge(params, results, pick: str, told=ENTERED) -> list:
    title, detail, held = told
    by = {r.get("step"): r.get("value") or {} for r in results}
    card, done = by.get("题卡") or {}, by.get("写入") or {}
    entered = [q for q in card.get("asked") or [] if q.get("title") == title]
    rows = {r.get("doc"): r.get("status") for r in done.get("rows") or []}
    text = done.get("text") or ""
    out = [
        {"case": "录过（或另一张还没写完）的每张一题、标题照实：不入账 / 再写一次，不预选，题下有票号与那张此刻怎样", "seen": card.get("asked"),
         "ok": len(entered) == len(params["entered"]) and all(
             q["options"] == [SKIP, AGAIN] and not q["preset"] and detail in q["text"] for q in entered)
         and all(any(number in q["text"] for q in entered) for number in params["entered"].values())},
        {"case": "题点完到复核卡，没有卡住", "seen": {"review": card.get("review"), "clicks": card.get("clicks")}, "ok": bool(card.get("review"))},
    ]
    if pick == SKIP:
        out += [
            {"case": "复核卡只留下录过的，每张写「票号 · 待选择 · 单号」；没录过的照常", "seen": card,
             "ok": sorted(card.get("docs") or []) == sorted(params["plain"]) and all(
                 any(f"{number} · 待选择 · {held[-1]}" in line for line in card.get("held") or []) for number in params["entered"].values())},
            {"case": "结果行：录过的已入账 · 已跳过、带票号与单号；没录过的交出去了", "seen": done,
             "ok": all(rows.get(doc) == "held" and number in text for doc, number in params["entered"].items())
             and all(word in text for word in ("已跳过", *held))
             and all(rows.get(doc) not in (None, "", "held", "failed") for doc in params["plain"])},
        ]
    else:
        out.append({"case": "两种都交出去了，没有留下的", "seen": {"card": card.get("held"), "done": done},
                    "ok": not card.get("held") and len(rows) == len(params["entered"]) + len(params["plain"])
                    and all(status not in ("", "held", "failed", "withdrawn") for status in rows.values())})
    return out


def verified(params, got: dict, pick: str) -> list:
    """``got``：``{单: 写账件（没撤的）几件}``。"""
    want = {**{doc: 0 if pick == SKIP else 1 for doc in params["entered"]}, **{doc: 1 for doc in params["plain"]}}
    return [{"case": "库里：没录过的一件写账；录过的" + ("没有交" if pick == SKIP else "也只有一件"), "seen": got, "ok": got == want}]


def answers_of(params, pick: str, each=None) -> dict:
    """``{录过的单: 不入账 / 再写一次}``：总题选「全部…」的都一样，选逐张的照各自。"""
    one = {ALL_SKIP: SKIP, ALL_AGAIN: AGAIN}.get(pick)
    return {doc: one or (each or {})[number] for doc, number in params["entered"].items()}


def judge_several(params, results, pick: str, each=None) -> list:
    by = {r.get("step"): r.get("value") or {} for r in results}
    card, done = by.get("题卡") or {}, by.get("写入") or {}
    entered = [q for q in card.get("asked") or [] if q.get("title") == "已入账"]
    whole, singles = entered[:1], entered[1:]
    numbers, chosen = params["entered"], answers_of(params, pick, each)
    left = {numbers[doc] for doc, value in chosen.items() if value == SKIP}
    rows = {r.get("doc"): r.get("status") for r in done.get("rows") or []}
    held = card.get("held") or []
    return [
        {"case": "先出一道总题：全部不入账 / 全部再写一次 / 逐张选择，不预选，题下有每张的票号与单号、共几张", "seen": whole,
         "ok": bool(whole) and whole[0]["options"] == [ALL_SKIP, ALL_AGAIN, EACH] and not whole[0]["preset"]
         and all(f"{number} · {DOCNUM}" in whole[0]["text"] for number in numbers.values()) and f"{len(numbers)} 张" in whole[0]["text"]},
        {"case": "选「逐张选择」每张接着一题；选「全部…」不再逐张问", "seen": singles,
         "ok": len(singles) == (len(numbers) if pick == EACH else 0) and all(
             q["options"] == [SKIP, AGAIN] and not q["preset"] and DOCNUM in q["text"] for q in singles)},
        {"case": "题点完到复核卡，没有卡住；不入账的留下、每张一行说清是哪张", "seen": {"review": card.get("review"), "clicks": card.get("clicks"), "held": held},
         "ok": bool(card.get("review")) and len(held) == len(left) and all(any(f"{n} · 待选择 · {DOCNUM}" in line for line in held) for n in left)},
        {"case": "写入后：不入账的已跳过，再写一次的与没录过的都交出去了", "seen": done,
         "ok": all(rows.get(doc) == "held" if value == SKIP else rows.get(doc) not in (None, "", "held", "failed", "withdrawn")
                   for doc, value in {**chosen, **{doc: AGAIN for doc in params["plain"]}}.items())},
    ]


def verified_several(params, got: dict, pick: str, each=None) -> list:
    want = {**{doc: int(value == AGAIN) for doc, value in answers_of(params, pick, each).items()}, **{doc: 1 for doc in params["plain"]}}
    return [{"case": "库里：不入账的没有写账件，再写一次的与没录过的各只有一件", "seen": got, "ok": got == want}]


def several(base, pick: str, choose=None):
    """一条「录过的有三张」的流程要的几个函数：``base`` 是单张那条流程（备数、取库里的数、收尾照用）；``choose``：按备好的数定每张选什么。"""
    each = lambda params: choose(list(params["entered"].values())) if choose else None

    def prepare(lab, manifest):
        return base.prepare(lab, manifest, entered=3, plain=1)

    def run(params, camera_code=None):
        return steps(params, pick, each(params))

    def judge_(params, results, camera_code=None):
        return judge_several(params, results, pick, each(params))

    def verify(lab, manifest, params, camera_code=None):
        return verified_several(params, base.written(lab, manifest, params), pick, each(params))

    return prepare, run, judge_, verify, base.cleanup
