"""流程用例：Cowork 录入编辑页「提交」推往 MR.ERP 的进项票，卖家在 MR.ERP 里同税号有两个档（以前一次导入停下时存回的候选），提交时就问
这张票挂哪个档（同 Express 那一题，不预选），选一次再推；挂已有的档、不新建（D-104，12-25）。

造数据：`cowork_mrerp_lib.SEED`（编造的 MR.ERP 连接、账套与公司，不带凭据）+ `mrerp_new_unit_lib`（合成主档）+ 主档观测里两个同税号的供应商
候选（导入那一步停下时存回的样子，`known_parties.asked_rows`）。一张这家卖家的票。
1. 点页头「提交」：弹窗里一道对方档题，列两个档、不预选；
2. 选第二个、保存：弹窗收起，不再问第二次。
verify：答案按这张票自己的键记下（不按这一家记）；推送记录的载荷带上这个答案。没有凭据，后台导入登录不了 MR.ERP，流程不核导入结果
（导入那一步照答案挂档、不建档由 `tests/test_cowork_mrerp_push.py` 走完整条导入守着）。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cowork_mrerp_lib as mr  # noqa: E402
import mrerp_new_unit_lib as units  # noqa: E402
from cowork_intake_submit_service_new import DIALOG, _open_and_submit  # noqa: E402
from erp_lib import JS, js_value  # noqa: E402

TITLE = "Cowork 提交推往 MR.ERP 的票：上次导入停在「对方是 MR.ERP 里哪个档」，提交时就问、选一次再推，挂已有的档（D-104）"
SELLER_TAX = "0105561000054"  # 编造（过校验位）
CODES = ["MPA01", "MPB02"]


def prepare(lab, manifest):
    number = "FLOW-MP-" + uuid.uuid4().hex[:6].upper()
    kept = [{"code": code, "name": "Flow MR old seller", "tax_id": SELLER_TAX, "branch": "00000"} for code in CODES]
    try:
        out = lab.python(manifest["site"], mr.SEED + units.MASTERS + f"""
MR_FIELDS["parties"] = {{"suppliers": {kept!r}}}
mr_connections.observe_mrerp_menus(mr_conn, {mr.SET!r}, MR_PAGES)
mr_connections.observe_mrerp_masters(mr_conn, {mr.SET!r}, MR_FIELDS)
from pearnly_cowork.connections import service as _service
frappe.db.set_value("Cowork ERP Connection", mr_conn, "mrerp_defaults",
                    json.dumps({{_service.mrerp_account_key({mr.SET!r}): MR_CHOSEN}}), update_modified=False)
from pearnly_cowork.history import storage
fields = {{"direction": "purchase", "posting_item_type_manual": "goods", "posting_payment_manual": "credit", "seller_name": "Flow MR old seller",
          "seller_tax": {SELLER_TAX!r}, "seller_branch": "00000", "buyer_tax": {mr.BOOK_TAX!r}, "buyer_name": "บริษัท โฟลว์ จำกัด", "subtotal": "100",
          "vat": "7.00", "total_amount": "107.00", "date": frappe.utils.today(), "document_type": "tax_invoice", "invoice_number": {number!r},
          "items": [{{"name": {units.KNOWN!r}, "qty": "1", "price": "100", "subtotal": "100"}}]}}
pages = [{{"page_index": 1, "fields": fields}}]
made = storage.create_recognized(_ws, pages, _uuid4().hex, source="manual", confidence="high", ai_raw=pages)
storage.set_push_targets([made["name"]], mr_conn, {mr.SET!r}, "mrerp")
frappe.db.commit()
print(json.dumps({{"connection": mr_conn, "ticket": made["name"]}}, default=str))
""")
    except Exception:
        lab.python(manifest["site"], mr.CLEANUP + 'mr_cleanup()\nprint("{}")')
        raise
    return {**out, "cases": []}


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], mr.CLEANUP + 'print(json.dumps({"gone": mr_cleanup()}))')


PICK = JS + DIALOG + f"""
const dialog=window.__service_new; if(!dialog||!dialog.display) return {{error:'no choice dialog'}};
const asked=fields_of(dialog).filter(f=>(f.options||[]).includes({CODES[0]!r})); if(asked.length!==1) return {{error:'party question', asked}};
await dialog.set_value(asked[0].name, {CODES[1]!r}); await sleep(500);
dialog.get_primary_btn().click();
await until(()=>!dialog.display, 20000); await sleep(4000);
const again=cur_dialog&&cur_dialog.display&&cur_dialog!==dialog?fields_of(cur_dialog):null;
return {{closed: !dialog.display, again}};"""


def steps(params, camera_code=None):
    return [{"name": "点提交", "shot": True, "file": "1-party", "js": _open_and_submit(js_value(params["ticket"]))},
            {"name": "选对方档", "shot": True, "file": "2-saved", "js": PICK}]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    shown, picked = by.get("点提交") or {}, by.get("选对方档") or {}
    asked = [f for f in shown.get("fields") or [] if CODES[0] in (f.get("options") or [])]
    return [
        {"case": "弹窗里一道对方档题：列 MR.ERP 里同税号的两个档、不预选", "seen": shown,
         "ok": len(asked) == 1 and bool(asked[0].get("shown")) and not asked[0].get("value")
         and [code for code in asked[0]["options"] if code and code != "__new__"] == CODES},  # 末尾的「新建」是这道题原有的
        {"case": "保存后弹窗收起，不再问第二次", "seen": picked, "ok": bool(picked.get("closed")) and not picked.get("again")},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from pearnly_core.mrerp.push import known_parties
rows = frappe.get_all("Cowork Express Choice", filters={{"connection": {params['connection']!r}, "kind": "party"}}, fields=["subject", "value"],
                      limit_page_length=20)
records = frappe.get_all("Cowork Push Record", filters={{"history": {params['ticket']!r}}}, fields=["status", "reason", "payload_json"],
                         order_by="creation desc", limit_page_length=5)
last = json.loads(records[0].payload_json or "{{}}") if records else {{}}
print(json.dumps({{"choices": [[r.subject, r.value] for r in rows], "records": [[r.status, r.reason] for r in records],
                  "told": (last.get("mappings") or {{}}).get(known_parties.MAPPING) or {{}}}}, default=str))
""")
    return [
        {"case": "答案只记在这张票自己的键上（不按这一家记）", "saved": got["choices"],
         "ok": len(got["choices"]) == 1 and got["choices"][0][1] == CODES[1] and "|doc:" in got["choices"][0][0]},
        {"case": "推送记录的载荷带上这个答案（导入那一步照它挂档）", "saved": got,
         "ok": CODES[1] in (got["told"].get("answers") or {}).values() and (got["told"].get("fields") or {}).get("seller_tax") == SELLER_TAX},
    ]
