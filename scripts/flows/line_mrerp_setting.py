"""流程用例：LINE 问 MR.ERP 应付科目时，后台把主档重读了一遍、这题不用问了，人点的照记、票接着走（D-136，12-27 三星真机：怎么答都回
「此选项已失效」+ 同一题，只能取消）。ERP 与 Cowork 共用这一个模块（登记表里各一行）。

造数据：两个产品各自现有的 MR.ERP 造数（编造的连接与账套，不带凭据、不连网）+ `mrerp_new_unit_lib` 的合成主档；科目表 14 个科目、应付科目还没有
建议值（真机上第一张票推送时读回的就是这样）。一张进项票，别的都定好了。
1. 照识别完的调法进来：问应付科目，科目号不写两遍；
2. 模拟后台重读带回建议值（2103-01），再打字找、点第一个 2101-01：不回「已失效」、不再出同一题，票接着问别的或出卡；
3. 读库：记下的是人点的 2101-01，不是自动取的 2103-01。
LINE 的回复在脚本里截下，不发 LINE、不调模型。
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cowork_mrerp_lib as mr  # noqa: E402
import erp_cc_guide_mrerp_lib as base  # noqa: E402
import mrerp_new_unit_lib as units  # noqa: E402

TITLE = "LINE 问 MR.ERP 应付科目：题问出去以后不用问了，人点的照记、接着走，不再反复回已失效（12-27 D-136）"
AUTO, PICKED = "2103-01", "2101-01"

CHART = units.MASTERS + f"""
MR_FIELDS["chart"] = [*MR_FIELDS["chart"], *({{"code": f"21{{n:02d}}-01", "name": f"เจ้าหนี้ {{n}}"}} for n in range(1, 14))]
MR_FIELDS["suggested"] = {{"ar_account": "1000-01"}}
AUTO = {{"suggested": {{"ap_account": {AUTO!r}}}}}
"""
SEEN = """
from unittest import mock
frappe.local.lang = "zh"
sent = []
grab = lambda messages: sent.append([m for m in messages or [] if isinstance(m, dict)]) or True
def shown(messages):
    return [{"card": m.get("type") == "flex", "text": m.get("text") or "",
             "data": [(i.get("action") or {}).get("data") or "" for i in (m.get("quickReply") or {}).get("items") or ()]} for m in messages or []]
def line():
    return (mock.patch("pearnly_core.line.reply", side_effect=lambda token, messages: grab(messages)),
            mock.patch("pearnly_core.line.reply_or_push", side_effect=lambda to, messages, token="", **kw: grab(messages)),
            mock.patch("pearnly_core.line.push", side_effect=lambda to, messages, **kw: grab(messages)))
def answer(typed, tap):
    typed(); frappe.db.commit()
    found = shown(sent[-1] if sent else [])
    buttons = found[-1]["data"] if found else []
    if buttons:
        tap(buttons[0]); frappe.db.commit()
    return {"found": found, "after": shown(sent[-1] if len(sent) > 1 else [])}
"""


def _cowork(manifest) -> bool:
    return (manifest.get("product") or ("cowork" if "cowork" in str(manifest.get("site") or "") else "erp")) == "cowork"


def prepare(lab, manifest):
    tag = "lms" + uuid.uuid4().hex[:6]
    return _prepare_cowork(lab, manifest, tag) if _cowork(manifest) else _prepare_erp(lab, manifest, tag)


def _prepare_cowork(lab, manifest, tag):
    try:
        out = lab.python(manifest["site"], mr.SEED + CHART + f"""
mr_connections.observe_mrerp_menus(mr_conn, {mr.SET!r}, MR_PAGES)
mr_connections.observe_mrerp_masters(mr_conn, {mr.SET!r}, MR_FIELDS)
from pearnly_cowork.connections import service as _service
frappe.db.set_value("Cowork ERP Connection", mr_conn, "mrerp_defaults",
                    json.dumps({{_service.mrerp_account_key({mr.SET!r}): MR_CHOSEN}}), update_modified=False)
from pearnly_cowork.history import storage
fields = {{"direction": "purchase", "posting_item_type_manual": "service", "posting_payment_manual": "credit", "seller_name": "Flow MR seller",
          "seller_tax": "0105561000046", "buyer_tax": {mr.BOOK_TAX!r}, "buyer_name": "บริษัท โฟลว์ จำกัด", "subtotal": "100", "vat": "7.00",
          "total_amount": "107.00", "date": frappe.utils.today(), "document_type": "tax_invoice", "invoice_number": {tag.upper()!r},
          "items": [{{"name": {units.KNOWN!r}, "qty": "1", "price": "100", "subtotal": "100"}}]}}
pages = [{{"page_index": 1, "fields": fields}}]
made = storage.create_recognized(_ws, pages, _uuid4().hex, source="cowork_line", confidence="high", ai_raw=pages)
storage.set_push_targets([made["name"]], mr_conn, {mr.SET!r}, "mrerp")
frappe.db.commit()
print(json.dumps({{"connection": mr_conn, "ticket": made["name"]}}, default=str))
""")
    except Exception:
        lab.python(manifest["site"], mr.CLEANUP + 'mr_cleanup()\nprint("{}")')
        raise
    return {**out, "uid": "U-flow-" + tag, "cowork": True}


def _prepare_erp(lab, manifest, tag):
    site = manifest["site"]
    made = lab.python(site, f"TAG, DIRECTION = {tag!r}, 'purchase'\n" + base.SEED)
    params = {"tag": tag, "company": made["company"], "connection": made["connection"], "business": "purchase", "uid": "U-flow-" + tag, "cases": []}
    try:
        lab.set_fields(site, "ERP Company", made["company"], {
            "mrerp_enabled": 1, "express_enabled": 0, "mrerp_connection": made["connection"], "mrerp_account_set": base.SET,
            "mrerp_company": "tax:" + base.BOOK_TAX, "mrerp_linked_at": base._five_minutes_ago(lab, site),
            "mrerp_defaults": json.dumps({base.SET: units.CHOSEN})})
        out = lab.python(site, CHART + f"""
import base64, hashlib
from pearnly_erp_portal.integrations import intake
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.mrerp import choices as mr_choices
mr_choices.observe({made['connection']!r}, {base.SET!r}, MR_PAGES, MR_FIELDS)
frappe.set_user({base.USER!r})
companies.set_active_company({made['company']!r})
content = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==") + {tag!r}.encode()
file = frappe.get_doc({{"doctype": "File", "file_name": {tag!r} + ".png", "is_private": 1, "content": content}}).insert()
result = {{"doc_no": {tag.upper()!r}, "doc_date": frappe.utils.today(), "doc_kind": "purchase_invoice", "document_type": "tax_invoice", "has_vat": 1,
          "vat_rate": 7, "price_mode": "exclusive", "supplier_name": "flow mr supplier " + {tag!r},
          "lines": [{{"item_type": "service", "description": "Flow fee " + {tag!r}, "qty": 1, "unit_price": 100, "vat_rate": 7}}]}}
chosen = {{"warehouse": None, "payment_decided": True, "lines": [{{"item_type": "service", "product": None, "new": False, "decided": True}}]}}
name = frappe.get_doc({{"doctype": intake.DOCTYPE, "status": intake.READY, "direction": "purchase", "sent_by": {base.USER!r}, "source": "line",
    "line_user_id": {params['uid']!r}, "language": "zh", "media_type": "image", "company": {made['company']!r}, "party": "@doc", "is_paid": 0,
    "payment_method": "", "source_file": file.file_url, "source_file_name": file.name, "file_hash": hashlib.sha256(content).hexdigest(),
    "received_at": frappe.utils.now(), "line_choices": json.dumps(chosen), "result": json.dumps(result, ensure_ascii=False)}}).insert(ignore_permissions=True).name
frappe.db.commit()
print(json.dumps({{"intake": name}}))
""")
    except Exception:
        cleanup(lab, manifest, params)
        raise
    return {**params, **out}


def steps(params, camera_code=None):
    return []


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    uid, connection = params["uid"], params["connection"]
    if params.get("cowork"):
        run = f"""
from pearnly_cowork.connections import service as connections
from pearnly_cowork.line import ask
frappe.set_user({mr.USER!r})
one, two, three = line()
with one, two, three:
    first = shown(ask.arrive({uid!r}, [{params['ticket']!r}], {{"push": 1, "direction": "purchase", "target": "MR.ERP", "mode": ""}}))
    frappe.db.commit()
    connections.observe_mrerp_masters({connection!r}, {mr.SET!r}, AUTO)
    frappe.db.commit()
    out = answer(lambda: ask.text({uid!r}, "เจ้าหนี้ 1", "t1"), lambda data: ask.step({uid!r}, data, "t2"))
kept = connections.mrerp_remembered({connection!r}, {mr.SET!r})["defaults"]
"""
    else:
        run = f"""
from pearnly_core import line_session
from pearnly_erp_portal.integrations import line_flow, line_out, line_questions
from pearnly_erp_portal.mrerp import choices as mr_choices
frappe.set_user({base.USER!r})
setattr(frappe.local, line_out.USER, {uid!r})
line_session.set_session({uid!r}, line_flow.STATE, {{"direction": "purchase", "entry": "upload", "company": {params['company']!r}, "party": "@doc",
                         "is_paid": 0, "payment_method": ""}}, ttl_minutes=30)
frappe.db.commit()
one, two, three = line()
with one, two, three:
    first = shown(line_questions.begin({uid!r}, [{params['intake']!r}]))
    frappe.db.commit()
    mr_choices.observe({connection!r}, {base.SET!r}, MR_PAGES, AUTO)
    frappe.db.commit()
    out = answer(lambda: line_questions.text({uid!r}, {base.USER!r}, "เจ้าหนี้ 1", "t1"),
                 lambda data: line_questions.answer({uid!r}, {base.USER!r}, data, "t2"))
kept = json.loads(frappe.db.get_value("ERP Company", {params['company']!r}, "mrerp_defaults") or "{{}}").get({base.SET!r}) or {{}}
"""
    got = lab.python(manifest["site"], CHART + SEEN + run + """
print(json.dumps({**out, "first": first, "stale": frappe._("This option is no longer current"),
                  "kept": (kept.get("ap_account") or {}).get("code")}, ensure_ascii=False, default=str))
""")
    first, after = got.get("first") or [], got.get("after") or []
    asked = first[-1]["text"] if first else ""
    listed = " ".join(row["text"] for row in got.get("found") or [])
    said = [row["text"] for row in after]
    return [
        {"case": "识别完问应付科目", "seen": first, "ok": bool(first) and bool(first[-1]["data"]) and "应付科目" in asked},
        {"case": "这题后来不用问了：打字照样找得到，科目号不写两遍", "seen": got.get("found"),
         "ok": f"{PICKED} · " in listed and f"{PICKED} {PICKED}" not in listed},
        {"case": "点了以后不回已失效、不再出同一题，票接着问别的或出卡", "seen": after,
         "ok": bool(after) and got["stale"] not in said and not any("应付科目" in text for text in said) and bool(after[-1]["card"] or after[-1]["data"])},
        {"case": "记下的是人点的，不是自动取的", "seen": got.get("kept"), "ok": got.get("kept") == PICKED},
    ]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
from pearnly_core import line_session
from pearnly_core.line_ui import waiting
flow = {"cowork_intake" if params.get("cowork") else "erp_intake"!r}
line_session.clear_session({params['uid']!r})
waiting.save(flow, {params['uid']!r}, [], {{{(params.get('ticket') or params.get('intake') or '')!r}}})
frappe.db.commit()
print("{{}}")
""")
    if params.get("cowork"):
        lab.python(manifest["site"], mr.CLEANUP + 'print(json.dumps({"gone": mr_cleanup()}))')
        return
    if params.get("intake"):
        lab.python(manifest["site"], f"""
frappe.set_user("Administrator")
if frappe.db.get_value("ERP LINE Intake", {params['intake']!r}, "status") == "ready":
    frappe.delete_doc("ERP LINE Intake", {params['intake']!r}, ignore_permissions=True, force=True)
frappe.db.commit()
print("{{}}")
""")
    base.cleanup(lab, manifest, {**params, "intake": ""})
