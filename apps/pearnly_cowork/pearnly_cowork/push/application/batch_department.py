"""按批预选的部门（12-15）在推送这一侧：票上这一批选的部门交给写账规则、网页新建录入要那一格。

声明（出不出、选项、预填、核对）在 `connections.batch_fields`，这里只读它。
"""
from typing import Any, Dict

import frappe

from pearnly_core.express_rules.targets.identity import normalize_express_account_key
from pearnly_cowork.access import scope
from pearnly_cowork.connections import batch_fields

KIND = batch_fields.KIND


def fixed_for(history: str, connection: str, account_set: str) -> Dict[str, str]:
    """推送服务的钩子（``cowork_push_fixed_choices``）：这张票上传前这一批选的部门，只在推往票上记的同一连接、同一份账套时给。"""
    row = frappe.db.get_value("Cowork OCR History", history, ["push_connection", "push_account_set", "push_department"],
                              as_dict=True)
    value = str((row or {}).get("push_department") or "").strip()
    if not value or row.push_connection != connection or (
            normalize_express_account_key(row.push_account_set) != normalize_express_account_key(account_set)):
        return {}
    return {KIND: value}


def intake_view(connection: str, account_set_key: str, direction: str) -> Dict[str, Any]:
    """新建录入对话框要这一格（接口 `push.application.api.batch_department`）：要录入权限。"""
    scope.require("intake")
    return batch_fields.view(connection, account_set_key, direction)


__all__ = ["KIND", "fixed_for", "intake_view"]
