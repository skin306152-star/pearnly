#!/usr/bin/env python3
"""No Frappe: one failing ERP boot item must not take the others (LINE, warehouse) with it."""
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock, patch

MODULE = Path(__file__).resolve().parents[1] / "apps/pearnly_erp_portal/pearnly_erp_portal/masters/boot.py"


class Boot(dict):
    __getattr__ = dict.get


class ErpBootItems(unittest.TestCase):
    def setUp(self):
        self.frappe = types.ModuleType("frappe")
        self.frappe.conf = {"pearnly_product": "erp"}
        self.frappe.log_error = Mock()
        # 当前公司接没接 Express：勾了「接 Express」且 CC 桌面版报过它的账套（`express.push.linked`，用户 10-29）
        self.push = types.ModuleType("pearnly_erp_portal.express.push")
        self.push.linked = Mock(return_value=True)
        express = types.ModuleType("pearnly_erp_portal.express")
        express.push = self.push
        self.companies = types.ModuleType("pearnly_erp_portal.masters.company")
        self.companies.company_options = Mock(return_value=[{"name": "CO-00001"}])
        self.companies.active_company = Mock(return_value="CO-00001")
        self.companies.selling_warehouse = Mock(return_value="WH-1")
        self.guard = types.ModuleType("pearnly_erp_portal.access.guard")
        self.guard.has = Mock(return_value=True)
        # 看不看得到参考成本：单据里就地新建物料的弹窗据此出不出那一格（12-10 走查 O2）
        self.guard.cost_visible = Mock(return_value=False)
        # 「从连接添加」自动弹窗的两项（公司接入重做第 2 批）：能不能建公司、本人还没看过的新账套几家
        self.cc_service = types.ModuleType("pearnly_erp_portal.masters.cc_service")
        self.cc_service.can_build = Mock(return_value=True)
        self.ledger_prompt = types.ModuleType("pearnly_erp_portal.masters.ledger_prompt")
        self.ledger_prompt.unseen = Mock(return_value=2)
        masters = types.ModuleType("pearnly_erp_portal.masters")
        masters.company = self.companies
        masters.cc_service, masters.ledger_prompt = self.cc_service, self.ledger_prompt
        access = types.ModuleType("pearnly_erp_portal.access")
        access.guard = self.guard
        modules = patch.dict(sys.modules, {
            "frappe": self.frappe, "pearnly_erp_portal": types.ModuleType("pearnly_erp_portal"),
            "pearnly_erp_portal.masters": masters, "pearnly_erp_portal.masters.company": self.companies,
            "pearnly_erp_portal.masters.cc_service": self.cc_service, "pearnly_erp_portal.masters.ledger_prompt": self.ledger_prompt,
            "pearnly_erp_portal.express": express, "pearnly_erp_portal.express.push": self.push,
            "pearnly_erp_portal.access": access, "pearnly_erp_portal.access.guard": self.guard})
        modules.start()
        self.addCleanup(modules.stop)
        self.namespace = {}
        exec(compile(MODULE.read_text(), str(MODULE), "exec"), self.namespace)

    def test_all_items_present_when_everything_works(self):
        boot = Boot()
        self.namespace["boot_session"](boot)
        # 没有 `pearnly_warehouse`：单据的仓库建议改由各表单问 `warehouses.api_prefill`（多仓闭环 P1）
        self.assertEqual(boot, {"pearnly_companies": [{"name": "CO-00001"}], "pearnly_company": "CO-00001",
                                "pearnly_line": True, "pearnly_cost": False,
                                "pearnly_edit": {"ERP Supplier": True, "ERP Customer": True, "ERP Product": True}, "pearnly_express": True, "pearnly_new_ledgers": 2,
                                "pearnly_can_build": True})
        self.frappe.log_error.assert_not_called()

    def test_tenant_without_company_still_gets_line(self):
        # mrerp 2026-09-30: no company yet → active_company raises; LINE must still show.
        self.companies.company_options.side_effect = PermissionError("No company")
        self.companies.active_company.side_effect = PermissionError("No company")
        self.companies.selling_warehouse.side_effect = PermissionError("No company")
        boot = Boot()
        self.namespace["boot_session"](boot)
        self.assertEqual(boot["pearnly_line"], True)
        self.assertEqual((boot["pearnly_companies"], boot["pearnly_company"]), ([], ""))
        self.assertEqual(self.frappe.log_error.call_count, 2)

    def test_line_check_failure_defaults_to_hidden(self):
        self.guard.has.side_effect = RuntimeError("fixture")
        boot = Boot()
        self.namespace["boot_session"](boot)
        self.assertIs(boot["pearnly_line"], False)
        self.assertEqual(boot["pearnly_company"], "CO-00001")

    def test_express_check_failure_defaults_to_not_linked(self):
        self.push.linked.side_effect = RuntimeError("fixture")
        boot = Boot()
        self.namespace["boot_session"](boot)
        self.assertIs(boot["pearnly_express"], False)
        self.assertEqual(boot["pearnly_line"], True)

    def test_express_follows_the_current_company(self):
        self.push.linked.return_value = False
        boot = Boot()
        self.namespace["boot_session"](boot)
        self.assertIs(boot["pearnly_express"], False)
        self.push.linked.assert_called_with("CO-00001")

    def test_non_product_site_is_untouched(self):
        self.frappe.conf = {}
        boot = Boot()
        self.namespace["boot_session"](boot)
        self.assertEqual(boot, {})


if __name__ == "__main__":
    unittest.main()
