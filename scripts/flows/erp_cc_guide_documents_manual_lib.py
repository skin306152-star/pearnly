"""ERP 版 CC「单据」引导的手工新建与修改（评估 2026-11-30-cc-erp-parity-docs P3）真页面流程共用片段：
`erp_cc_guide_documents_new.py`（手工新建采购）、`erp_cc_guide_documents_amend.py`（修改采购单）各调一次。

备数照 `erp_cc_operator_intake.prepare` 同一套造法（直写、本月、这家公司的账套最小主档，带两个合格存货科目组：手工录入的行是新物料，
判定卡上选「新建」），再开一段干净的直写对话（放过票的那段对话上挂着收单记录的提示，不出业务菜单）。修改那条另把那条识别完成的
采购收单记录用网页同一个入账函数（``intake.submit_chat``）提交成采购单（已提交、备数进程里不排写账 = 还没写进账本），作被修改的原单。

页面上全靠点（不调引导接口、不经模型）：业务菜单「单据」→ 操作（新建 / 修改）→ 方向「采购」→（修改：选那张）→ 复核 → 点确定交给
采购引导 → 采购引导卡先在复核卡上填票面（`cc_guide_review_lines_lib`：填格、加一行、删一行）→ 点「确定」→ 判定卡逐题照推荐或第一项点 →
复核 →「写入」→ 结果卡。
"""
from __future__ import annotations

import json
import time

import cowork_cc_guide_form_lib as form
import erp_cc_guide_documents_lib as documents_lib
import erp_cc_operator_intake as intake_flow
from cc_guide_review_lines_lib import HELP
from cc_lib import JS
from erp_lib import void_documents

USER = intake_flow.USER


def prepare(lab, manifest, original: bool):
    params = intake_flow.prepare(lab, manifest, direction="purchase", mode="chat", new_item=True)
    try:
        made = lab.python(manifest["site"], f"""
from pearnly_erp_portal.express import push
from pearnly_erp_portal.integrations import intake
frappe.set_user({USER!r})
original = None
if {original!r}:
    # 被修改的原单：识别完成的采购收单记录用网页同一个入账函数提交（备数不排写账 = 还没写进账本，CC 里能修改）
    record = frappe.get_doc(intake.DOCTYPE, {params['intake']!r})
    read = json.loads(record.result or "{{}}")
    for line in read.get("lines") or []:
        line["unit"] = line.get("unit") or "ชิ้น"   # 票面写了单位：复核卡上要看得见
    frappe.db.set_value(intake.DOCTYPE, record.name, "result", json.dumps(read, ensure_ascii=False))
    chosen = json.loads(record.line_choices or "{{}}")
    frappe.db.set_value(intake.DOCTYPE, record.name, "line_choices", json.dumps({{**chosen, "payment_decided": True}}))
    queue, push.queue = push.queue, lambda doctype, name: None
    try:
        original = intake.submit_chat({params['intake']!r})["name"]
    finally:
        push.queue = queue
from pearnly_core.assistant import sessions
clean = sessions.create(project={params['company']!r}, period=frappe.utils.today()[:7], mode="chat")
frappe.db.set_value("Pearnly Assistant Session", {{"session_id": clean["id"]}}, "title", {params['tag'] + '-manual'!r})
paid = frappe.db.get_value("Purchase Document", original, ["is_paid", "payment_method", "source"], as_dict=True) if original else {{}}
lines = frappe.get_all("Purchase Line", filters={{"parent": original}}, fields=["product", "category", "warehouse", "wht_rate", "qty",
                                                                              "unit_price", "item_type"], order_by="idx asc") if original else []
frappe.db.commit()
print(json.dumps({{"clean": clean["id"], "original": original, "original_lines": lines, "original_head": paid,
                  "month": frappe.utils.today()[:7]}}, default=str))
""")
    except Exception:
        intake_flow.cleanup(lab, manifest, params)
        raise
    return {**params, **made, "doc": "P:" + made["original"] if made.get("original") else "", "session_main": params["session"],
            "cases": []}


def open_clean(params):
    return form.open_conversation({**params, "session": params["clean"]})


def hand_over(name: str = "交给采购引导"):
    """「单据」卡复核上点确定：交给采购引导，对话里接着出采购引导卡、先在复核卡上填票面（主按钮是「确定」）。"""
    return {"name": name, "js": JS + HELP +
            "await until(()=>card()?.querySelector('[data-slot=\"cc-guide-confirm\"]'),160); const b=card()?.querySelector('[data-slot=\"cc-guide-confirm\"]'); "
            "const enabled=!!b&&!b.disabled; b?.click(); "
            "await until(()=>card()?.dataset.business==='purchase'&&card().querySelector('[data-slot=\"cc-guide-review\"]'),160); await sleep(800); "
            "const r=card()?.querySelector('[data-slot=\"cc-guide-review\"]'); "
            "return {clicked: !!b, enabled, business: card()?.dataset.business||'', source: r?.dataset.source||'', "
            "confirm: card()?.querySelector('[data-slot=\"cc-guide-confirm\"]')?.innerText.trim()||'', "
            "docs: [...(r?.querySelectorAll('[data-slot=\"cc-guide-doc\"]')||[])].map(d=>d.dataset.doc), text: r?.innerText||''};"}


def runs(lab, manifest, params):
    """这段干净对话里的引导运行（单据卡一次、采购引导一次）、采购引导交进来的那条收单记录与它提交出的单。"""
    return lab.python(manifest["site"], f"""
runs = frappe.get_all("Pearnly Assistant Guide Run", filters={{"session_id": {params['clean']!r}}},
                      fields=["name", "business", "status", "consent", "documents"], order_by="creation asc", limit_page_length=5)
ids = []
for run in runs:
    ids += [d for d in (json.loads(run.pop("documents") or "{{}}").get("doc_ids") or []) if str(d).startswith("I:")]
record = frappe.db.get_value("ERP LINE Intake", ids[0][2:], ["name", "status", "purchase", "amends", "source", "source_file_name"],
                             as_dict=True) if ids else None
print(json.dumps({{"runs": runs, "record": record}}, default=str))
""")


def web_view(lab, manifest, params, name):
    """网页采购列表与单据页同一个读法（本人、这家公司、这个月）：这张单在不在列表里、单据页的字段与行。"""
    return lab.python(manifest["site"], f"""
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.purchasing import records
frappe.set_user({USER!r})
with companies.acting({params['company']!r}):
    listed = [row["name"] for row in records.rows({{"month": {params['month']!r}}}, start=0, limit=200)]
    doc = records.get({name!r})
print(json.dumps({{"listed": {name!r} in listed, "status": doc.get("status"), "source": doc.get("source"), "doc_no": doc.get("doc_no"),
                  "supplier_name": doc.get("supplier_name"), "corrected_from": doc.get("corrected_from"), "void_reason": doc.get("void_reason"),
                  "is_paid": doc.get("is_paid"), "payment_method": doc.get("payment_method"), "ledger_state": doc.get("ledger_state"),
                  "lines": [{{k: row.get(k) for k in ("description", "qty", "unit_price", "product", "category", "warehouse", "wht_rate",
                                                     "item_type")}} for row in doc.get("lines") or []]}}, default=str))
""")


def web_void(lab, manifest, name, attempts=4):
    """网页「作废」同一个函数（`purchasing.entry.cancel`）：能继续走后续动作。直写确定后后台写账任务可能正锁着这张单，等一下再来。"""
    for attempt in range(attempts):
        try:
            return lab.python(manifest["site"], f"""
from pearnly_erp_portal.purchasing import entry
frappe.set_user({USER!r})
done = entry.cancel({name!r}, "flow void after CC")
frappe.db.commit()
print(json.dumps(done, default=str))
""")
        except Exception:
            if attempt == attempts - 1:
                raise
            time.sleep(15)


def cleanup(lab, manifest, params):
    made = lab.python(manifest["site"], f"""
names = []
for sid in [{params.get('clean') or ''!r}]:
    for run in frappe.get_all("Pearnly Assistant Guide Run", filters={{"session_id": sid}}, pluck="documents", limit_page_length=5):
        names += [d[2:] for d in (json.loads(run or "{{}}").get("doc_ids") or []) if str(d).startswith("I:")]
made = [frappe.db.get_value("ERP LINE Intake", name, "purchase") for name in names if frappe.db.exists("ERP LINE Intake", name)]
print(json.dumps({{"records": names, "made": [m for m in made if m]}}))
""")
    for attempt in range(4):
        try:
            if made.get("made"):
                void_documents(lab, manifest["site"], made["made"], doctype="Purchase Document")
            break
        except Exception:
            if attempt == 3:
                raise
            time.sleep(15)
    if made.get("records"):
        lab.python(manifest["site"], f"""
frappe.set_user("Administrator")
for name in {made['records']!r}:
    if frappe.db.exists("ERP LINE Intake", name):
        frappe.delete_doc("ERP LINE Intake", name, ignore_permissions=True, force=True)
frappe.db.commit()
print("{{}}")
""")
    documents_lib.cleanup(lab, manifest, {**params, "session": params.get("session_main") or params.get("session")})
