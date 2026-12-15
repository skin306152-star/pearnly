"""流程用例：Cowork 版 CC 销售引导（documents 源，直写对话），这份账套的科目表还没读到时（12-03 录制 B）——
复核卡不把这张票算成「已跳过」，而是一行等待原因（CC 桌面版正在读科目表）、卡片过一会儿自己再取；科目表读到后不用切走再切回，
卡片自己转成题卡（问收入科目 / 付款）。卡始终在对话最下面、看得见。

造数据同 `cowork_cc_guide_docs_lib`（销售票、本对话账套 T.8），只是把 T.8 的科目表删掉（同电脑还没读过这份账套）；
页面打开以后约 75 秒，由跑流程这边（不是页面）把科目表记回去（同电脑读到主档那一处 `pool.put_facts`），看卡片自己转出题。
"""
from __future__ import annotations

import json
import threading

import cowork_cc_guide_docs_lib as lib
from cc_lib import JS, placed_case

TITLE = "Cowork 版 CC 销售引导：科目表没读到时复核卡列等待原因、不算跳过；读到后卡片自己转出题卡，卡在最下面"
BUSINESS = "sales"
CHART_BACK_AFTER = 75  # 秒：prepare 之后多久把科目表记回去（页面打开约 6 秒，先看到等待那一行；GitHub 机器上第一格冷启动慢，40 秒时看等待那一刻科目表已经回来）


def prepare(lab, manifest):
    params = lib.prepare(lab, manifest, BUSINESS)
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
# 录入人在这条连接上已有那把密钥：换一次（同重新配对）拿到令牌，再挂到电脑、按新版报一次心跳
held = credentials.issue({params['connection']!r}, uuid4().hex)
machine = credentials.authenticate(credentials.issue({params['connection']!r}, uuid4().hex, reset=True,
                                                     expected_generation=held["generation"])["token"])
credentials.hello(machine, {{"device_key": uuid4().hex, "name": {lib.ledger.MY_LABEL!r}, "host_names": []}})
mapping = {{"fallback_acc": "A", "vat_input_acc": "V", "ap_acc": "P", "revenue_acc": "S", "vat_output_acc": "O", "ar_acc": "R"}}
def reached(source, label):
    return {{"code": source, "name": label, "path": source, "root": "D:\\\\FLOWL", "writable": True, "mapping": mapping,
            "company": "Flow Ledger Co", "tax_id": {lib.ledger.MY_TAX!r}}}
heartbeat._receive(machine, {{"account_set": "FLOWT9", "express_root": "D:\\\\FLOWL", "companion_version": "1.12.27",
    "account_sets": [reached("FLOWT8", "T.8"), reached("FLOWT9", "T.9")], "max_payload_version": 1}})
frappe.db.commit()
from pearnly_cowork.connections import account_masters
state = account_masters.view(frappe.get_doc("Cowork ERP Connection", {params['connection']!r}), "FLOWT8")["state"]
print(json.dumps({{"deleted": name, "left": bool(frappe.db.exists(pool.FACTS, name)), "masters": state}}))
""")
    codes = json.dumps(["A", "V", "P", "S", "O", "R", "5300"])

    def chart_back():
        lab.python(site, f"""
from pearnly_cowork.connections import pool
conn = frappe.get_doc("Cowork ERP Connection", {params['connection']!r})
pool.put_facts(conn, "flowt8", {{"reported_accounts": [{{"code": c, "name": c}} for c in {codes}],
                                 "reported_customers": [], "reported_suppliers": []}},  # 同真 CC 按账套读：科目表与对方资料一起交回（12-15）
               device="lab", routine=False, now=frappe.utils.now_datetime())
frappe.db.commit()
print("{{}}")
""")

    timer = threading.Timer(CHART_BACK_AFTER, chart_back)
    timer.daemon = True
    timer.start()
    return {**params, "chart_deleted": gone}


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
         "waiting: !!c?.querySelector('[data-slot=\"cc-guide-waiting\"]'), place: placed(c)};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    waiting, asked = by.get("等待") or {}, by.get("读到后出题") or {}
    rows = waiting.get("waiting") or []
    return [
        {"case": "科目表没读到：复核卡一行等待原因（等电脑读账套）带张数与转圈，不出「已跳过」，「写入」不能点", "seen": waiting,
         "ok": len(rows) == 1 and rows[0].get("reason") == "waiting_for_computer" and bool(rows[0].get("text"))
         and bool(rows[0].get("spinner")) and not waiting.get("held") and not waiting.get("confirm")},
        placed_case("等待", waiting),
        {"case": "科目表读到后不切对话，卡片自己转成题卡（等待那一行没了）", "seen": asked,
         "ok": bool(asked.get("asking")) and not asked.get("waiting")},
        placed_case("读到后出题", asked),
    ]


def verify(lab, manifest, params, camera_code=None):
    out = lab.python(manifest["site"], f"""
row = frappe.db.get_value("Pearnly Assistant Guide Run", {params['run']!r}, ["status", "business"], as_dict=True) or {{}}
print(json.dumps(row, default=str))
""")
    return [{"case": "引导运行还开着、等人答题（没有因为等待被当成办完或跳过）", "seen": out,
             "ok": out.get("status") == "asking" and out.get("business") == BUSINESS}]


cleanup = lib.cleanup
