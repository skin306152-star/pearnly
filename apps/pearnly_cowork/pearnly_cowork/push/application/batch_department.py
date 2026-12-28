"""按批预选的部门（12-15）在推送这一侧：票上这一批选的部门交给写账规则、网页新建录入要那一格。

声明（出不出、选项、预填、核对）在 `connections.batch_fields`，这里只读它。
"""
from typing import Any, Dict

import frappe

from pearnly_core.express_rules.targets.identity import normalize_express_account_key
from pearnly_cowork.access import scope
from pearnly_cowork.connections import batch_fields
from pearnly_cowork.history import storage

KIND = batch_fields.KIND


def fixed_for(history: str, connection: str, account_set: str) -> Dict[str, str]:
    """推送服务的钩子（``cowork_push_fixed_choices``）：这张票选的部门，只在推往选它时的那本账套时给——对话里答的记着是哪本
    （``push_department_book``，D-210），上传前这一批选的就是票上记的去向。"""
    row = frappe.db.get_value("Cowork OCR History", history, ["push_connection", "push_account_set", "push_department",
                                                              "push_department_book"], as_dict=True)
    value = str((row or {}).get("push_department") or "").strip()
    if not value:
        return {}
    places = storage.parse(row.get("push_department_book") or "[]") or [[row.push_connection, row.push_account_set]]
    wanted = (str(connection or ""), normalize_express_account_key(account_set))
    return {KIND: value} if wanted in {(str(place[0] or ""), normalize_express_account_key(place[1])) for place in places} else {}


def intake_view(connection: str, account_set_key: str, direction: str) -> Dict[str, Any]:
    """新建录入对话框要这一格（接口 `push.application.api.batch_department`）：要录入权限。弹窗口径见 `batch_fields.dialog`。"""
    scope.require("intake")
    return batch_fields.dialog(batch_fields.view(connection, account_set_key, direction))


def choose_for(histories, connection: str, account_set_key: str, direction: str, department: str) -> int:
    """提交时才选账套的票（编辑页提交遇没记账套的票，「新建录入」同一弹窗的「只选账套」，12-15）：弹窗里选的部门连同这次
    的去向记到这几张票上，推送时 :func:`fixed_for` 按它给写账规则。核对同 :func:`intake_view`（不在选项里的值不收）；
    票上已记了别的去向的不改。回写了几张。"""
    scope.require("intake")
    value = batch_fields.valid(batch_fields.view(connection, account_set_key, direction), department)
    key = normalize_express_account_key(account_set_key)
    if not value or not key:
        return 0
    count = 0
    for name in sorted({str(item) for item in histories or () if item}):
        doc = storage.read(name, for_update=True)  # loop-query: 一次提交里同一条连接、同一方向没记账套的票，几张到几十张
        if doc.push_account_set and (doc.push_connection != connection
                                     or normalize_express_account_key(doc.push_account_set) != key):
            continue
        frappe.db.set_value("Cowork OCR History", doc.name, {"push_connection": connection, "push_account_set": account_set_key,
                                                            "push_department": value[:20], "push_department_book": ""}, update_modified=False)
        count += 1
    return count


__all__ = ["KIND", "choose_for", "fixed_for", "intake_view"]
