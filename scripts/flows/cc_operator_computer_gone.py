"""流程用例：代录单排着时钉的那台电脑离线了，开着的页面不刷新也写出在等哪台（12-23 两台测试机，D-43）。

一张真采购单的写账件排在队列里、钉在一台造的电脑上（报得出这本账套、刚报到过）。页面打开后不动它，见 `cc_operator_left_online_lib`。
准备与清理借 `cc_operator_round`；造的电脑移除。只用 new 数据集。
"""
from __future__ import annotations

import cc_operator_left_online_lib as shared
import cc_operator_round as base

TITLE = "代录单排着时钉的电脑离线：开着的页面不刷新，状态行自己从「等电脑空闲」变成「等待电脑 · 名称」"
USER, NAME = base.USER, "PC-FLOW-GONE"


def prepare(lab, manifest):
    params = base.prepare(lab, manifest)
    params = {**params, **lab.python(manifest["site"], f"""
from pearnly_core.cc_desktop import books, devices, documents
from pearnly_core.express_operator import tasks
from pearnly_erp_portal.express import push
frappe.set_user({USER!r})
name = {params["docs"][0]!r}
device = devices.register(device_key="flow-gone-" + frappe.generate_hash(length=32), device_name={NAME!r})["device"]
book = frappe.get_all("Pearnly CC Book", filters={{"book_key": {params["book"]!r}}}, fields=["path", "company", "tax_id", "branch", "period_start",
                                                                                          "period_end", "uid"], limit_page_length=1)[0]
books.replace(device, [{{"path": book.path, "company": book.company, "tax_id": book.tax_id, "branch": book.branch, "writable": True,
                        "period_start": str(book.period_start), "period_end": str(book.period_end), "uid": book.uid}}], devices.now())
job = frappe.db.get_value(push.PURCHASE, name, "ledger_job")
frappe.db.set_value("Pearnly CC Job", job, {{"status": "queued", "reason": "", "meta_json": None, "last_device": None, "route_device": device}},
                    update_modified=False)
frappe.db.set_value(push.PURCHASE, name, {{"ledger_state": "queued", "ledger_reason": ""}}, update_modified=False)
frappe.db.commit()
task = frappe.get_doc(tasks.DOCTYPE, {params["task"]!r}, for_update=True)
task.documents = [row for row in task.documents if row.doc_id == "P:" + name]
for row in task.documents:
    row.update({{"state": "queued", "done_at": None, "reason": ""}})
task.status, task.finished_at, task.computer = "queued", None, device
task.flags.ignore_permissions = True
task.save()
frappe.db.set_value(documents.DEVICE, device, {{"last_seen_at": devices.now(), "max_payload_version": 99}}, update_modified=False)
frappe.db.commit()
print(json.dumps({{"gone_device": device}}))
""")}
    shared.watch(lab, manifest, params["session"], "Pearnly CC Device", params["gone_device"])
    return params


def steps(params, camera_code=None):
    return shared.steps(NAME, params)


def judge(params, results, camera_code=None):
    return shared.judge(NAME, results)


def verify(lab, manifest, params, camera_code=None):
    return shared.verify(params)


def cleanup(lab, manifest, params):
    shared.stop(params)
    try:
        base.cleanup(lab, manifest, params)
    finally:
        if params.get("gone_device"):
            lab.python(manifest["site"], f"""
frappe.db.delete("Pearnly CC Book", {{"device": {params["gone_device"]!r}}})
frappe.db.delete("Pearnly CC Device", {{"name": {params["gone_device"]!r}}})
frappe.db.commit()
print("{{}}")
""")
