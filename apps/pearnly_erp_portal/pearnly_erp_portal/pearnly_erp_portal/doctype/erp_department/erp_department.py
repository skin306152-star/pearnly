# -*- coding: utf-8 -*-
"""部门：公司下面的主档（2026-12-22，照 Express 的部门表：代码、名称、第二名称、简称）。

单据的单头引用它，一张单一个部门、可以不填；明细、物料、往来、库存结存都不分部门（Express 原样，证据见
`docs/work/2026-12-22-erp-department-评估.md` 0.1 节）。接了账本的公司由主档同步写（`express.masters._departments`），
账本里有的栏位在这里不能改（`express.locks`）；没接账本的公司自己建（`masters.departments`）。
"""
import frappe
from frappe import _
from frappe.model.document import Document

from pearnly_erp_portal.express import locks as express_locks
from pearnly_erp_portal.masters import departments


class ERPDepartment(Document):
    def validate(self):
        express_locks.guard(self)
        if self.is_new() and not self.flags.express_sync and departments.ledger_managed(self.company):
            # 接了账本的公司只从账本读回：页面之外的新建路径（原生接口、导入）也拦，不只靠 `masters.departments` 的接口
            frappe.throw(departments.ledger_first(self.company))
        self.department_code = departments.clean_code(self.department_code)
        self.department_name = str(self.department_name or "").strip()
        if not self.is_new() and not self.flags.express_sync and departments.ledger_managed(self.company):
            # 接了账本的公司不在这里改代码与名称：没接账本时自己建、账本里没有的那几条也一样（账本读回的行上面的锁已拦），
            # 只剩停用。页面之外的保存路径（原生接口、导入）同一口径
            before = self.get_doc_before_save()
            if before is not None and any(str(before.get(field) or "").strip() != str(self.get(field) or "").strip()
                                          for field in departments.NAME_FIELDS):
                frappe.throw(departments.ledger_first(self.company))
        # 同一家公司里代码不能重：页面之外的保存路径（导入、后台、主档同步）也拦
        if frappe.db.exists("ERP Department", {"company": self.company, "department_code": self.department_code,
                                               "name": ["!=", self.name or ""]}):
            frappe.throw(_(departments.CODE_TAKEN))
        if not self.is_new():
            previous = frappe.db.get_value("ERP Department", self.name, "company")
            if previous and previous != self.company:
                # 换归属等于把引用它的历史单据一起换到另一家公司
                frappe.throw(_("Not permitted"), frappe.PermissionError)

    def on_trash(self):
        # 部门没有删除（被单据引用的只停用），角色也不发删除权；接了账本的公司再拦一道：后台、原生接口都删不掉账本的部门
        if not self.flags.express_sync and departments.ledger_managed(self.company):
            frappe.throw(express_locks.message(self) if self.express_code else departments.ledger_first(self.company))
