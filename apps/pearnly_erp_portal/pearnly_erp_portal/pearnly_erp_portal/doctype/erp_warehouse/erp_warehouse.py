# -*- coding: utf-8 -*-
"""仓库。**没有"默认仓"**（用户 2026-09-24："不要做默认仓，依赖全部删掉"）：
哪个单据、哪台收银台用哪个仓，都写在那个地方自己身上（见 `inventory/warehouses.py` 抬头）。

所以这个控制器不做仓的联动；只核账本写者锁、接了账本的公司不在这里新建与改名（同部门，12-24 D-84）与仓位编码不重（11-07）。
"""

import frappe
from frappe import _
from frappe.model.document import Document

from pearnly_erp_portal.express import locks as express_locks


class ERPWarehouse(Document):
    def validate(self):
        express_locks.guard(self)
        self._only_from_ledger()
        # 仓位编码同一仓库里不能重（11-07）：仓位清单页之外的保存路径（导入、后台、桌面表单）也拦
        from pearnly_erp_portal.inventory import locations

        duplicate = locations.duplicate_code(self.get("locations"))
        if duplicate:
            frappe.throw(_(locations.DUPLICATE_CODE) + f": {duplicate}")

    def _only_from_ledger(self):
        """接了账本的公司：仓库只从账本读回。页面之外的保存路径（原生接口、导入、后台）也拦，不只靠 `warehouses.create_warehouse`。
        放行两种系统写入：主档同步（``express_sync``）、建公司时配的仓（``company_setup``，`warehouses.ensure_for_company`）。"""
        if self.flags.express_sync or self.flags.company_setup:
            return
        from pearnly_erp_portal.inventory import warehouses

        if self.is_new():
            if warehouses.ledger_of(self.company):
                frappe.throw(warehouses.ledger_first(self.company))
            return
        before = self.get_doc_before_save()
        if before is None:
            return
        if before.get("company") and before.get("company") != self.company:
            # 换归属等于把引用它的历史单据与库存一起换到另一家公司，也绕过上面的「不许新建」
            frappe.throw(_("Not permitted"), frappe.PermissionError)
        # 没接账本时自己建、账本里没有的那几个：不改编号与名称，只剩停用、备注与仓位清单（账本读回的行上面的锁已拦）
        if any(str(before.get(field) or "").strip() != str(self.get(field) or "").strip() for field in warehouses.NAME_FIELDS) \
                and warehouses.ledger_of(self.company):
            frappe.throw(warehouses.ledger_first(self.company))
