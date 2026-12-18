"""流程用例：Cowork 版 CC 销售引导（documents 源，直写对话），这份账套有科目表、客户 / 供应商没读到时（12-15 复现：人在 CC 里换了
所选账套，CC 每拍报新账套的科目表、目录 30 分钟才报一次；以前判「主档好了」、不请电脑读，卡上说「正在读科目表」却没人在读，
最长等 30 分钟）——复核卡一行等待原因（等电脑读账套）、不算跳过；服务端当场为这份账套排了一次按账套读；对方资料读回后
（两个同税号客户档）卡片自己转成题卡，先问「选择客户」（同税号几个档每批必选）。

造数据同 `cowork_cc_guide_docs_lib`（销售票、本对话账套 T.8），把 T.8 的账套资料换成只有科目表（同心跳只带了科目表）；
页面打开以后约 75 秒，由跑流程这边把客户 / 供应商记回去（同电脑按账套读回那一处 `pool.put_facts`），看卡片自己转出题。
"""
from __future__ import annotations

import json
import threading

import cowork_cc_guide_docs_lib as lib
from cc_lib import JS, placed_case

TITLE = "Cowork 版 CC 销售引导：有科目表没对方资料时当场请电脑读、复核卡列等待原因；读回后卡片自己转出「选择客户」题"
BUSINESS = "sales"
PARTIES_BACK_AFTER = 75  # 秒：prepare 之后多久把客户 / 供应商记回去（同 wait-chart 的科目表）
TWINS = [("ค025-001", "BIG C สาขาซอยประชุม", "00017"), ("ค025-002", "BIG C สาขาบางนา", "00023")]  # 编造
# 采购版（`cowork_cc_guide_wait_parties_purchase.py`，12-15 主会话：采购方向逐入口补用例）：同一流程，读回的是两个同税号供应商档
PARTY_LIST = {"sales": "reported_customers", "purchase": "reported_suppliers"}
# 卡片左上角是这一题的描述句（提问重做 12-17：`choice.why.customer_several` / `supplier_several`，取代题名「选择客户 / 选择供应商」）
QUESTION = {"sales": "此税号在账套里有多个客户档案，请选择这张票对应的档案。", "purchase": "此税号在账套里有多个供应商档案，请选择这张票对应的档案。"}


def prepare(lab, manifest, business=BUSINESS):
    params = lib.prepare(lab, manifest, business)
    site = manifest["site"]
    # 共用造数据里那台电脑只有密钥、没挂电脑行，报不出版本：科目表一删就被判成「旧版只读当前选的账套、要更新」（要人处理，不转圈、
    # 不自己好）。这里照真实 CC 桌面版：挂到电脑（device_hello）、心跳带版本号、够得到 T.8 / T.9，于是缺科目表时是「在读」
    gone = lab.python(site, f"""
from uuid import uuid4
from pearnly_cowork.companion import credentials, heartbeat
from pearnly_cowork.connections import pool
frappe.set_user({lib.USER!r})
name = pool.facts_name({params['connection']!r}, "flowt8")
frappe.db.delete(pool.FACTS, {{"name": name}})
# 只有科目表（换所选账套后那一拍的形状，repro：CC 心跳科目表每拍带、目录 30 分钟一次）
pool.put_facts(frappe.get_doc("Cowork ERP Connection", {params['connection']!r}), "flowt8",
               {{"reported_accounts": [{{"code": c, "name": c}} for c in ("A", "V", "P", "S", "O", "R", "5300")]}},
               device="lab", routine=True, now=frappe.utils.now_datetime())
# 录入人在这条连接上已有那把密钥：换一次（同重新配对）拿到令牌，再挂到电脑、按新版报一次心跳
held = credentials.issue({params['connection']!r}, uuid4().hex)
machine = credentials.authenticate(credentials.issue({params['connection']!r}, uuid4().hex, reset=True,
                                                     expected_generation=held["generation"])["token"])
credentials.hello(machine, {{"device_key": uuid4().hex, "name": {lib.ledger.MY_LABEL!r}, "host_names": []}})
mapping = {{"fallback_acc": "A", "vat_input_acc": "V", "ap_acc": "P", "revenue_acc": "S", "vat_output_acc": "O", "ar_acc": "R"}}
def reached(source, label):
    return {{"code": source, "name": label, "path": source, "root": "D:\\\\FLOWL", "writable": True, "mapping": mapping,
            "company": "Flow Ledger Co", "tax_id": {lib.ledger.MY_TAX!r}}}
heartbeat._receive(machine, {{"account_set": "FLOWT8", "express_root": "D:\\\\FLOWL", "companion_version": "1.12.27",
    "account_sets": [reached("FLOWT8", "T.8"), reached("FLOWT9", "T.9")], "max_payload_version": 1}})
frappe.db.commit()
from pearnly_cowork.connections import account_masters
found = account_masters.view(frappe.get_doc("Cowork ERP Connection", {params['connection']!r}), "FLOWT8")
print(json.dumps({{"facts": name, "masters": found["state"], "party_state": found.get("party_state")}}))
""")
    codes = json.dumps(["A", "V", "P", "S", "O", "R", "5300"])

    twins = json.dumps([{"code": code, "name": name, "tax_id": lib.OTHER_TAX, "branch": branch} for code, name, branch in TWINS],
                       ensure_ascii=False)

    def parties_back():
        lab.python(site, f"""
from pearnly_cowork.connections import pool
conn = frappe.get_doc("Cowork ERP Connection", {params['connection']!r})
pool.put_facts(conn, "flowt8", {{"reported_accounts": [{{"code": c, "name": c}} for c in {codes}],
                                 "reported_customers": [], "reported_suppliers": [], {PARTY_LIST[business]!r}: {twins}}},
               device="lab", routine=False, now=frappe.utils.now_datetime())
frappe.db.commit()
print("{{}}")
""")

    timer = threading.Timer(PARTIES_BACK_AFTER, parties_back)
    timer.daemon = True
    timer.start()
    return {**params, "chart_only": gone}


HELP = lib.HELP


def steps(params, camera_code=None):
    return [
        {"name": "打开对话", "wait_ms": 6000, "js": JS +
         f"setTimeout(()=>location.assign('/assistant?c='+encodeURIComponent({json.dumps(params['session'])})),0); return true;"},
        {"name": "等待", "shot": True, "file": "1-waiting", "js": JS + HELP +
         "await until(()=>card()?.querySelector('[data-slot=\"cc-guide-waiting\"]'),120); await sleep(1200); "
         "const c=card(); const w=[...(c?.querySelectorAll('[data-slot=\"cc-guide-waiting\"]')||[])]; "
         "const held=[...(c?.querySelectorAll('[data-slot=\"cc-guide-held\"]')||[])]; const b=c?.querySelector('[data-slot=\"cc-guide-confirm\"]'); "
         "return {waiting: w.map(x=>({reason: x.dataset.reason, text: x.innerText.trim(), spinner: !!x.querySelector('svg')})), "
         "held: held.map(x=>x.innerText.trim()), confirm: !!b&&!b.disabled, place: placed(c)};"},
        {"name": "读到后出题", "shot": True, "file": "2-asking", "js": JS + HELP +
         "await until(()=>card()?.querySelector('[data-slot=\"cc-askq-option\"]'),400); await sleep(1200); "
         "const c=card(); return {asking: !!c?.querySelector('[data-slot=\"cc-askq-option\"]'), "
         "question: c?.querySelector('[data-slot=\"cc-askq-question\"]')?.innerText.trim()||'', "
         "options: [...(c?.querySelectorAll('[data-slot=\"cc-askq-option\"]')||[])].map(x=>x.innerText.trim()), "
         "waiting: !!c?.querySelector('[data-slot=\"cc-guide-waiting\"]'), place: placed(c)};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    waiting, asked = by.get("等待") or {}, by.get("读到后出题") or {}
    rows = waiting.get("waiting") or []
    return [
        {"case": "只有科目表时服务端判对方资料「在读」（不是「好了」、不是「要更新」）", "seen": params.get("chart_only"),
         "ok": (params.get("chart_only") or {}).get("party_state") == "reading"},
        {"case": "对方资料没读到：复核卡一行等待原因（等电脑读账套）带张数与转圈，不出「已跳过」，「写入」不能点", "seen": waiting,
         "ok": len(rows) == 1 and rows[0].get("reason") == "waiting_for_computer" and bool(rows[0].get("text"))
         and bool(rows[0].get("spinner")) and not waiting.get("held") and not waiting.get("confirm")},
        placed_case("等待", waiting),
        {"case": f"对方资料读回后不切对话，卡片自己转成题卡，先问{QUESTION[params['business']]}（同税号两个档）", "seen": asked,
         "ok": bool(asked.get("asking")) and not asked.get("waiting") and asked.get("question") == QUESTION[params["business"]]
         and all(any(name in option for option in asked.get("options") or ()) for _code, name, _branch in TWINS)},
        placed_case("读到后出题", asked),
    ]


def verify(lab, manifest, params, camera_code=None):
    out = lab.python(manifest["site"], f"""
row = frappe.db.get_value("Pearnly Assistant Guide Run", {params['run']!r}, ["status", "business"], as_dict=True) or {{}}
reads = frappe.get_all("Cowork ERP Refresh", filters={{"connection": {params['connection']!r}, "scope_kind": "account_set",
                       "scope_key": "flowt8"}}, pluck="status", limit_page_length=10)
print(json.dumps({{**row, "reads": reads}}, default=str))
""")
    return [{"case": "引导运行还开着、等人答题（没有因为等待被当成办完或跳过）", "seen": out,
             "ok": out.get("status") == "asking" and out.get("business") == params["business"]},
            {"case": "服务端为这份账套排了按账套读（不等 30 分钟的例行目录）", "seen": out.get("reads"), "ok": bool(out.get("reads"))}]


cleanup = lib.cleanup
