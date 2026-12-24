"""识别后规整（`pearnly_core.tax_documents.printed_parties`，2026-12-14）：本方名称、分店号、全空明细行。
每条规则：成功、不触发、边界；再核 ERP 的 Claude 路线、推送明细闸、复核提示都认同一个判定。所有值都是占位值。"""
import sys
import types
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for app in ("pearnly_core", "pearnly_erp_portal"):
    sys.path.insert(0, str(ROOT / "apps" / app))

from pearnly_core.tax_documents import printed_parties as pp  # noqa: E402

OWN = "0105500000001"
OTHER = "0105500000002"
OWN_NAME = "บริษัท ตัวอย่าง จำกัด"


def doc(**fields):
    base = {"seller_name": "บริษัท ตัวอย่าง จำกัด (สะกดอีกแบบ)", "seller_tax": OWN, "seller_branch": "00001",
            "buyer_name": "บมจ.ลูกค้า ตัวอย่าง (สำนักงานใหญ่)", "buyer_tax": OTHER, "buyer_branch": "00000",
            "notes": "Customer Code 0001", "subtotal": "100.00", "vat": "7.00", "total": "107.00",
            "lines": [{"description": "สินค้า ก", "qty": "10.00", "unit_price": "10.00", "amount": "100.00"}]}
    return base | fields


class OwnName(unittest.TestCase):
    def test_sales_seller_takes_the_master_name(self):
        out = pp.settle(doc(), OWN, OWN_NAME)
        self.assertEqual(out["seller_name"], OWN_NAME)
        self.assertEqual(out["buyer_name"], doc()["buyer_name"])  # 对方不动

    def test_purchase_buyer_takes_the_master_name(self):
        out = pp.settle(doc(seller_tax=OTHER, seller_name="ร้าน ผู้ขาย", buyer_tax=OWN, buyer_name="ตัวอย่าง"), OWN, OWN_NAME)
        self.assertEqual((out["buyer_name"], out["seller_name"]), (OWN_NAME, "ร้าน ผู้ขาย"))

    def test_tax_mismatch_or_missing_leaves_names(self):
        printed = doc()["seller_name"]
        self.assertEqual(pp.settle(doc(), OTHER[:-1] + "9", OWN_NAME)["seller_name"], printed)  # 税号不一致
        self.assertEqual(pp.settle(doc(seller_tax=None), OWN, OWN_NAME)["seller_name"], printed)  # 读不到
        self.assertEqual(pp.settle(doc(), OWN, "")["seller_name"], printed)  # 没有主档名称
        self.assertEqual(pp.settle(doc(), "0" * 13, OWN_NAME)["seller_name"], printed)  # 全 0 不算本公司

    def test_the_input_is_not_changed(self):
        original = doc()
        pp.settle(original, OWN, OWN_NAME)
        self.assertEqual(original, doc())


class Branch(unittest.TestCase):
    def test_numbers(self):
        self.assertEqual([pp.branch_number(v) for v in ("1", "สาขาที่ 18", "00002", "สำนักงานใหญ่", "Head Office", None, "",
                                                         "สาขา-ตัวอย่าง", "123456")],
                         ["00001", "00018", "00002", "00000", "00000", "", "", "", ""])

    def test_same_rule_as_the_push(self):
        from pearnly_core.express_rules.push.field_clean import clean_branch_no
        for value in ("1", "สาขาที่ 18", "สำนักงานใหญ่", "hq", "本社", "สาขา-ตัวอย่าง", "", None, "1234567"):
            self.assertEqual(clean_branch_no(value), pp.branch_number(value))

    def test_head_office_name_with_a_branch_word_after_the_tax_id(self):
        """自相矛盾的印法（12-14 线上）：名称后写「(สำนักงานใหญ่)」，税号后又印「สาขา-…」文字、没有分店号。
        口径：没有数字分店号就不是可识别的分店（泰国税票分店须印 5 位分店号），名称明写总公司 → 00000；原文另存、不进备注。"""
        out = pp.settle(doc(buyer_branch="สาขา-ตัวอย่าง"), OWN, OWN_NAME)
        self.assertEqual(out["buyer_branch"], "00000")
        self.assertEqual(out["buyer_branch_text"], "สาขา-ตัวอย่าง")
        self.assertEqual(out["notes"], "Customer Code 0001")
        # 同一张票读成 00000 的那几批：结果一样
        self.assertEqual(pp.settle(doc(), OWN, OWN_NAME)["buyer_branch"], "00000")

    def test_text_without_head_office_name_stays_blank(self):
        out = pp.settle(doc(buyer_branch="สาขา-ตัวอย่าง", buyer_name="บริษัท ลูกค้า จำกัด", notes=None), OWN, OWN_NAME)
        self.assertIsNone(out["buyer_branch"])  # 定不了：留空，不猜
        self.assertEqual(out["buyer_branch_text"], "สาขา-ตัวอย่าง")
        self.assertIsNone(out["notes"])

    def test_printed_branch_text_is_kept_as_printed(self):
        """分店原文给对方档区分同税号多档：原样保留（只去首尾空白），号码照样归一；识别已给原文时不覆盖。"""
        out = pp.settle(doc(buyer_branch=" สาขาที่ 00018 ", seller_branch="สำนักงานใหญ่"), OWN, OWN_NAME)
        self.assertEqual((out["buyer_branch"], out["buyer_branch_text"]), ("00018", "สาขาที่ 00018"))
        self.assertEqual((out["seller_branch"], out["seller_branch_text"]), ("00000", "สำนักงานใหญ่"))
        given = pp.settle(doc(buyer_branch="00018", buyer_branch_text="สาขาที่ 18 (ตัวอย่าง)"), OWN, OWN_NAME)
        self.assertEqual(given["buyer_branch_text"], "สาขาที่ 18 (ตัวอย่าง)")
        self.assertEqual(pp.settle(doc(buyer_branch=None), OWN, OWN_NAME)["buyer_branch_text"], "")

    def test_printed_number_wins_over_the_name(self):
        out = pp.settle(doc(buyer_branch="สาขาที่ 3"), OWN, OWN_NAME)
        self.assertEqual(out["buyer_branch"], "00003")

    def test_untouched_when_nothing_to_settle(self):
        out = pp.settle(doc(buyer_name="บริษัท ลูกค้า จำกัด", buyer_branch=None), OWN, OWN_NAME)
        self.assertIsNone(out["buyer_branch"])
        self.assertEqual(out["notes"], "Customer Code 0001")
        # 名称里的「HQ」不算总公司（普通商号里会有）
        self.assertIsNone(pp.settle(doc(buyer_name="HQ Supplies", buyer_branch=None))["buyer_branch"])

    def test_both_sides_use_the_same_rule(self):
        out = pp.settle(doc(seller_branch="สำนักงานใหญ่", seller_name="ร้าน ผู้ขาย (สำนักงานใหญ่)", seller_tax=OTHER,
                            buyer_tax=OWN), OWN, OWN_NAME)
        self.assertEqual(out["seller_branch"], "00000")
        out = pp.settle(doc(seller_branch="สาขา-อื่น", seller_name="ร้าน ผู้ขาย (สำนักงานใหญ่)", seller_tax=OTHER), "", "")
        self.assertEqual(out["seller_branch"], "00000")


class BlankLines(unittest.TestCase):
    BLANK = {"description": None, "qty": "0.00", "unit_price": None, "amount": None, "code": "0"}

    def test_blank_line_is_dropped(self):
        out = pp.settle(doc(lines=doc()["lines"] + [self.BLANK]))
        self.assertEqual(len(out["lines"]), 1)
        # 12-14 实测读法：空行的折扣率写成「0.00%」、品码 0，其余为空
        printed = {"description": None, "code": "0", "barcode": None, "item_type": None, "qty": "0.00", "unit": None,
                   "unit_price": None, "discount": None, "discount_percent": "0.00%", "amount": None, "vat_rate": None}
        self.assertTrue(pp.blank_line(printed))
        self.assertTrue(pp.blank_line({"name": "", "qty": "0", "price": "฿0.00", "subtotal": " 0 "}))
        self.assertFalse(pp.blank_line(dict(printed, discount_percent="5%")))
        self.assertTrue(pp.blank_line({"name": "", "qty": "0", "price": "", "subtotal": ""}))

    def test_gift_and_incomplete_lines_are_kept(self):
        gift = {"description": "ของแถม", "qty": "1", "unit_price": "0", "amount": "0"}
        no_name = {"description": None, "qty": "1", "unit_price": "5.00", "amount": "5.00"}
        coded = {"description": None, "qty": "0", "amount": None, "code": "A12"}
        for line in (gift, no_name, coded):
            self.assertFalse(pp.blank_line(line))
        self.assertEqual(len(pp.settle(doc(lines=[gift, no_name, coded]))["lines"]), 3)

    def test_odd_values_are_not_blank(self):
        self.assertFalse(pp.blank_line({"description": None, "qty": "abc"}))
        self.assertFalse(pp.blank_line("text"))
        self.assertEqual(pp.without_blank_lines(None), None)


class SameJudgementEverywhere(unittest.TestCase):
    """推送的明细闸、复核提示认同一个全空行判定；去掉后剩下的行照旧对税前额。"""
    ROW = {"name": "สินค้า ก", "qty": "10.00", "price": "10.00", "subtotal": "100.00"}
    BLANK = {"name": "", "qty": "0.00", "price": "", "subtotal": ""}

    def fields(self, items, subtotal="100.00"):
        return {"items": items, "subtotal": subtotal, "vat": "7.00", "total_amount": "107.00"}

    def test_push_gate(self):
        from pearnly_core.express_rules.push import common
        out = common.extract_line_items(self.fields([self.ROW, self.BLANK]), Decimal("100.00"))
        self.assertEqual((out["status"], len(out["items"])), (common.ITEMS_OK, 1))
        # 去掉后对不上照旧转人工
        out = common.extract_line_items(self.fields([self.ROW, self.BLANK]), Decimal("150.00"))
        self.assertEqual(out["status"], common.ITEMS_MISMATCH)
        # 只有全空行 = 没读到明细（表头模式），不是不完整
        self.assertEqual(common.extract_line_items(self.fields([self.BLANK]), Decimal("100.00"))["status"], common.ITEMS_EMPTY)
        # 真缺品名的行照旧不完整
        missing = {"name": "", "qty": "1", "price": "5", "subtotal": "5"}
        self.assertEqual(common.extract_line_items(self.fields([self.ROW, missing]), Decimal("105.00"))["status"],
                         common.ITEMS_INCOMPLETE)

    def test_push_keeps_original_row_numbers(self):
        from pearnly_core.express_rules.push import common
        seen = []
        common.extract_line_items(self.fields([self.BLANK, self.ROW]), Decimal("100.00"),
                                  item_mode=lambda idx, item: seen.append(idx) or common.ITEM_MODE_NONSTOCK)
        self.assertEqual(seen, [1])

    def test_push_entry_sees_the_same_rows(self):
        """旧记录：复核页逐行声明了过账类型，原件自带的全空行没有声明。推送入口先去掉全空行，不因它停在「要声明过账类型」。"""
        from pearnly_core.express_rules.contracts.push import item_posting_kinds
        fields = self.fields([dict(self.ROW, posting_kind="service"), self.BLANK])
        self.assertEqual(item_posting_kinds(fields["items"]), [])  # 不去掉：判声明不全
        cleaned = pp.fields_without_blank_lines(fields)
        self.assertEqual(item_posting_kinds(cleaned["items"]), ["service"])
        plain = self.fields([self.ROW])
        self.assertIs(pp.fields_without_blank_lines(plain), plain)  # 没有全空行原样回
        for path in ("express_rules/push/mapper.py", "express_rules/push/sales_mapper.py", "express_rules/push/choices.py"):
            source = (ROOT / "apps/pearnly_core/pearnly_core" / path).read_text(encoding="utf-8")
            self.assertIn("fields_without_blank_lines(fields", source, path)

    def test_review_hint(self):
        from pearnly_core.express_rules.contracts.line_items import review_status
        self.assertIsNone(review_status(self.fields([self.ROW, self.BLANK])))
        self.assertEqual(review_status(self.fields([self.ROW, self.BLANK], subtotal="150.00")), "mismatch")
        self.assertEqual(review_status(self.fields([self.ROW, {"name": "", "qty": "1", "price": "5", "subtotal": "5"}])),
                         "incomplete")


class ErpRoute(unittest.TestCase):
    def setUp(self):
        sys.modules.setdefault("frappe", types.ModuleType("frappe"))
        from pearnly_erp_portal.recognition import claude as erp_claude
        self.erp = erp_claude

    def test_purchase(self):
        read = {"doc_kind": "tax_invoice"}
        printed = doc(seller_tax=OTHER, seller_name="ร้าน ผู้ขาย (สำนักงานใหญ่)", seller_branch="สาขา-ตัวอย่าง", buyer_tax=OWN,
                      buyer_name="ตัวอย่าง", lines=doc()["lines"] + [BlankLines.BLANK])
        raw = self.erp.to_raw(read, printed, "purchase", OWN, OWN_NAME)
        self.assertEqual((raw["buyer_name"], raw["supplier_branch_type"], len(raw["lines"])), (OWN_NAME, "head_office", 1))
        # 没有本公司名称：照旧用读到的
        self.assertEqual(self.erp.to_raw(read, printed, "purchase", OWN)["buyer_name"], "ตัวอย่าง")
        # 规整在前、票面对方记号在后（第三车 × 同税号多档合并，12-15）：分店栏印的原文经规整存进分店原文，记号照它带
        self.assertEqual(raw["party_marks"], {"branch_text": "สาขา-ตัวอย่าง"})

    def test_sales(self):
        raw = self.erp.to_raw({"doc_kind": "tax_invoice"}, doc(buyer_branch="สาขา-ตัวอย่าง"), "sales")
        self.assertEqual(raw["buyer_branch"], "00000")
        self.assertEqual(raw["party_marks"], {"branch_text": "สาขา-ตัวอย่าง"})


BOOK = "0105546015062"  # 账套上报的（校验位对的）


class CoworkOwnCompany(unittest.TestCase):
    """Cowork 的「本公司」按这次业务所属的公司（`access.own_company`，12-14）：识别、推送准备与派发核对、CC 对话判方向共用。
    事务所型租户（工作空间税号空或是事务所的）下，客户公司的采购票、销售票照 12-03 的口径判。"""
    FIRM = "0105500000009"

    def setUp(self):
        from unittest import mock
        frappe = types.ModuleType("frappe")
        frappe.local = types.SimpleNamespace(site="tenant.example.test")
        self.workspace = {"tax_id": self.FIRM, "display_name": "สำนักงานบัญชี ตัวอย่าง"}
        frappe.db = types.SimpleNamespace(get_value=lambda doctype, name, fields: (self.workspace["tax_id"],
                                                                                   self.workspace["display_name"]))
        frappe.get_hooks = lambda name: {"cowork_own_company": ["companies.own_identity"], "cowork_reported_tax": ["companies.reported_tax"]}.get(name, [])
        self.reported, self.asked = [], []

        def own_identity(*, company="", connection="", account_set=""):  # 同 `companies.tasks.own_identity`
            name = company if company in self.companies else ""
            if not name and connection and account_set:
                name = self.owner.get((connection, account_set), "")
            if not name:
                return None
            row = self.companies[name]
            return row["tax_id"], row["legal_name"] or row["title"], name
        frappe.get_attr = lambda path: own_identity if path.endswith("own_identity") else \
            lambda **given: self.asked.append(given) or self.reported
        self.owner = {("CONN-1", "set-a"): "C1"}
        self.companies = {"C1": {"tax_id": OWN, "legal_name": OWN_NAME, "title": "ตัวอย่าง"},
                          "C2": {"tax_id": OTHER, "legal_name": "", "title": "ร้าน ลูกค้า"}}
        self.enterContext(mock.patch.dict(sys.modules, {"frappe": frappe}))
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "own_company_under_test", ROOT / "apps/pearnly_cowork/pearnly_cowork/access/own_company.py")
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)

    def of(self, **given):
        return self.module.of("W", **({"connection": "CONN-1", "account_set": "set-a"} | given))

    def test_the_company_of_the_chosen_account_set(self):
        self.assertEqual(self.of(), (OWN, OWN_NAME))
        for firm_tax in ("", self.FIRM):  # 事务所型：工作空间税号空或是事务所的，都不顶替客户公司
            self.workspace["tax_id"] = firm_tax
            self.assertEqual(self.of()[0], OWN)

    def test_the_given_company_wins(self):
        """CC 对话所在的公司、文件夹 / 定时任务规则记的公司（跟随公司当年账套、没写账套号的也有）：没选账套也按它。"""
        self.assertEqual(self.of(company="C2", account_set=""), (OTHER, "ร้าน ลูกค้า"))
        self.assertEqual(self.of(company="C2"), (OTHER, "ร้าน ลูกค้า"))  # 选择器 / 上下文给的公司是权威输入

    def test_resolve_names_the_company_for_the_frozen_push(self):
        """推送准备冻结公司编号，派发核对按编号直接读主档（不读账套目录）；归不到公司的编号为空、按工作空间。"""
        self.assertEqual(self.module.resolve("W", connection="CONN-1", account_set="set-a"), (OWN, OWN_NAME, "C1"))
        self.assertEqual(self.module.resolve("W", company="C1"), (OWN, OWN_NAME, "C1"))
        self.assertEqual(self.module.resolve("W", connection="CONN-1", account_set="set-x")[2], "")

    def test_company_without_tax_is_not_replaced_by_the_firm(self):
        self.companies["C1"] = {"tax_id": "", "legal_name": "", "title": "ร้าน ตัวอย่าง"}
        self.assertEqual(self.of(), ("", "ร้าน ตัวอย่าง"))

    def reading(self, **given):
        return self.module.for_reading("W", **({"connection": "CONN-1", "account_set": "set-a"} | given))

    def test_reading_uses_the_tax_id_the_account_set_reports_when_the_company_has_none(self):
        """12-24：识别时公司档没填税号就用账套上报的；填了的以公司档为准，不去问账套；推送、派发核对的本方税号不变。"""
        self.reported = [BOOK]
        self.assertEqual((self.reading(), self.asked), ((OWN, OWN_NAME), []))
        self.companies["C1"]["tax_id"] = ""
        self.assertEqual(self.reading(), (BOOK, OWN_NAME))
        self.assertEqual(self.asked[-1]["company"], "C1")
        self.assertEqual(self.of()[0], "")
        for nothing in ([], [""], [BOOK, "0105527028626"], ["1234567890123"], ["0" * 13]):  # 没报、几本报得不一样、校验位不对：照没有税号
            self.reported = nothing
            self.assertEqual(self.reading(), ("", OWN_NAME), nothing)

    def test_reading_a_set_no_company_owns_prefers_the_set_over_the_firm(self):
        self.reported = [BOOK]
        self.assertEqual(self.reading(account_set="set-x"), (BOOK, ""))  # 事务所的名称也不用
        self.reported = []
        self.assertEqual(self.reading(account_set="set-x"), (self.FIRM, "สำนักงานบัญชี ตัวอย่าง"))
        self.assertEqual(self.reading(account_set=""), (self.FIRM, "สำนักงานบัญชี ตัวอย่าง"))

    def test_erp_reads_the_same_way(self):
        import importlib.util
        frappe = sys.modules["frappe"]
        row = {"tax_id": "", "company_name": "ร้าน", "mrerp_enabled": 1, "mrerp_connection": "M1", "mrerp_account_set": "7:1"}
        frappe.db = types.SimpleNamespace(get_value=lambda *a, **k: dict(row))
        catalog = types.ModuleType("pearnly_erp_portal.mrerp.catalog")
        catalog.reported_tax = lambda connection, key: self.asked.append((connection, key)) or [BOOK]
        package = types.ModuleType("pearnly_erp_portal.mrerp")
        package.catalog, package.__path__ = catalog, []
        spec = importlib.util.spec_from_file_location("erp_own", ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/recognition/own_company.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        from unittest import mock
        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.mrerp": package, "pearnly_erp_portal.mrerp.catalog": catalog}):
            self.assertEqual((module.of("CO"), self.asked), ((BOOK, "ร้าน"), [("M1", "7:1")]))
            row["tax_id"] = f"{OWN[:1]}-{OWN[1:]}"
            self.assertEqual((module.of("CO")[0], len(self.asked)), (OWN, 1))  # 公司档有就用它，不看账套
            row.update(tax_id="", mrerp_enabled=0)
            self.assertEqual((module.of("CO")[0], module.of("")), ("", ("", "")))

    def test_no_company_clue_falls_back_to_the_workspace(self):
        """只有真的没有任何公司线索（LINE「仅识别」且没选目标）才用工作空间。"""
        self.assertEqual(self.of(account_set=""), (self.FIRM, "สำนักงานบัญชี ตัวอย่าง"))
        self.assertEqual(self.of(account_set="set-x"), (self.FIRM, "สำนักงานบัญชี ตัวอย่าง"))
        self.workspace["display_name"] = "tenant.example.test"  # 没起名的默认站点名不当公司名
        self.assertEqual(self.of(connection="")[1], "")
        self.assertEqual(self.module.of(""), ("", ""))

    def test_every_caller_uses_the_shared_source(self):
        hooks = (ROOT / "apps/pearnly_cowork/pearnly_cowork/hooks.py").read_text(encoding="utf-8")
        self.assertIn('cowork_own_company = ["pearnly_cowork.companies.tasks.own_identity"]', hooks)
        app = ROOT / "apps/pearnly_cowork/pearnly_cowork"
        tasks = (app / "companies/tasks.py").read_text(encoding="utf-8")
        self.assertIn('def own_identity(*, company="", connection="", account_set="")', tasks)
        for path, needle in (("ocr/execution/workflow.py", "own_company.for_reading(doc.workspace, company="),
                             ("push/application/service.py", "own_company.resolve(doc.workspace, connection=connection"),
                             ("push/application/service.py", '"own_company": own_company_name'),
                             ("push/native/service.py", "own_company.tax(context.workspace, company=target['own_company'])"),
                             ("assistant/tools.py", "own_company.tax(key[0], connection=key[1]"),
                             ("assistant/tools.py", "own_company.tax(workspace, connection=connection"),
                             ("assistant/tools.py", 'choices["company"] = filed'),
                             ("assistant/tools.py", "projects.of_session(session)[0]"),
                             ("assistant/operator_source.py", "account_set_key=account_set or None, company=company)"),
                             ("folder_intake/pump.py", 'company=rule.get("company") or None)')):
            self.assertIn(needle, (app / path).read_text(encoding="utf-8"), path)
        for path in ("push/application/service.py", "push/native/service.py", "assistant/tools.py"):
            self.assertNotIn('get_value("Cowork Workspace", doc.workspace, "tax_id") or ""',
                             (app / path).read_text(encoding="utf-8"), path)
        self.assertIn('cowork_reported_tax = ["pearnly_cowork.companies.tasks.reported_tax"]', hooks)
        for side in ("sales", "purchasing"):
            source = (ROOT / f"apps/pearnly_erp_portal/pearnly_erp_portal/{side}/recognition.py").read_text(encoding="utf-8")
            self.assertIn("own_tax, own_name = own_company.of(company)", source)
            self.assertNotIn('get_value("ERP Company", company', source)
        sales = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/sales/recognition.py").read_text(encoding="utf-8")
        self.assertIn("own_tax=own_tax or None, own_name=own_name or None", sales)

    def test_push_direction_for_a_client_company(self):
        """推送准备判方向：事务所工作空间下，客户公司开出的销售票按卖方 = 本公司判销项，收到的采购票判进项。"""
        from pearnly_core.express_rules.contracts.push import resolve_account_direction
        own_tax = self.of()[0]
        sale = {"fields": {"seller_tax": OWN, "buyer_tax": OTHER}}
        purchase = {"fields": {"seller_tax": OTHER, "buyer_tax": OWN}}
        self.assertEqual(resolve_account_direction(sale, {}, own_tax_id=own_tax, account_tax_id=""), "sales")
        self.assertEqual(resolve_account_direction(purchase, {}, own_tax_id=own_tax, account_tax_id=""), "purchase")
        self.assertIsNone(resolve_account_direction(sale, {}, own_tax_id=self.FIRM, account_tax_id="") or None)  # 改前判不出

    def test_client_company_purchase_and_sales(self):
        """客户公司采购：票面买方栏没读出税号、本公司税号印在别处 → 补成本公司、判完整税票；销售：卖方即本公司，名称用主档。"""
        from pearnly_core.tax_documents import claude_kinds, codes
        own_tax, own_name = self.of()
        slip = {"seller_tax": OTHER, "seller_name": "ปั๊ม ตัวอย่าง", "notes": f"เลขผู้เสียภาษีผู้ซื้อ {OWN}", "vat": "7.00",
                "total": "107.00", "lines": []}
        self.assertEqual(claude_kinds.document_type("fuel_receipt", slip, own_tax), codes.TAX_INVOICE)
        self.assertEqual(claude_kinds.document_type("fuel_receipt", slip, self.FIRM), codes.SIMPLIFIED_TAX_INVOICE)  # 改前
        sale = pp.settle(doc(seller_name="ตัวอย่าง สะกดอีกแบบ"), own_tax, own_name)
        self.assertEqual(sale["seller_name"], OWN_NAME)



class BranchName(unittest.TestCase):
    """分店原文里的名称部分（ERP 采购单「分支机构名称」，主会话 12-14 定）：去掉分店字样与打头的号码，地名里的数字留着。"""

    def test_wordings(self):
        cases = {"02161 คลองสาม(ธัญบุรี)": "คลองสาม(ธัญบุรี)", "สาขา-ซอยประชุม": "ซอยประชุม", "สาขา 001": "", "สำนักงานใหญ่": "",
                 "สาขาที่ 00018": "", "Branch 2 Rama 9": "Rama 9", "สาขา-พระราม 2": "พระราม 2", "": "", None: ""}
        for text, name in cases.items():
            self.assertEqual(pp.branch_name(text), name, text)


if __name__ == "__main__":
    unittest.main()
