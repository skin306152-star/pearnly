"""流程用例：Cowork 录入编辑页「提交」，推往 MR.ERP 的进项票，新物料的单位让人选一次（用户 12-22；12-23 起 MR.ERP 与 Express 同一口径）。

造数据：`cowork_mrerp_lib.SEED`（编造的 MR.ERP 连接、账套与公司，不带凭据）+ `mrerp_new_unit_lib`（合成主档）。一张票三行：没写单位的新物料、
写了单位表里有的「กล่อง」的新物料、没写单位但 MR.ERP 已有的物料。
1. 点页头「提交」：弹窗里只有一道单位题（第一行），选项是整张单位表、不预选；另外两行不问；
2. 选单位、保存：弹窗收起，不再问第二次。
verify：单位按这份账套记下；推送记录的载荷里两件新物料各带各的单位、已有的不带。没有凭据，后台导入登录不了 MR.ERP，流程不核导入结果。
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

TITLE = "Cowork 提交推往 MR.ERP 的票：没写单位的新物料选一次单位，写了的用票面的、MR.ERP 已有的不问（12-23）"
SELLER_TAX = "0105561000046"  # 编造（过校验位）
BARE, BOXED = "Flow MR new item without unit", "Flow MR new item in boxes"


def prepare(lab, manifest):
    number = "FLOW-MU-" + uuid.uuid4().hex[:6].upper()
    try:
        out = lab.python(manifest["site"], mr.SEED + units.MASTERS + f"""
mr_connections.observe_mrerp_menus(mr_conn, {mr.SET!r}, MR_PAGES)
mr_connections.observe_mrerp_masters(mr_conn, {mr.SET!r}, MR_FIELDS)
from pearnly_cowork.connections import service as _service
frappe.db.set_value("Cowork ERP Connection", mr_conn, "mrerp_defaults",
                    json.dumps({{_service.mrerp_account_key({mr.SET!r}): MR_CHOSEN}}), update_modified=False)
from pearnly_cowork.history import storage
fields = {{"direction": "purchase", "posting_item_type_manual": "goods", "posting_payment_manual": "credit", "seller_name": "Flow MR seller",
          "seller_tax": {SELLER_TAX!r}, "buyer_tax": {mr.BOOK_TAX!r}, "buyer_name": "บริษัท โฟลว์ จำกัด", "subtotal": "400", "vat": "28",
          "total_amount": "428", "date": frappe.utils.today(), "document_type": "tax_invoice", "invoice_number": {number!r},
          "items": [{{"name": {BARE!r}, "qty": "1", "price": "100", "subtotal": "100"}},
                    {{"name": {BOXED!r}, "qty": "2", "unit": "กล่อง", "price": "100", "subtotal": "200"}},
                    {{"name": {units.KNOWN!r}, "qty": "1", "price": "100", "subtotal": "100"}}]}}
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


PICK = JS + DIALOG + """
const dialog=window.__service_new; if(!dialog||!dialog.display) return {error:'no choice dialog'};
const asked=fields_of(dialog).filter(f=>(f.options||[]).includes('BOX')); if(asked.length!==1) return {error:'unit questions', asked};
const required=!!dialog.fields_dict[asked[0].name].df.reqd;
await dialog.set_value(asked[0].name, 'BOX'); await sleep(300);
dialog.get_primary_btn().click();
await until(()=>!dialog.display, 20000); await sleep(4000);
const again=cur_dialog&&cur_dialog.display&&cur_dialog!==dialog?fields_of(cur_dialog):null;
return {required, closed: !dialog.display, again};"""


def steps(params, camera_code=None):
    return [{"name": "点提交", "shot": True, "file": "1-unit", "js": _open_and_submit(js_value(params["ticket"]))},
            {"name": "选单位", "shot": True, "file": "2-saved", "js": PICK}]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    shown, picked = by.get("点提交") or {}, by.get("选单位") or {}
    asked = [f for f in shown.get("fields") or [] if "BOX" in (f.get("options") or [])]
    return [
        {"case": "弹窗里只有没写单位的那件新物料一道单位题：列整张单位表、不预选；写了单位的、MR.ERP 已有的不问", "seen": shown,
         "ok": len(asked) == 1 and BARE in (asked[0].get("label") or "") and bool(asked[0].get("shown")) and not asked[0].get("value")
         and [code for code in asked[0]["options"] if code] == ["PCS", "BOX"]},
        {"case": "必填；选完保存弹窗收起，不再问第二次", "seen": picked,
         "ok": bool(picked.get("required")) and bool(picked.get("closed")) and not picked.get("again")},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from pearnly_core.mrerp import new_units
rows = frappe.get_all("Cowork Express Choice", filters={{"connection": {params['connection']!r}, "kind": "unit"}}, fields=["value", "label"],
                      limit_page_length=20)
records = frappe.get_all("Cowork Push Record", filters={{"history": {params['ticket']!r}}}, fields=["status", "reason", "payload_json"],
                         order_by="creation desc", limit_page_length=5)
last = json.loads(records[0].payload_json or "{{}}") if records else {{}}
print(json.dumps({{"units": [[r.value, r.label] for r in rows], "records": [[r.status, r.reason] for r in records],
                  "sent": (last.get("mappings") or {{}}).get(new_units.MAPPING),
                  "want": {{new_units.product_code({BARE!r}): "BOX", new_units.product_code({BOXED!r}): "BOX"}}}}, default=str))
""")
    return [
        {"case": "单位按这份账套记下", "saved": got["units"], "ok": got["units"] == [["BOX", BARE]]},
        {"case": "推送记录的载荷：两件新物料各带单位，MR.ERP 已有的不带", "saved": got, "ok": got["sent"] == got["want"]},
    ]
