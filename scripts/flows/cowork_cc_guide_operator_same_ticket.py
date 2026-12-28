"""流程用例：Cowork 版 CC 代录对话交票，录过的那张选「不入账」（D-24）。做法与判据见 `cc_guide_same_ticket_lib.py`；另一个选项见
`cowork_cc_guide_operator_same_ticket_again.py`。备数：同号同税号同金额的另一张识别单记成已推送成功、带 Express 单号（只在库里记）。"""
from __future__ import annotations

import cc_guide_same_ticket_lib as same
import cowork_cc_guide_operator_lib as lib

TITLE = "Cowork 版 CC 代录对话交录过的票：出「已入账」一题，选不入账 → 只留下那张并写清票号与单号，另一张照常交"
PICK = same.SKIP


def prepare(lab, manifest, entered=1, plain=1, state="success"):
    """``state``：同一张票的另一张 success = 已写进、pending = 还在排队；batch = 没交过，就是这次一起交的 ``plain`` 里那张（D-209）。"""
    params = lib.prepare(lab, manifest, "purchase")
    try:
        made = lab.python(manifest["site"], f"""
from uuid import uuid4
from pearnly_core.assistant.guide import run
from pearnly_cowork.history import storage
frappe.set_user({lib.USER!r})
HISTORY, RECORD = "Cowork OCR History", "Cowork Push Record"
first = frappe.get_doc(HISTORY, {params['doc']!r})
def another(number):
    pages = json.loads(first.pages)
    pages[0]["fields"]["invoice_number"] = number
    made = storage.create_recognized(first.workspace, pages, uuid4().hex, source="manual", confidence="high", ai_raw=pages)
    frappe.db.set_value(HISTORY, made["name"], {{"push_connection": first.push_connection, "push_account_set": first.push_account_set}})
    return made["name"]
base = {params['number']!r}
entered, plain = {{first.name: base}}, []
for index in range(1, {entered!r}):
    entered[another(f"{{base}}-E{{index}}")] = f"{{base}}-E{{index}}"
for index in range({plain!r}):
    plain.append(another(base if {state!r} == "batch" else f"{{base}}-N{{index}}"))
now = frappe.utils.now_datetime()
fields = [f for f in frappe.get_meta(RECORD).fields if f.reqd]
for number in entered.values() if {state!r} != "batch" else ():
    twin = another(number)
    record = frappe.new_doc(RECORD)
    for f in fields:
        record.set(f.fieldname, now if f.fieldtype == "Datetime" else 1 if f.fieldtype == "Int" else "{{}}" if f.fieldtype == "Long Text"
                   else (f.options or "").split("\\n")[-1] if f.fieldtype == "Select" else uuid4().hex)
    record.update({{"name": uuid4().hex, "workspace": first.workspace, "actor": {lib.USER!r}, "history": twin, "connection": first.push_connection,
                    "status": {state!r}, "external_docnum": {same.DOCNUM if state == "success" else ""!r}, "active_key": None}})
    record.db_insert()
    frappe.db.set_value(HISTORY, twin, {{"last_push_status": {state!r}, "last_push_record": record.name}})
frappe.db.commit()
found = run.start({params['session']!r}, "purchase", doc_ids=[*plain, *entered] if {state!r} == "batch" else [*entered, *plain], at="asking")
frappe.db.commit()
print(json.dumps({{"entered": entered, "plain": plain, "run": found["run"]}}, ensure_ascii=False))
""")
    except Exception:
        lib.cleanup(lab, manifest, params)
        raise
    return {**params, **made}


def steps(params, camera_code=None):
    return same.steps(params, PICK)


def judge(params, results, camera_code=None):
    return same.judge(params, results, PICK)


def written(lab, manifest, params):
    """``{单: 没撤的写账件几件}``。"""
    return lab.python(manifest["site"], f"""
print(json.dumps({{doc: frappe.db.count("Cowork Push Record", {{"history": doc, "status": ["!=", "cancelled"]}})
                  for doc in {[*params['entered'], *params['plain']]!r}}}))
""")


def verify(lab, manifest, params, camera_code=None, pick=PICK):
    return same.verified(params, written(lab, manifest, params), pick)


cleanup = lib.cleanup
