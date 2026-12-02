"""引导菜单的账本判定（hooks ``pearnly_guide_ledger`` → `express.conversation.guide_ledger`）按对话挂的公司、或新建页首页选的公司
（12-02 真机：首页选了 Express 公司，「…」里仍没有入库 / 出库 / 调拨 / 物料调整）。

在锁定的 Frappe 运行时里跑（候选离线车道）；库与 MR.ERP 判定是替身。
"""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import frappe

from pearnly_erp_portal.express import conversation

COMPANIES = {"CO-EXP": 1, "CO-NONE": 0, "CO-MR": 0}


class GuideLedger(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(frappe, "db", SimpleNamespace(
            get_value=lambda doctype, name, field=None, **kw: COMPANIES.get(name)), create=True))
        self.enterContext(patch("pearnly_erp_portal.mrerp.push.handles", side_effect=lambda company: company == "CO-MR"))
        self.of_session = self.enterContext(patch("pearnly_core.assistant.projects.of_session",
                                                  return_value=("CO-NONE", "", "")))

    def test_the_new_chat_page_judges_by_the_company_chosen_on_the_home_page(self):
        self.assertEqual(conversation.guide_ledger("", project="CO-EXP"), "express_local")
        self.assertEqual(conversation.guide_ledger("", project="CO-MR"), "mrerp")
        self.assertEqual(conversation.guide_ledger("", project="CO-NONE"), "none")
        self.assertEqual(conversation.guide_ledger("", project=""), "no_company")
        self.of_session.assert_not_called()

    def test_a_conversation_is_judged_by_its_own_company_not_the_home_page(self):
        self.assertEqual(conversation.guide_ledger("S1", project="CO-EXP"), "none")
        self.of_session.assert_called_once_with("S1")



class MenuRule(unittest.TestCase):
    """12-02 一套菜单规则：采购 / 销售各按自己的功能出（`access.guard`，同网页）；本人可见的公司恰好一家才自动选。"""

    def test_purchase_and_sales_follow_their_own_function(self):
        from pearnly_erp_portal.express import cc_guides

        held = {"buyer@x": {"purchase.write"}, "seller@x": {"sales.write"}}
        with patch("pearnly_erp_portal.access.guard.has", side_effect=lambda cap, user=None: cap in held.get(user, set())):
            self.assertEqual((cc_guides.allowed_purchase("buyer@x"), cc_guides.allowed_sales("buyer@x")), (True, False))
            self.assertEqual((cc_guides.allowed_purchase("seller@x"), cc_guides.allowed_sales("seller@x")), (False, True))
            self.assertFalse(cc_guides.allowed_purchase("Guest"))
        self.assertEqual({guide["id"]: guide.get("allowed") for guide in cc_guides.GUIDES},
                         {"purchase": "pearnly_erp_portal.express.cc_guides.allowed_purchase",
                          "sales": "pearnly_erp_portal.express.cc_guides.allowed_sales"})

    def test_only_one_visible_company_is_named(self):
        from pearnly_erp_portal.masters import cc_projects

        for visible, want in (({"CO-1"}, "CO-1"), ({"CO-1", "CO-2"}, ""), (set(), "")):
            with patch.object(cc_projects, "_visible", return_value=visible):
                self.assertEqual(cc_projects.only("u@x"), want, visible)

if __name__ == "__main__":
    unittest.main()
