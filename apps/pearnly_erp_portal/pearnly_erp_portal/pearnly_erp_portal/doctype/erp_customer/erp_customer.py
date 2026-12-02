# -*- coding: utf-8 -*-
"""客户（销售买单方）。

买方类型决定哪些字段有意义（旧线上同样口径）：匿名买家没有税号；只有公司才有分店。
归一化在服务层做，落库前就把不该有的值清掉，避免"匿名客户带税号"这种脏数据。
"""

import frappe
from frappe.model.document import Document

from pearnly_erp_portal.express import locks as express_locks


def normalize(row):
    """按买方类型清掉不该有的值（落库前；提交前的写账判定按它推算随单将建的档，`sales.entry.submitted_customer`）。"""
    if row.get("party_type") != "company":
        row.update({"tax_id": None, "branch_type": None, "branch_no": None})
    elif row.get("branch_type") != "branch":
        row.update({"branch_no": None})
    return row


class ERPCustomer(Document):
    def validate(self):
        express_locks.guard(self)
        normalize(self)
