"""流程用例：ERP 版 CC 代录对话里又交一张已写进账本的票（D-24）：自动跳过（用户 11-09），结果行要说清是哪张——票号、「已入账」、
账本里那张的单号（原来只写「单据 · 已入账 · 已跳过」）。备数把同一张票先提交成采购单、记成已写进 Express（只在库里记，不真写账本）。
做法与限制见 `erp_cc_guide_operator_lib.py`。"""
from __future__ import annotations

import erp_cc_guide_operator_lib as lib
from erp_lib import void_documents

TITLE = "ERP 版 CC 代录：同一张票再交 → 自动跳过，结果行写出票号与账本里那张的单号"
BUSINESS = "purchase"
DOCNUM = "RR0009123"


def prepare(lab, manifest):
    params = lib.prepare(lab, manifest, BUSINESS)
    made = lab.python(manifest["site"], f"""
from pearnly_erp_portal.express import push
from pearnly_erp_portal.integrations import intake
frappe.set_user({lib.USER!r})
record = frappe.get_doc(intake.DOCTYPE, {params['intake']!r})
twin = frappe.copy_doc(record)
twin.update({{"request_key": record.request_key + "-twin", "session_id": "",
             "line_choices": json.dumps({{**json.loads(record.line_choices or "{{}}"), "payment_decided": True}})}})
twin.insert(ignore_permissions=True)
queue, push.queue = push.queue, lambda doctype, name: None  # 备数提交不排写账（只在这个进程里）
try:
    name = intake.submit_chat(twin.name)["name"]
finally:
    push.queue = queue
frappe.db.set_value("Purchase Document", name, {{"ledger_state": "written", "ledger_docnum": {DOCNUM!r}}}, update_modified=False)
frappe.db.commit()
print(json.dumps({{"twin": name, "twin_intake": twin.name, "number": json.loads(record.result)["doc_no"]}}))
""")
    return {**params, **made}


steps = lib.steps


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    done = by.get("确定") or {}
    text = done.get("text") or ""
    return [{"case": "点写入：这一张自动跳过，行上有票号、已入账、账本里那张的单号", "seen": done,
             "ok": done.get("status") == "done" and [(r.get("doc"), r.get("status")) for r in done.get("rows") or []] == [(params["doc_id"], "held")]
             and all(word in text for word in (params["number"], "已入账", "已跳过", DOCNUM))}]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
row = frappe.db.get_value("ERP LINE Intake", {params['intake']!r}, ["status", "purchase"], as_dict=True) or {{}}
print(json.dumps(row, default=str))
""")
    return [{"case": "这一张没有再提交成单、没有交进写账", "seen": got, "ok": got.get("status") == "ready" and not got.get("purchase")}]


def cleanup(lab, manifest, params):
    if params.get("twin"):
        lab.python(manifest["site"], f"""
frappe.db.set_value("Purchase Document", {params['twin']!r}, {{"ledger_state": None, "ledger_docnum": None}}, update_modified=False)
frappe.db.commit()
print("{{}}")
""")
        void_documents(lab, manifest["site"], [params["twin"]], doctype="Purchase Document")
        lab.python(manifest["site"], f"""
frappe.delete_doc("ERP LINE Intake", {params['twin_intake']!r}, force=1, ignore_permissions=True)
frappe.db.commit()
print("{{}}")
""")
    lib.cleanup(lab, manifest, params)
