"""流程用例：Cowork 录入编辑页「提交」，答完一题才冒出的后续题同一次接着问完（12-17 真机 A1）。

真机所见：同税号两个供应商档（HomePro 两档）的赊购税票，网页提交弹「供应商编号」，选完保存直接推——这家要问的「服务品进项税口径」
要等对方档定了才判得出（`express_rules.push.choices._supplier_verdict` 几个档没选定回 None），保存后没再查，两张都停成需人工
``choice_needed:service_vat``，要再点一次提交。CC 引导卡没有这个问题（卡片答完重算、接着出题）。

造数据沿用 `cowork_operator_lib`（换成本流程自己的连接名、账套键与公司税号）：这份账套读回同税号两个供应商档，两家的服务品口径
串都是「两种都有」（``srv = "12"``，历史定不了，要人选一次）；一张赊购税票（有税、没有明细 = 有服务品）。
1. 打开这张，点页头「提交」：第一个弹窗只有「供应商编号」（两档都在、不预选），没有服务品口径；选第二个档、保存；
2. 同一次提交接着弹第二个弹窗：服务品进项税口径（两项）；选「เกณฑ์เงินสด」、保存；
3. 推出去：票上不是 ``choice_needed:*``。
verify：新起一条推送记录，载荷里供应商码是人选的 S-002、服务品口径 ``srv_vattyp`` = 2。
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

TITLE = "Cowork 录入编辑页提交：选完同税号对方档才冒出的服务品进项税口径同一次接着问，答完推出去（12-17 真机 A1）"
MY_LABEL = "Flow intake submit follow up"
MY_TAX = "0994000777042"
# 编造：同税号两个供应商档，口径串「两种都有」（历史定不了）
# 两档都不是票面分店（票面没写分店，按 00000 配）：配不出唯一一档，服务品口径要等选了档才判得出（`choices._supplier_verdict`）
TWINS = [{"code": "S-001", "name": "Flow seller HQ", "tax_id": SELLER_TAX, "branch": "00001", "srv": "12"},
         {"code": "S-002", "name": "Flow seller BR", "tax_id": SELLER_TAX, "branch": "00002", "srv": "12"}]


def _mine(snippet: str) -> str:
    return (snippet.replace(LABEL, MY_LABEL).replace("FLOWOP", "FLOWFU").replace("flowop", "flowfu")
            .replace(TAX, MY_TAX))


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    out = lab.python(manifest["site"], _mine(CLEANUP + BASE) + f"""
row = frappe.get_doc("Cowork ERP Connection", conn["name"])
pool.put_facts(row, "flowfu", {{"reported_customers": [], "reported_suppliers": {TWINS!r}}}, device="lab", routine=False,
               now=frappe.utils.now_datetime())
frappe.db.commit()
ticket = recognized("FLOW-FU-{tag}-1")
print(json.dumps({{"connection": conn["name"], "ticket": ticket}}, default=str))
""")
    return {**out, "cases": []}


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], _mine(CLEANUP) + "\nprint(json.dumps(cleanup()))")


DIALOG = """
const fields_of=d=>Object.values(d.fields_dict).filter(f=>/^c\\d+$/.test(f.df.fieldname||'')).map(f=>({name: f.df.fieldname, label: f.df.label,
  value: f.get_value?.(), options: (f.df.options||[]).map(o=>typeof o==='string'?o:o.value)}));
"""


def _open_and_submit(record):
    return JS + ACTION + DIALOG + f"""
frappe.pearnly.intake_choice=null;
frappe.set_route('pearnly-intake', 'new', {record});
await until(()=>frappe.get_route()[2]==={record}&&all('.page-head .primary-action, .page-head .btn-primary')[0], 25000); await idle(); await sleep(800);
const via=await action(__('Submit')); if(!via) return {{error:'no Submit button', head: all('.page-head button').map(b=>b.innerText.trim())}};
const dialog=await until(()=>cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict&&cur_dialog, 30000);
if(!dialog) return {{via, error:'no choice dialog'}};
window.__follow_first=dialog;
return {{via, title: dialog.title||'', fields: fields_of(dialog)}};"""


PICK_PARTY = JS + DIALOG + """
const dialog=window.__follow_first; if(!dialog||!dialog.display) return {error:'no choice dialog'};
const party=fields_of(dialog).find(f=>(f.options||[]).includes('S-002'));
if(!party) return {error:'no supplier question'};
await dialog.set_value(party.name, 'S-002'); await sleep(300);
dialog.get_primary_btn().click();
const next=await until(()=>cur_dialog&&cur_dialog!==dialog&&cur_dialog.display&&cur_dialog.fields_dict&&cur_dialog, 30000);
if(!next) return {error:'no follow-up dialog', freeze: !!document.querySelector('.freeze-message-container')};
window.__follow_next=next;
return {title: next.title||'', fields: fields_of(next)};"""


def _answer_follow_up(record):
    return JS + ACTION + DIALOG + f"""
const dialog=window.__follow_next; if(!dialog||!dialog.display) return {{error:'no follow-up dialog'}};
const basis=fields_of(dialog).find(f=>(f.options||[]).includes('cash_basis'));
if(!basis) return {{error:'no service vat question', fields: fields_of(dialog)}};
await dialog.set_value(basis.name, 'cash_basis'); await sleep(300);
dialog.get_primary_btn().click();
await sleep(800); await until(()=>!document.querySelector('.freeze-message-container'), 30000); await idle(); await sleep(800);
const third=cur_dialog&&cur_dialog!==dialog&&cur_dialog.display?{{title: cur_dialog.title||'', fields: fields_of(cur_dialog)}}:null;
const detail=await call('pearnly_cowork.history.api.detail', {{name: {record}}}, 'GET');
return {{third, push: detail&&{{status: detail.last_push_status, reason: detail.last_push_reason, record: detail.last_push_record||''}}}};"""


def steps(params, camera_code=None):
    record = js_value(params["ticket"])
    return [
        {"name": "点提交", "shot": True, "file": "1-party", "js": _open_and_submit(record)},
        {"name": "选第二个档", "shot": True, "file": "2-service-vat", "js": PICK_PARTY},
        {"name": "答服务品口径", "js": _answer_follow_up(record)},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    shown, follow, done = (by.get(k) or {} for k in ("点提交", "选第二个档", "答服务品口径"))
    first = shown.get("fields") or []
    party = next((f for f in first if "S-002" in (f.get("options") or [])), {})
    basis = next((f for f in follow.get("fields") or [] if "cash_basis" in (f.get("options") or [])), {})
    push = done.get("push") or {}
    return [
        {"case": "点「提交」：第一个弹窗只问供应商编号（两个同税号档都在、不预选），服务品口径此刻还判不出、不在里面", "seen": shown,
         "ok": bool(shown.get("via")) and set(party.get("options") or []) >= {"S-001", "S-002"} and not party.get("value")
         and not any("cash_basis" in (f.get("options") or []) for f in first)},
        # 服务品口径按这本账套的历史给预选（不是存货题，可以预选），这里只看它接着弹出、只有这一题
        {"case": "选第二个档、保存：同一次提交接着弹服务品进项税口径（两项），不先推", "seen": follow,
         "ok": set(basis.get("options") or []) == {"accrual", "cash_basis"} and len(follow.get("fields") or []) == 1},
        {"case": "答完：不再弹、推出去了（票上不是「要人选」choice_needed）", "seen": done,
         "ok": done.get("third") is None and bool(push.get("reason") or push.get("status"))
         and not str(push.get("reason") or "").startswith("choice_needed")},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
rows = frappe.get_all("Cowork Push Record", filters={{"history": {params['ticket']!r}}}, fields=["name", "status", "reason", "payload_json"],
                      order_by="creation asc")
def view(row):
    payload = json.loads(row.get("payload_json") or "{{}}")
    return {{"name": row.name, "status": row.status, "reason": row.reason, "supplier": (payload.get("supplier") or {{}}).get("code") or "",
            "srv_vattyp": payload.get("srv_vattyp") or ""}}
print(json.dumps({{"records": [view(r) for r in rows]}}, default=str))
""")
    records = got.get("records") or []
    return [
        {"case": "一次提交推出一条推送记录：供应商码是人选的 S-002，服务品口径写 2（เกณฑ์เงินสด）", "saved": records,
         "ok": len(records) == 1 and records[0]["supplier"] == "S-002" and str(records[0]["srv_vattyp"]) == "2"
         and not str(records[0]["reason"] or "").startswith("choice_needed")},
    ]
