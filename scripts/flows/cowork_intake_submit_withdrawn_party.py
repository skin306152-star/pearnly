"""流程用例：上线迁移撤回的同税号多档推送，在 Cowork 录入编辑页重推（12-14 用户「新的一定要压住旧的」；12-15 交接欠的
「迁移撤回后的重推只调了入口背后的函数，没在网页上真点」）。

造数据沿用 `cowork_operator_lib`（换成本流程自己的连接名、账套键与公司税号）：这份账套读到的供应商只有一个档时推两张进项票——
一张交出去（排队中 ``pending``），一张只准备（已准备 ``prepared``）；之后主档读回同税号两个供应商档，按上线迁移同一函数
（`push.native.service.withdraw_several`，`patches/v0_0_30` 调的那个）撤回：两条都转人工、原因「要人选对方」。
1. 打开排队中那张，不改任何一格，点页头「提交」：弹「供应商编号」那一题，两个同税号档都在选项里、不预选；选第二个档、保存；
2. 已准备那张同样提交，这次关掉弹窗：不推、票不改。
verify：第一张新起一条推送记录、载荷里的供应商码是人选的 S-002，旧记录仍是转人工；第二张没有新记录。
实验室没有能写这份账套的 CC 桌面版：新记录停在「已准备 / 没有能写的电脑」（同 `cowork.intake.submit`）。不连 Express、不发 LINE、不调模型。
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cowork_operator_lib import BASE, CLEANUP, LABEL, SELLER_TAX, TAX  # noqa: E402
from desk_list import ACTION  # noqa: E402
from erp_lib import JS, js_value  # noqa: E402

TITLE = "Cowork 录入编辑页重推迁移撤回的多档推送：弹「供应商编号」不预选，选了推出带人选的码；关掉弹窗不推"
MY_LABEL = "Flow intake submit withdrawn party"
MY_TAX = "0994000777041"
TWINS = [{"code": "S-001", "name": "Flow seller HQ", "tax_id": SELLER_TAX, "branch": "00000"},
         {"code": "S-002", "name": "Flow seller BR", "tax_id": SELLER_TAX, "branch": "00002"}]


def _mine(snippet: str) -> str:
    return (snippet.replace(LABEL, MY_LABEL).replace("FLOWOP", "FLOWWD").replace("flowop", "flowwd")
            .replace(TAX, MY_TAX))


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    out = lab.python(manifest["site"], _mine(CLEANUP + BASE) + f"""
row = frappe.get_doc("Cowork ERP Connection", conn["name"])
pool.put_facts(row, "flowwd", {{"reported_customers": [], "reported_suppliers": {TWINS[:1]!r}}}, device="lab", routine=False,
               now=frappe.utils.now_datetime())
frappe.db.commit()
queued_ticket = recognized("FLOW-WD-{tag}-1")
queued_record = prepared(queued_ticket)
ready_ticket = recognized("FLOW-WD-{tag}-2")
_doc = storage.read(ready_ticket)
ready = application.prepare(ready_ticket, conn["name"], uuid4().hex, _doc.record_version, connections.detail(conn["name"])["revision"],
                            "FLOWWD")
frappe.db.commit()
before = {{name: frappe.db.get_value("Cowork Push Record", name, "status") for name in (queued_record, ready.get("name"))}}
# 主档读回同税号两个供应商档，上线迁移撤回（同 patches v0_0_30：按这份账套的账套资料）
pool.put_facts(row, "flowwd", {{"reported_customers": [], "reported_suppliers": {TWINS!r}}}, device="lab", routine=False,
               now=frappe.utils.now_datetime())
from pearnly_cowork.connections import model
_facts = frappe.db.get_value(pool.FACTS, pool.facts_name(conn["name"], "flowwd"), ["account_key", "body"], as_dict=True)
withdrawn = native.withdraw_several(conn["name"], _facts.account_key, model.parse(_facts.body, {{}}) or {{}})
frappe.db.commit()
after = {{name: frappe.db.get_value("Cowork Push Record", name, ["status", "reason"], as_dict=True)
          for name in (queued_record, ready.get("name"))}}
print(json.dumps({{"connection": conn["name"], "queued_ticket": queued_ticket, "queued_record": queued_record,
                  "ready_ticket": ready_ticket, "ready_record": ready.get("name"), "ready_status": ready.get("status"),
                  "before": before, "after": after, "withdrawn": withdrawn,
                  "ready_pages": frappe.db.get_value("Cowork OCR History", ready_ticket, "pages")}}, default=str))
""")
    return {**out, "cases": []}


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], _mine(CLEANUP) + "\nprint(json.dumps(cleanup()))")


def _open_and_submit(record):
    return JS + ACTION + f"""
frappe.pearnly.intake_choice=null;
frappe.set_route('pearnly-intake', 'new', {record});
await until(()=>frappe.get_route()[2]==={record}&&all('.page-head .primary-action, .page-head .btn-primary')[0], 25000); await idle(); await sleep(800);
const via=await action(__('Submit')); if(!via) return {{error:'no Submit button', head: all('.page-head button').map(b=>b.innerText.trim())}};
const dialog=await until(()=>cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict&&cur_dialog, 30000);
if(!dialog) return {{via, error:'no choice dialog'}};
const fields=Object.values(dialog.fields_dict).map(f=>({{name: f.df.fieldname, label: f.df.label, type: f.df.fieldtype,
  value: f.get_value?.(), options: (f.df.options||[]).map(o=>typeof o==='string'?o:o.value)}}));
const title=dialog.title||'';
return {{via, title, fields}};"""


def _answer(record, then):
    return JS + ACTION + f"""
const dialog=cur_dialog; if(!dialog||!dialog.display) return {{error:'no choice dialog'}};
const fields=Object.values(dialog.fields_dict).map(f=>({{name: f.df.fieldname, options: (f.df.options||[]).map(o=>typeof o==='string'?o:o.value)}}));
{then}
await sleep(800); await until(()=>!document.querySelector('.freeze-message-container'), 30000); await idle(); await sleep(800);
const detail=await call('pearnly_cowork.history.api.detail', {{name: {record}}}, 'GET');
return {{push: detail&&{{status: detail.last_push_status, reason: detail.last_push_reason,
  record: detail.last_push_record||''}}}};"""


PICK = """
const party=fields.find(f=>(f.options||[]).includes('S-002'));
if(!party) return {fields, error:'no supplier question'};
await dialog.set_value(party.name, 'S-002'); await sleep(300);
dialog.get_primary_btn().click();
"""

CLOSE = """
dialog.hide(); await sleep(500);
"""


def steps(params, camera_code=None):
    return [
        {"name": "排队中那张点提交", "shot": True, "file": "1-dialog", "js": _open_and_submit(js_value(params["queued_ticket"]))},
        {"name": "排队中那张重推：选第二个档", "js": _answer(js_value(params["queued_ticket"]), PICK)},
        {"name": "已准备那张点提交", "js": _open_and_submit(js_value(params["ready_ticket"]))},
        {"name": "已准备那张重推：关掉弹窗", "js": _answer(js_value(params["ready_ticket"]), CLOSE)},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    shown, pick = by.get("排队中那张点提交") or {}, by.get("排队中那张重推：选第二个档") or {}
    shown_ready, close = by.get("已准备那张点提交") or {}, by.get("已准备那张重推：关掉弹窗") or {}
    after = params.get("after") or {}
    party = next((f for f in shown.get("fields") or [] if "S-002" in (f.get("options") or [])), {})
    return [
        {"case": "迁移撤回：排队中、已准备两条都转人工，原因「要人选对方」",
         "seen": {"before": params.get("before"), "after": after, "withdrawn": params.get("withdrawn"),
                  "ready_status": params.get("ready_status")},
         "ok": params.get("ready_status") == "prepared" and params.get("withdrawn") == 2
         and all((row or {}).get("status") == "manual" and (row or {}).get("reason") == "choice_needed:party" for row in after.values())},
        {"case": "排队中那张点「提交」：弹出那一题是「供应商编号」，两个同税号档都在、不预选", "seen": shown,
         "ok": bool(shown.get("via")) and set(party.get("options") or []) >= {"S-001", "S-002"} and not party.get("value")
         and bool(party.get("label"))},
        # 新记录在 verify 里核；票上换成这次推送的结果（实验室没有能写的电脑），不再是撤回时的「要人选对方」。已准备没确认的记录不抄到
        # 票的 last_push_record 上（`native.service._party_manual` 的 select 说明），所以这里不比记录名
        {"case": "选第二个档、保存：推出去了（票上换成这次推送的结果，不再是「要人选对方」）", "seen": pick.get("push"),
         "ok": bool((pick.get("push") or {}).get("reason")) and (pick.get("push") or {}).get("reason") != "choice_needed:party"},
        {"case": "已准备那张：同样弹题，关掉弹窗不推（票上仍是转人工那条）", "seen": {"shown": shown_ready, "close": close},
         "ok": bool(shown_ready.get("via")) and bool(shown_ready.get("fields"))
         and (close.get("push") or {}).get("record") in ("", params.get("ready_record"))},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
def rows(ticket):
    return frappe.get_all("Cowork Push Record", filters={{"history": ticket}}, fields=["name", "status", "reason", "payload_json"],
                          order_by="creation asc")
queued, ready = rows({params['queued_ticket']!r}), rows({params['ready_ticket']!r})
def supplier(row):
    return (json.loads(row.get("payload_json") or "{{}}").get("supplier") or {{}}).get("code") or ""
print(json.dumps({{"queued": [{{"name": r.name, "status": r.status, "reason": r.reason, "supplier": supplier(r)}} for r in queued],
                  "ready": [{{"name": r.name, "status": r.status, "reason": r.reason}} for r in ready],
                  "ready_pages_same": frappe.db.get_value("Cowork OCR History", {params['ready_ticket']!r}, "pages") == {params['ready_pages']!r}}},
                 default=str))
""")
    queued, ready = got["queued"], got["ready"]
    newer = [row for row in queued if row["name"] != params["queued_record"]]
    old = [row for row in queued if row["name"] == params["queued_record"]]
    return [
        {"case": "排队中那张：新起一条推送记录、供应商码是人选的 S-002；撤回的旧记录仍是转人工", "saved": queued,
         "ok": len(newer) == 1 and newer[0]["supplier"] == "S-002" and bool(old) and old[0]["status"] == "manual"},
        {"case": "已准备那张：关掉弹窗没有新记录、票面不变", "saved": got,
         "ok": len(ready) == 1 and ready[0]["status"] == "manual" and got["ready_pages_same"] is True},
    ]
