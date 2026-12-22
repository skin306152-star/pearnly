"""流程用例：Cowork 版 CC 代录对话里的采购引导整卡——同一卖方税号在这份账套有两个供应商档（同税号多档，12-14 每批必选、不预选、
不记忆），两张这家的进项票一起进代录（12-15 交接欠的「代录整卡场景的采购版」；销售版是 11-08 Sincere Ice 那 24 张的单元用例）。

造数据同 `cowork_cc_guide_operator_lib`（代录对话、本对话账套 T.8、同一税号两本同期账套），另把 T.8 读回的供应商换成同税号两个档，
开引导时交两张票：
1. 题卡第一题是「供应商编号」：两个档都在、都没勾、没有推荐标；点第二个档，其余题照推荐或第一项点完；
2. 复核卡两张、不挡写入；点确定，结果卡两张都交进代录。
库里：引导运行 done；两张都交进代录任务各一次；人选的档逐张记在每张票自己的键上（``purchase|税号|doc:这张票的记录名|名称``，12-22 起不按票号），
没有记成这家供应商通用的账套记忆。实验栈没有电脑来领代录任务。不连 Express、不调模型。
"""
from __future__ import annotations

import json
import uuid

import cc_conversation_ledger as ledger
import cowork_cc_guide_docs_lib as docs
import cowork_cc_guide_operator_lib as operator
from cc_lib import JS, placed_case

TITLE = "Cowork 版 CC 代录采购整卡（同税号两个供应商档、两张票）：先问「供应商编号」不预选，选第二个档后两张都交进代录，答案逐张记、不进账套记忆"
BUSINESS = "purchase"
USER = ledger.USER
TWINS = [("S-HQ", "Flow party HQ", "00000"), ("S-BR", "Flow party BR", "00002")]  # 编造
# 卡片左上角是这一题的描述句（提问重做 12-17：`choice.why.supplier_several`，取代题名「供应商编号」）
QUESTION = "此税号在账套里有多个供应商档案，请选择这张票对应的档案。"


def prepare(lab, manifest):
    site = manifest["site"]
    lab.python(site, f'frappe.db.set_value("User", {USER!r}, "language", "zh")\nfrappe.db.commit()\nprint("{{}}")')
    tag = "gs" + uuid.uuid4().hex[:6]
    stem = "FLOW-GS-" + uuid.uuid4().hex[:6].upper()
    twins = [{"code": code, "name": name, "tax_id": docs.OTHER_TAX, "branch": branch} for code, name, branch in TWINS]
    out = lab.python(site, docs._seed_code() + f"""
from pearnly_core.assistant import sessions
from pearnly_core.assistant.guide import run
pool.put_facts(frappe.get_doc("Cowork ERP Connection", conn["name"]), "flowt8",
               {{"reported_accounts": [{{"code": code, "name": code}} for code in ("A", "V", "P", "S", "O", "R", "5300")],
                 "reported_customers": [], "reported_suppliers": {twins!r}}},
               device="lab", routine=False, now=frappe.utils.now_datetime())
frappe.db.commit()
# 两张同一卖方税号（并题只看税号与票面分店，不看名称，`choices.party_group_subject`）；采购的费用科目 guided_doc 已按卖方记住
names = [guided_doc("purchase", {stem!r} + "-" + str(index), {ledger.CHAT_MONTH + "-01"!r}) for index in (1, 2)]
made = sessions.create(project=company["id"], period={ledger.CHAT_MONTH!r}, mode="operator", ledger=ids.get({ledger.T8!r}, ""))
sid = made["id"]
frappe.db.set_value("Pearnly Assistant Session", {{"session_id": sid}}, "title", {tag!r})
frappe.db.commit()
try:
    started = run.start(sid, "purchase", doc_ids=names, at="asking")
    frappe.db.commit()
    started = {{"run": started["run"], "status": started["status"], "stage": started.get("stage") or ""}}
except Exception as error:
    frappe.db.rollback()
    started = {{"run": "", "error": repr(error)[:300]}}
print(json.dumps({{"company": company["id"], "title": company["title"], "docs": names, "connection": conn["name"],
                  "t8": ids.get({ledger.T8!r}, ""), "session": sid, "task": made.get("task") or "", "started": started}}, default=str))
""")
    return {**out, "business": BUSINESS, "doc": out["docs"][0], "stem": stem, "tag": tag,
            "run": (out.get("started") or {}).get("run") or "", "cases": []}


HELP = docs.HELP


def steps(params, camera_code=None):
    opened, _asked, review, done = docs.steps(params)
    first = {"name": "第一题", "shot": True, "file": "1-party", "js": JS + HELP +
             "await until(()=>card()&&card().querySelector('[data-slot=\"cc-askq-option\"]'),160); await sleep(800); "
             "const c=card(); const opts=[...c.querySelectorAll('[data-slot=\"cc-askq-option\"]')]; "
             "return {business: c.dataset.business||'', question: c.querySelector('[data-slot=\"cc-askq-question\"]')?.innerText.trim()||'', "
             "options: opts.map(o=>({text: o.innerText.trim(), checked: o.hasAttribute('data-checked'), "
             "badge: !!o.querySelector('[data-slot=\"badge\"]')})), place: placed(c)};"}
    pick = {"name": "选第二个档", "js": JS + HELP +
            "const c=card(); const opts=[...c.querySelectorAll('[data-slot=\"cc-askq-option\"]')]; "
            f"const hit=opts.find(o=>o.innerText.includes({json.dumps(TWINS[1][1])})); if(!hit) return {{error:'no twin'}}; "
            "hit.click(); await sleep(300); const next=c.querySelector('[data-slot=\"cc-askq-next\"]'); "
            "if(!next||next.disabled) return {stuck: true}; const before=c.innerText; next.click(); "
            "await turned(card,before); await sleep(500); return {picked: true};"}
    rest = {**_asked, "name": "其余题"}
    return [opened, first, pick, rest, review, done]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    first, pick, rest, review, done = (by.get(k) or {} for k in ("第一题", "选第二个档", "其余题", "复核", "确定"))
    options = first.get("options") or []
    names = params.get("docs") or []
    rows = done.get("rows") or []
    return [
        placed_case("第一题", first), placed_case("复核", review), placed_case("确定", done),
        {"case": "代录采购引导卡第一题问供应商编号（描述句「" + QUESTION + "」），两个同税号档都在、一个都没勾、没有推荐标", "seen": {"started": params.get("started"), **first},
         "ok": first.get("business") == BUSINESS and first.get("question") == QUESTION
         and all(any(name in option.get("text", "") for option in options) for _code, name, _branch in TWINS)
         and not any(option.get("checked") or option.get("badge") for option in options)},
        {"case": "点第二个档、下一题", "seen": pick, "ok": pick.get("picked") is True},
        {"case": "其余题逐题点完没有卡住，不再问供应商编号（描述句不再出现）", "seen": rest,
         "ok": not rest.get("stuck") and not any((item.get("title") or "") == QUESTION for item in rest.get("asked") or [])},
        {"case": "答过的题不再问第二遍（两张票同一家供应商、合成一题）", "seen": rest.get("asked"),
         "ok": bool(rest.get("asked")) and len({item.get("title") for item in rest["asked"]}) == len(rest["asked"])},
        {"case": "复核卡：两张票、都不挡写入，确定能点", "seen": review,
         "ok": bool(review.get("review")) and sorted(d.get("doc") for d in review.get("docs") or []) == sorted(names)
         and not any(d.get("blocking") for d in review.get("docs") or []) and bool(review.get("enabled"))},
        {"case": "点确定：结果卡两张都已交进代录（实验栈没有电脑来领，不说已录入）", "seen": done,
         "ok": bool(done.get("clicked")) and done.get("status") == "done" and sorted(r.get("doc") for r in rows) == sorted(names)
         and all(r.get("status") not in ("failed", "withdrawn", "") for r in rows)},
    ]


def verify(lab, manifest, params, camera_code=None):
    names = params.get("docs") or []
    got = lab.python(manifest["site"], f"""
from pearnly_core.express_rules.contracts.history import primary_page_fields
from pearnly_core.express_rules.push import choices as choice_rules
from pearnly_cowork.push import choices as express_choices
guide = frappe.db.get_value("Pearnly Assistant Guide Run", {params['run']!r}, ["status", "business"], as_dict=True) or {{}}
handed = []
if {params.get('task', '')!r} and frappe.db.exists("Pearnly Express Operator Task", {params.get('task', '')!r}):
    handed = [r.doc_id for r in frappe.get_doc("Pearnly Express Operator Task", {params.get('task', '')!r}).get("documents") or []]
memory = express_choices.remembered({params['connection']!r}, "flowt8").get("party") or {{}}
own = {{}}
for name in {names!r}:
    fields = primary_page_fields(json.loads(frappe.db.get_value("Cowork OCR History", name, "pages") or "[]"))
    own[name] = choice_rules.party_document_subject(choice_rules.ticket_fields(fields, name), "purchase")
print(json.dumps({{"guide": guide, "handed": handed, "party_memory": memory, "own": own}}, default=str, ensure_ascii=False))
""")
    memory, own = got.get("party_memory") or {}, got.get("own") or {}
    handed = [str(doc).split(":")[-1] for doc in got.get("handed") or []]
    return [
        {"case": "引导运行办完（done）", "seen": got.get("guide"),
         "ok": (got.get("guide") or {}).get("status") == "done" and (got.get("guide") or {}).get("business") == BUSINESS},
        {"case": "两张票都交进代录任务、各一次", "seen": handed, "ok": sorted(handed) == sorted(names)},
        {"case": f"人选的 {TWINS[1][0]} 逐张记在每张票自己的键上；没有记成这家供应商通用的账套记忆", "seen": {"memory": memory, "own": own},
         "ok": len(set(own.values())) == 2 and all(memory.get(key) == TWINS[1][0] for key in own.values())
         and not any(value == TWINS[1][0] and not choice_rules_doc(key) for key, value in memory.items())},
    ]


def choice_rules_doc(subject) -> bool:
    parts = str(subject or "").split("|")
    return len(parts) >= 3 and parts[2].startswith("doc:")


cleanup = operator.cleanup
