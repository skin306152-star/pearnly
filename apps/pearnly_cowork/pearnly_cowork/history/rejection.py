"""单据上的「已拒绝」标记（CC 引导卡上点「拒绝」= 这几张这次不入账，12-03 主会话）。

标记是单独的勾选字段 ``guide_rejected``（`push_state.REJECTED_FIELD`），不动识别字段 ``is_not_invoice``，撤回能精确还原。
「等着录入」、待处理、自动推都按它排除；单据页照样列出，提示区可撤回（同推送「撤回」的按钮区）。
引导卡（`assistant.guide_documents.reject / restore`）与单据页（`history.api.restore_rejected`）共用这一个函数。
"""
from __future__ import annotations

import frappe

from pearnly_cowork.history import push_state, storage

PUSHED_OR_ON_ITS_WAY = ("pending", "success")   # 同 `assistant.tools.PUSHED_OR_ON_ITS_WAY`：推成 / 在推的不改


def mark(names, rejected: bool) -> list:
    """锁住逐张改：只改本人看得到、能改、还没推成也不在推的；回真的改了的单据名。不改修改时间（只是内部标记，列表不跳）。"""
    done = []
    for name in list(dict.fromkeys(str(item) for item in names or () if item)):
        try:
            doc = storage.read(name, for_update=True)  # loop-query: 一张卡上的票（最多 200 张）或单据页的一张
            doc.check_permission("write")
        except (frappe.DoesNotExistError, frappe.PermissionError):
            frappe.clear_messages()
            continue
        if bool(doc.get(push_state.REJECTED_FIELD)) == rejected or str(doc.last_push_status or "") in PUSHED_OR_ON_ITS_WAY:
            continue
        frappe.db.set_value(storage.DOCTYPE, name, push_state.REJECTED_FIELD, int(rejected), update_modified=False)
        done.append(name)
    return done
