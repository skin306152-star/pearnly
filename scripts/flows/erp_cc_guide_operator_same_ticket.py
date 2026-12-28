"""流程用例：ERP 版 CC 代录对话交票，录过的那张选「不入账」（D-24）。做法与判据见 `cc_guide_same_ticket_lib.py`；另一个选项见
`erp_cc_guide_operator_same_ticket_again.py`。备数：录过的那张先用网页同一个入账函数提交成采购单、只在库里记成已写进 Express。"""
from __future__ import annotations

import json

import cc_guide_same_ticket_lib as same
import erp_cc_guide_operator_lib as lib
from erp_lib import void_documents

TITLE = "ERP 版 CC 代录对话交录过的票：出「已入账」一题，选不入账 → 只留下那张并写清票号与单号，另一张照常交"
PICK = same.SKIP


def prepare(lab, manifest, entered=1, plain=1, state="written"):
    """``state``：同一张票的另一张 written = 已写进、queued = 还在排队；batch = 没交过，就是这次一起交的 ``plain`` 里那张（D-209）。"""
    params = lib.prepare(lab, manifest, "purchase")
    made = lab.python(manifest["site"], f"""
import base64, hashlib
from pearnly_core.assistant.guide import run
from pearnly_erp_portal.express import push
from pearnly_erp_portal.integrations import intake
frappe.set_user({lib.USER!r})
first = frappe.get_doc(intake.DOCTYPE, {params['intake']!r})
pixel = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
def another(number, mark, decided=False):
    content = pixel + mark.encode()
    file = frappe.get_doc({{"doctype": "File", "file_name": mark + ".png", "is_private": 1, "content": content}}).insert()
    doc = frappe.copy_doc(first)
    result = {{**json.loads(first.result), "doc_no": number}}
    chosen = json.loads(first.line_choices or "{{}}")
    doc.update({{"request_key": first.request_key + mark, "source_file": file.file_url, "source_file_name": file.name,
                 "file_hash": hashlib.sha256(content).hexdigest(), "result": json.dumps(result, ensure_ascii=False),
                 "line_choices": json.dumps({{**chosen, **({{"payment_decided": True}} if decided else {{}})}})}})
    return doc.insert(ignore_permissions=True).name
base = json.loads(first.result)["doc_no"]
entered, plain, posted, copies = {{"I:" + first.name: base}}, [], [], []
for index in range(1, {entered!r}):
    name = another(f"{{base}}-E{{index}}", f"{{first.name}}-e{{index}}")
    entered["I:" + name] = f"{{base}}-E{{index}}"; copies.append(name)
for index in range({plain!r}):
    name = another(base if {state!r} == "batch" else f"{{base}}-N{{index}}", f"{{first.name}}-n{{index}}")
    plain.append("I:" + name); copies.append(name)
queue, push.queue = push.queue, lambda doctype, name: None  # 备数提交不排写账（只在这个进程里）
try:
    for index, number in enumerate(entered.values() if {state!r} != "batch" else ()):
        twin = another(number, f"{{first.name}}-t{{index}}", decided=True); copies.append(twin)
        document = intake.submit_chat(twin)["name"]
        frappe.db.set_value("Purchase Document", document, {{"ledger_state": {state!r}, "ledger_docnum": {same.DOCNUM if state == "written" else None!r}}}, update_modified=False)
        posted.append(document)
finally:
    push.queue = queue
frappe.db.commit()
found = run.start({params['session']!r}, "purchase", doc_ids=[*plain, *entered] if {state!r} == "batch" else [*entered, *plain], at="asking")
frappe.db.commit()
print(json.dumps({{"entered": entered, "plain": plain, "posted": posted, "copies": copies, "run": found["run"]}}, ensure_ascii=False))
""")
    return {**params, **made}


def steps(params, camera_code=None):
    return same.steps(params, PICK)


def judge(params, results, camera_code=None):
    return same.judge(params, results, PICK)


def written(lab, manifest, params):
    """``{单: 没撤的写账件几件}``。"""
    return lab.python(manifest["site"], f"""
out = {{}}
for doc in {[*params['entered'], *params['plain']]!r}:
    made = frappe.db.get_value("ERP LINE Intake", doc[2:], "purchase")
    out[doc] = frappe.db.count("Pearnly CC Job", {{"source_name": made, "status": ["!=", "cancelled"]}}) if made else 0
print(json.dumps(out))
""")


def verify(lab, manifest, params, camera_code=None, pick=PICK):
    return same.verified(params, written(lab, manifest, params), pick)


def cleanup(lab, manifest, params):
    if params.get("copies"):
        made = lab.python(manifest["site"], f"""
for name in {params['posted']!r}:
    frappe.db.set_value("Purchase Document", name, {{"ledger_state": None, "ledger_docnum": None}}, update_modified=False)
frappe.db.commit()
print(json.dumps([row for row in frappe.get_all("ERP LINE Intake", filters={{"name": ["in", {params['copies']!r}]}}, pluck="purchase") if row]))
""")
        if made:
            void_documents(lab, manifest["site"], made, doctype="Purchase Document")
    lib.cleanup(lab, manifest, params)
    if params.get("copies"):
        lab.python(manifest["site"], f"""
for name in {params['copies']!r}:
    frappe.delete_doc("ERP LINE Intake", name, force=1, ignore_permissions=True)
frappe.db.commit()
print("{{}}")
""")
