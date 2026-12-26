"""流程用例：Cowork 代录单排着时钉的那台电脑离线了，开着的页面不刷新也写出在等哪台（D-43；ERP 那条 `cc_operator_computer_gone.py`）。

电脑与任务的造法、清理同 `cowork_operator_pinned.py`：一台电脑、一张票走交单正式入口，排着没人领。只用 new 数据集。
"""
from __future__ import annotations

import uuid

import cc_operator_left_online_lib as shared
import cowork_operator_pinned as pinned
from cowork_office_writer import B, DEVICES, SEED
from cowork_operator_lib import CLEANUP, LABEL

TITLE = "Cowork 代录单排着时钉的电脑离线：开着的页面不刷新，状态行自己写出在等哪台电脑"


def prepare(lab, manifest):
    params = lab.python(manifest["site"], CLEANUP + pinned.TASKS + "drop_tasks()\ntokens = {}\n" + SEED + f"""
from datetime import datetime, timezone
from pearnly_core.assistant import attention, sessions
from pearnly_core.express_operator import api
frappe.db.set_value("User", {B!r}, "language", "zh")
one = computer([{B!r}])
frappe.db.set_value({DEVICES!r}, one["device"], "page_device", "flow-page-one", update_modified=False)
frappe.db.commit()
frappe.cache.set_value(attention.LAST + {B!r}, "flow-page-one", expires_in_sec=600)
frappe.set_user({B!r})
name = recognized("FLOW-GONE-{uuid.uuid4().hex[:6].upper()}")
made = sessions.create(project=company["id"], period=period, mode="operator")
frappe.db.commit()
handed = api.hand_in(company["id"], made["task"], [name])
frappe.db.set_value(credentials.DOCTYPE, one["machine"].credential_id, "last_seen_at",
                    datetime.now(timezone.utc).replace(tzinfo=None), update_modified=False)
frappe.db.commit()
print(json.dumps({{"session": made["id"], "task": made["task"], "results": handed.get("results"),
                  "credential_doctype": credentials.DOCTYPE, "credential": one["machine"].credential_id}}, default=str))
""")
    shared.watch(lab, manifest, params["session"], params["credential_doctype"], params["credential"])
    return params


def steps(params, camera_code=None):
    return shared.steps(LABEL, params)


def judge(params, results, camera_code=None):
    return shared.judge(LABEL, results)


def verify(lab, manifest, params, camera_code=None):
    return shared.verify(params)


def cleanup(lab, manifest, params):
    shared.stop(params)
    pinned.cleanup(lab, manifest, params)
