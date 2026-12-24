"""识别「拿不准」标记的共用取法（`pearnly_core.tax_documents.unsure`；12-14 识别第三车）。

锁住：人改过 / 识别后补上的栏不再算；入口按自己的栏名对，没有对应格的栏不要；ERP 复核码里的「拿不准」是软标注（不换模型重读、
不多花钱）、本方税号不算；ERP 网页按方向对到表单格（销售单号没有格，买方税号 / 分店标在客户）；各入口都经这一个函数取，
不再各写一份。纯函数，直接载入真模块。
"""
import importlib.util
import re
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "apps/pearnly_core/pearnly_core"
ERP = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


for package in ("pearnly_core", "pearnly_core.tax_documents", "pearnly_core.express_rules", "pearnly_core.express_rules.push",
                "pearnly_erp_portal", "pearnly_erp_portal.recognition"):
    sys.modules.setdefault(package, types.ModuleType(package))
tax = sys.modules["pearnly_core.tax_documents"]
sys.modules["pearnly_core"].site_time = _load("pearnly_core.site_time", CORE / "site_time/__init__.py")
tax.amounts = _load("pearnly_core.tax_documents.amounts", CORE / "tax_documents/amounts.py")
tax.codes = _load("pearnly_core.tax_documents.codes", CORE / "tax_documents/codes.py")
tax.rules = _load("pearnly_core.tax_documents.rules", CORE / "tax_documents/rules.py")
tax.ledger_guard = _load("pearnly_core.tax_documents.ledger_guard", CORE / "tax_documents/ledger_guard.py")
unsure = tax.unsure = _load("pearnly_core.tax_documents.unsure", CORE / "tax_documents/unsure.py")
tax.payment_terms = _load("pearnly_core.tax_documents.payment_terms", CORE / "tax_documents/payment_terms.py")
sys.modules["pearnly_core.express_rules.push"].credit_days = _load("pearnly_core.express_rules.push.credit_days", CORE / "express_rules/push/credit_days.py")
checks = _load("pearnly_erp_portal.recognition.checks", ERP / "recognition/checks.py")

READ = {"invoice_number": "IV-0012", "date": "2026-11-03", "seller_tax": "0105561077332", "buyer_tax": "0105561077333",
        "total": "107.00"}


class StillTests(unittest.TestCase):
    def test_all_when_nothing_to_compare(self):
        self.assertEqual(unsure.still(READ), READ)

    def test_changed_field_drops_out(self):
        now = {"invoice_number": "IV-0013", "date": "2026-11-03"}
        self.assertNotIn("invoice_number", unsure.still(READ, now))
        self.assertIn("date", unsure.still(READ, now))

    def test_names_map_and_drop_fields_without_a_cell(self):
        self.assertEqual(unsure.still(READ, names={"invoice_number": "doc_no"}), {"doc_no": "IV-0012"})

    def test_skip(self):
        self.assertNotIn("buyer_tax", unsure.still(READ, skip=(unsure.own_tax("seller"),)))
        self.assertEqual(unsure.own_tax("buyer"), "seller_tax")

    def test_not_a_mapping(self):
        self.assertEqual(unsure.still(None), {})
        self.assertEqual(unsure.still("x"), {})

    def test_card_rows_only_lists_the_other_party(self):
        self.assertEqual(unsure.card_rows(READ, "seller"), frozenset({"doc_no", "date", "party_tax", "total"}))
        self.assertEqual(unsure.card_rows(READ, "buyer"), frozenset({"doc_no", "date", "party_tax", "total"}))
        self.assertEqual(unsure.card_rows({"buyer_tax": "1"}, "seller"), frozenset())


class ErpTests(unittest.TestCase):
    def test_code_is_soft_so_no_reread(self):
        self.assertIn(unsure.CODE, checks.SOFT)
        self.assertEqual(checks.reread([unsure.CODE]), [])
        self.assertEqual(checks.hard([unsure.CODE]), [])

    def test_own_tax_alone_is_no_code(self):
        self.assertEqual(checks.unsure_codes({"unsettled": {"buyer_tax": "1"}}, "seller"), [])
        self.assertEqual(checks.unsure_codes({"unsettled": {"seller_tax": "1"}}, "seller"), [unsure.CODE])
        self.assertEqual(checks.unsure_codes({}, "buyer"), [])

    def test_web_fields_by_direction(self):
        result = {"unsettled": READ}
        self.assertEqual(checks.unsure_fields("purchase", result),
                         ["doc_date", "doc_no", "printed_total", "supplier_tax_id"])
        self.assertEqual(checks.unsure_fields("sales", {"unsettled": {**READ, "buyer_branch": "00000"}}),
                         ["customer", "doc_date", "entry_choice", "printed_total"])
        self.assertEqual(checks.unsure_fields("sales", {}), [])


class OneWayTests(unittest.TestCase):
    """各入口都经共用函数取，不再各自比对一份。"""

    def test_every_entry_uses_the_shared_function(self):
        uses = {
            "apps/pearnly_cowork/pearnly_cowork/history/review.py": "unsure.still(",
            "apps/pearnly_core/pearnly_core/write_precheck/review.py": "unsure.still(",
            "apps/pearnly_cowork/pearnly_cowork/line/cards.py": "unsure.card_rows(",
            "apps/pearnly_erp_portal/pearnly_erp_portal/integrations/line_cards.py": "unsure.card_rows(",
            "apps/pearnly_erp_portal/pearnly_erp_portal/recognition/checks.py": "unsure.still(",
            "apps/pearnly_erp_portal/pearnly_erp_portal/recognition/background.py": "checks.unsure_fields(",
            "apps/pearnly_erp_portal/pearnly_erp_portal/integrations/intake.py": "checks.unsure_fields(",
            "apps/pearnly_erp_portal/pearnly_erp_portal/purchasing/recognition.py": "checks.unsure_codes(",
            "apps/pearnly_erp_portal/pearnly_erp_portal/sales/recognition.py": "checks.unsure_codes(",
        }
        for path, call in uses.items():
            self.assertIn(call, (ROOT / path).read_text(encoding="utf-8"), path)

    def test_erp_page_has_no_own_field_map(self):
        source = (ERP / "public/desk/transactions.js").read_text(encoding="utf-8")
        self.assertNotIn("UNSETTLED_FIELDS", source)
        self.assertIn("values?.unsure_fields", source)
        for form in ("purchase-form.js", "sales-form.js"):
            source = (ERP / "public/desk" / form).read_text(encoding="utf-8")
            self.assertTrue(re.search(r"p\.trade\.mark_unsettled\(form, result\)", source), form)  # 网页上传识别
            self.assertIn("if (state.intake) p.trade.mark_unsettled(form, doc);", source)  # LINE / CC 收的票在网页打开


if __name__ == "__main__":
    unittest.main()
