"""两个产品的写账前置判定预选同一份（12-04 主会话审定：共用层唯一的分派 `write_precheck.preselect.propose`）。

- ERP（`express.precheck._preselect`）与 Cowork（`push.express.decide.proposal`，复核页默认值与判定卡同经它）对同一张票、同一份账套
  资料、同一道题，预选的 ``(值, 来源, 依据)`` 必须相同；
- 只一边有的题型列在白名单里（有意不同，依据见 `docs/work/2026-12-04-erp-account-suggest.md` 同类核对栏）；分派认得的每一类不是
  两边对拍过，就在白名单里；
- 两个产品的预选只经分派：产品代码里不再直接调共用层的单项预选规则（`preselect.party` / `most_used` …）或旧的
  `stock_acc_group.most_used_group`。
"""
import ast
import copy
import importlib.util
import sys
import unittest
from pathlib import Path
from unittest import mock

import test_erp_express_direct as base  # noqa: E402  装好 frappe 替身与路径

from pearnly_core.write_precheck import account_suggest, preselect  # noqa: E402
from pearnly_core.write_precheck import contracts as card  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
COWORK = ROOT / "apps/pearnly_cowork/pearnly_cowork"
TAX = "0105555000011"
CHART = [{"code": "4100-01", "name": "รายได้จากการขาย", "type": "4"},
         {"code": "5320-01", "name": "ค่าน้ำมันเชื้อเพลิง", "type": "5"},
         {"code": "5330-01", "name": "ค่าเครื่องเขียน", "type": "5"},
         {"code": "1120-01", "name": "เงินฝากธนาคาร กสิกร", "type": "1"},
         {"code": "1110-01", "name": "เงินสด", "type": "1"}]
GROUPS = [{"acccod": "ST10", "used_by": 4}, {"acccod": "DM", "used_by": 17}, {"acccod": "AA", "used_by": 17}]
# 只一边有的题型（有意不同）：ERP 单据自带付款状态、没有录不录与整张入账方式；Cowork 没有同期账套挑一本、收银三题、出入库单
ERP_ONLY = {"account_set", "refund", "vat_registered", "exempt_mode", "account:stock"}
COWORK_ONLY = {"payment", "document_policy", "goods_posting"}


def _load(relative, name):
    spec = importlib.util.spec_from_file_location(name, COWORK / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def cowork():
    """Cowork 的预选适配（纯模块，只依赖共用层与 Cowork 的公司规则）。"""
    express = type(sys)("pearnly_cowork.push.express")
    with mock.patch.dict(sys.modules, {"pearnly_cowork": type(sys)("pearnly_cowork"),
                                       "pearnly_cowork.push": type(sys)("pearnly_cowork.push"),
                                       "pearnly_cowork.push.express": express}):
        express.company_choices = sys.modules["pearnly_cowork.push.express.company_choices"] = \
            _load("push/express/company_choices.py", "parity_company_choices")
        return _load("push/express/decide.py", "parity_decide")


class Parity(base.PushModule):
    FIELDS = {"direction": "purchase", "seller_name": "ปตท. สาขา 1", "seller_tax": TAX, "seller_branch": "00000",
              "items": [{"name": "ดีเซล"}]}

    def setUp(self):
        super().setUp()
        sys.modules.pop("pearnly_erp_portal.express.precheck", None)
        self.addCleanup(sys.modules.pop, "pearnly_erp_portal.express.precheck", None)
        from pearnly_erp_portal.express import precheck
        self.erp = precheck
        self.cowork = cowork()
        self.row = {"name": "CO-1", "company_name": "นิภา", "tax_id": base.OWN, "branch": "00000"}
        patch = mock.patch.object(precheck.facts, "reported", lambda data: data or {})
        patch.start()
        self.addCleanup(patch.stop)

    def both(self, item, *, fields, direction="purchase", data=None, history=(), hint=""):
        """同一道题、同一份账套资料（``data``，同 CC 桌面版报上来的 config）→ (ERP 的预选, Cowork 的预选)。"""
        data = {"reported_accounts": CHART, **(data or {})}
        rows = list(item.get("options") or []) or [{"code": row["code"], "name": row["name"]} for row in CHART]
        side = "buyer" if direction == "sales" else "seller"
        body = {"direction": direction, "items": fields.get("items") or [],
                "party": {"name": fields.get(f"{side}_name"), "tax_id": fields.get(f"{side}_tax"),
                          "branch": fields.get(f"{side}_branch")}}
        with mock.patch.object(self.erp, "_account_history", lambda company, party: list(history)), \
                mock.patch.object(self.erp, "_hint", lambda: hint):
            erp = self.erp._preselect(copy.deepcopy(item), rows, data, self.row, body)
        mine = copy.deepcopy(item)
        if item["kind"] == "account" and item["subject"] != preselect.REVENUE_SUBJECT:
            # Cowork 推送服务给费用科目题带上的建议（`service._suggest`，同一个 `account_suggest`）
            mine["suggested"] = account_suggest.suggest(fields, accounts=data["reported_accounts"], history=history, hint=hint)
        groups = (data.get("reported_stock_acc_groups") or ()) if item["kind"] == "stock_group" else ()
        theirs = self.cowork.proposal(mine, fields=fields, direction=direction, accounts=data["reported_accounts"],
                                      groups=groups)
        return erp, theirs

    def cases(self):
        options = [{"code": "S1", "name": "ร้าน A", "branch": "00000"}, {"code": "S2", "name": "ร้าน A 2", "branch": "00002"},
                   {"code": "__new__"}]
        sales = {"direction": "sales", "buyer_name": "ลูกค้า", "buyer_tax": "", "buyer_branch": "", "items": []}
        return {
            "party": [dict(item={"kind": "party", "subject": f"purchase|{TAX}|00000|ร้าน a", "options": options},
                           fields=self.FIELDS),
                      dict(item={"kind": "party", "subject": f"purchase|{TAX}|00009|ร้าน a", "options": options[:1]},
                           fields={**self.FIELDS, "seller_branch": "00009"}),
                      dict(item={"kind": "party", "subject": f"purchase|{TAX}|00000|ร้าน a",
                                 "options": [{"code": "__new__"}]}, fields=self.FIELDS),
                      # 票上没税号、按名称相近问的（疑似重复）：两边都不推荐（12-05 真机 R9N-1205-07）
                      dict(item={"kind": "party", "subject": "purchase|name:ร้านa|00000|ร้านa",
                                 "options": [{"code": "S1", "name": "ร้าน a", "branch": "00000"}, {"code": "__new__"}]},
                           fields={**self.FIELDS, "seller_tax": ""})],
            "item": [dict(item={"kind": "item", "subject": f"{TAX}|ดีเซล"}, fields=self.FIELDS)],
            "account": [dict(item={"kind": "account", "subject": f"purchase|{TAX}", "current": ""}, fields=self.FIELDS),
                        dict(item={"kind": "account", "subject": f"purchase|{TAX}", "current": ""}, fields=self.FIELDS,
                             hint="ค่าเครื่องเขียน"),
                        dict(item={"kind": "account", "subject": f"purchase|{TAX}", "current": ""}, fields=self.FIELDS,
                             history=[{"code": "5330-01", "docs": 4, "last": "2026-11-01"}]),
                        # 按行问的费用科目题：带对方记过的整单科目（current）作预选（12-14）；不在科目表里的不预选、照建议
                        dict(item={"kind": "account", "subject": f"purchase|{TAX}|ค่าขนส่ง", "current": "5320-01"},
                             fields=self.FIELDS),
                        dict(item={"kind": "account", "subject": f"purchase|{TAX}|ค่าขนส่ง", "current": "9999"},
                             fields=self.FIELDS),
                        dict(item={"kind": "account", "subject": "revenue", "current": "4100-01"}, fields=sales,
                             direction="sales"),
                        dict(item={"kind": "account", "subject": "revenue", "current": "9999"}, fields=sales,
                             direction="sales")],
            "vat": [dict(item={"kind": "vat", "subject": f"purchase|{TAX}", "history": history}, fields=self.FIELDS)
                    for history in ("Y", "NY", "")],
            "service_vat": [dict(item={"kind": "service_vat", "subject": f"purchase|{TAX}", "history": "2"},
                                 fields=self.FIELDS),
                            dict(item={"kind": "service_vat", "subject": "sales|*|K1", "history": "12"}, fields=sales,
                                 direction="sales")],
            "receipt": [dict(item={"kind": "receipt", "subject": "promptpay", "label": "PromptPay"}, fields=sales,
                             direction="sales")],
            # 仓库：多仓两边都不推荐（用户 12-04「都不推荐默认仓」）；只有一个仓时就是它
            "location": [dict(item={"kind": "location", "subject": "*", "current": "01",
                                    "options": [{"code": "01", "name": "Main"}, {"code": "30", "name": "B"}]},
                              fields=self.FIELDS),
                         dict(item={"kind": "location", "subject": "*", "current": "01",
                                    "options": [{"code": "01", "name": "Main"}]}, fields=self.FIELDS)],
            "stock_group": [dict(item={"kind": "stock_group", "subject": "K1",
                                       "options": [{"code": row["acccod"]} for row in GROUPS]},
                                 fields=self.FIELDS, data={"reported_stock_acc_groups": GROUPS})],
        }

    def test_both_products_preselect_the_same_for_the_same_input(self):
        for kind, cases in self.cases().items():
            for case in cases:
                with self.subTest(kind=kind, subject=case["item"]["subject"], hint=case.get("hint"),
                                  history=case.get("history") or case["item"].get("history")):
                    erp, theirs = self.both(**case)
                    self.assertEqual(erp, theirs)

    def test_the_batch_fixes_pick_the_expected_values(self):
        """本批补的几题（核对表 #4 #7 #8 #11 #12、① ⑥）：两边相同之外，值本身也对。"""
        cases = self.cases()
        self.assertEqual(self.both(**cases["account"][5])[0], ("4100-01", card.RULE, preselect.NOTE_BOOK_SETTING))  # #4
        self.assertEqual(self.both(**cases["account"][6])[0], ("", "", ""))  # 默认收入科目不在科目表里不预选
        self.assertEqual(self.both(**cases["stock_group"][0])[0], ("AA", card.HISTORY, preselect.NOTE_MOST_USED))  # #7 平手取小
        self.assertEqual(self.both(**cases["location"][0])[0], ("", "", ""))  # #8 多仓不推荐（用户 12-04）
        self.assertEqual(self.both(**cases["location"][1])[0], ("01", card.RULE, ""))  # 只有一个仓
        self.assertEqual(self.both(**cases["service_vat"][0])[0], ("cash_basis", card.RULE, preselect.NOTE_BOOK_BASIS))  # #11
        self.assertEqual(self.both(**cases["service_vat"][1])[0], ("accrual", card.RULE, preselect.NOTE_BOOK_BASIS))  # #12
        self.assertEqual(self.both(**cases["account"][1])[0][0], "5330-01")  # ⑥ 会计说的类别排第一（ERP 也接）
        self.assertEqual(self.both(**cases["account"][2])[0], ("5330-01", card.SUGGESTED, preselect.NOTE_HISTORY))  # ① 历史
        self.assertEqual(self.both(**cases["account"][3])[0], ("5320-01", card.SUGGESTED, preselect.NOTE_HISTORY))  # 对方整单科目预选
        self.assertNotEqual(self.both(**cases["account"][4])[0][0], "9999")  # 不在科目表里不预选

    def test_every_kind_is_either_compared_or_listed_as_intentionally_one_sided(self):
        compared = set(self.cases())
        one_sided = {kind.split(":")[0] for kind in ERP_ONLY | COWORK_ONLY}
        self.assertEqual(preselect.KINDS - compared - one_sided, set())
        self.assertEqual(compared & (ERP_ONLY | COWORK_ONLY), set())


class LineParity(base.PushModule):
    """按行物料题（12-04 真机：运输费票卡上没有「只记账」）：ERP 收单的「ERP 物料」题（`operator.line_proposal`）与 Cowork 没声明过账
    类型的行的存货对照题（`decide.proposal`）同一个分派。两边「只记账 / 记费用」的编码不同（ERP ``@record``、Cowork ``__expense__``），
    比对时换成同一个记号。ERP 另有历史（这家这件以前记成什么）与识别出的服务行，Cowork 记过的是已定、不出题（有意不同）。"""
    CHART = CHART + [{"code": "5340-01", "name": "ค่าขนส่ง", "type": "5"}]

    def setUp(self):
        super().setUp()
        from pearnly_erp_portal.express import operator
        self.operator = operator
        self.cowork = cowork()

    def both(self, description, seller):
        erp = self.operator.line_proposal({"kind": "item", "subject": "erp-intake:LI-1:0", "label": description}, "purchase",
                                          {"supplier_name": seller}, self.CHART)
        theirs = self.cowork.proposal({"kind": "item", "subject": f"purchase|{TAX}|x", "label": description, "expense": True},
                                      fields={"seller_name": seller}, direction="purchase", accounts=self.CHART)
        same = lambda found: (("EXPENSE" if found[0] in (self.operator.RECORD_ONLY, "__expense__") else found[0]),) + found[1:]
        return same(erp), same(theirs)

    def test_the_line_recommendation_is_the_same_on_both_products(self):
        """12-16 用户「存货题不预选，必须点一次」：两个产品的按行物料题都不给预选（仍是同一个分派、同一结果）。"""
        for description, seller in (("ค่าขนส่งสินค้า", "บริษัท ก"), ("สินค้า X100", "ร้าน ข"), ("ดีเซล", "ปตท.")):
            with self.subTest(description=description):
                erp, theirs = self.both(description, seller)
                self.assertEqual(erp, theirs)
                self.assertEqual(erp, ("", "", ""))

    def test_line_history_keys_ignore_case_and_spacing(self):
        # 审查 12-04：与数据库比较一致的规整（大小写、空白不计），识别读出的品名与以前单上的写法差一点也认得出
        self.assertEqual(self.operator.line_key("  Paper   A4 "), self.operator.line_key("paper a4"))

    def test_the_seller_name_alone_does_not_turn_goods_into_expenses(self):
        """12-04 审查：卖方是加油站（名称命中燃油类），商品行不因卖方名推荐「只记账 / 记费用」；12-16 起存货题两边都不预选。"""
        erp, theirs = self.both("สินค้า X ขวด 1 ลิตร", "ปตท. สาขา 1")
        self.assertEqual(erp, theirs)
        self.assertEqual(erp[0], "")

    def test_the_line_rule_itself_still_orders_history_before_the_name(self):
        """按行推荐的规则函数（`preselect._line`）留作说明与将来用：历史 > 已对上的物料 > 品名配费用科目 > 新建。12-16 起不进分派。"""
        found = preselect._line({"kind": "item", "subject": "s", "label": "ค่าขนส่งสินค้า"},
                                {"line": "ค่าขนส่งสินค้า", "accounts": self.CHART, "expense": "@record",
                                 "line_history": {"kind": "goods", "product": "P-9"}})
        self.assertEqual(found, ("P-9", card.HISTORY, preselect.NOTE_HISTORY))
        self.assertEqual(preselect.propose({"kind": "item", "subject": "s", "label": "x"}, line="x", accounts=self.CHART,
                                           line_history={"kind": "goods", "product": "P-9"}), ("", "", ""))

    def test_payment_not_written_is_never_preselected_except_for_a_later_due_date(self):
        """付款同一个分派：票上没写就不预选，两个产品、采购与销售一样（用户 12-23「都不预选」，盖过 12-04 ERP 采购兜底「现金」、
        Cowork 按票种推荐）；票面到期日晚于单据日期的推荐赊。"""
        methods = mock.patch.object(self.operator, "_methods", lambda direction: ("cash", "transfer"))  # LINE 付款方式表（要 requests）
        methods.start()
        self.addCleanup(methods.stop)
        self.assertEqual(self.operator.payment_proposal("purchase", {"doc_date": "2026-10-02", "due_date": "2026-11-01"})[0],
                         "credit")
        # 复核卡上清空了到期日：识别抄下的那份不再当依据；人填的算
        for printed, want in (("", ""), ("2026-11-01", self.operator.UNPAID)):
            self.assertEqual(self.operator.payment_proposal("purchase", {"doc_date": "2026-10-02", "due_date": "2026-11-01" if not printed else None,
                                                                         "printed_due": printed})[0], want)
        self.assertEqual(self.operator.payment_proposal("purchase", {"doc_date": "2026-10-02"}), ("", "", ""))
        self.assertEqual(self.operator.payment_proposal("sales", {"doc_date": "2026-10-02"}), ("", "", ""))
        cowork_due = self.cowork.proposal({"kind": "payment", "subject": "s"}, fields={"date": "2026-10-02",
                                                                                       "due_date": "2026-11-01"}, direction="purchase")
        self.assertEqual(cowork_due, ("credit", card.RULE, preselect.NOTE_RULE))
        self.assertEqual(self.cowork.proposal({"kind": "payment", "subject": "s"}, fields={}, direction="purchase"), ("", "", ""))
        for kind in ("tax_invoice", "receipt", "simplified_tax_invoice"):
            for direction in ("purchase", "sales"):
                self.assertEqual(self.cowork.proposal({"kind": "payment", "subject": "s"}, fields={"document_type": kind, "date": "2026-10-02"},
                                                      direction=direction)[0], "" if kind == "tax_invoice" else "cash", (kind, direction))
        self.assertEqual(self.cowork.proposal({"kind": "payment", "subject": "s"}, fields={"document_type": "receipt", "date": "2026-10-02",
                                                                                           "due_date": "2026-11-01"}, direction="purchase"), ("", "", ""))
        for kind, want in (("receipt", "cash"), ("tax_invoice", "")):
            for direction in ("purchase", "sales"):
                self.assertEqual(self.operator.payment_proposal(direction, {"doc_date": "2026-10-02", "document_type": kind})[0], want)


class BatchRecommendation(unittest.TestCase):
    """LINE 按行追问「全部…」按钮的推荐（两产品同用 `preselect.common`，12-04）。"""

    def test_one_value_mixed_or_missing(self):
        self.assertEqual(preselect.common(["none", "none"]), "none")
        self.assertEqual(preselect.common(["none", "new"]), preselect.MIXED)
        self.assertEqual(preselect.common(["none", ""]), "")
        self.assertEqual(preselect.common([]), "")

    def test_both_line_flows_use_it(self):
        for path in ("apps/pearnly_erp_portal/pearnly_erp_portal/integrations/line_items.py",
                     "apps/pearnly_cowork/pearnly_cowork/line/items.py"):
            self.assertIn("preselect.common(", (ROOT / path).read_text(encoding="utf-8"), path)


class OnlyThroughTheDispatch(unittest.TestCase):
    """产品代码里预选只经 `preselect.propose`（Cowork 经它的薄适配 `decide.proposal`）。"""
    RULES = {"party", "most_used", "vat", "vat_from_history", "payment", "refund_account", "vat_registered",
             "receipt_account", "document_policy", "service_vat", "posting_kind", "revenue_account", "location"}
    FILES = ("apps/pearnly_erp_portal/pearnly_erp_portal/express/precheck.py",
             "apps/pearnly_cowork/pearnly_cowork/assistant/precheck_source.py",
             "apps/pearnly_cowork/pearnly_cowork/push/application/service.py",
             "apps/pearnly_cowork/pearnly_cowork/push/express/decide.py",
             "apps/pearnly_erp_portal/pearnly_erp_portal/express/operator.py")

    def test_products_call_no_single_preselect_rule_directly(self):
        for path in self.FILES:
            tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Attribute):
                    continue
                with self.subTest(path=path, name=node.attr):
                    self.assertNotEqual(node.attr, "most_used_group")
                    if isinstance(node.value, ast.Name) and node.value.id == "preselect":
                        self.assertNotIn(node.attr, self.RULES)


if __name__ == "__main__":
    unittest.main()
