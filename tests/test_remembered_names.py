"""「记住的选择」清单不出内部名（D-76，12-24）：每一类都有四语标题、对象写得成人话、固定选项用出题时的说法。

ERP、Cowork 的 CC 公司栏同一份写法（`write_precheck.remembered`）。新加一类要人答的题而没登记标题或写法，这里就不过。不连库。
"""
import ast
import csv
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

from pearnly_core.express_rules.contracts import pos  # noqa: E402
from pearnly_core.express_rules.push import book_questions, choices as rules, new_item_negallow, pay_method  # noqa: E402
from pearnly_core.mrerp import masters, menus  # noqa: E402
from pearnly_core.write_precheck import contracts, remembered  # noqa: E402

LANGS = ("en", "zh", "th", "ja")
TAX = "0105556912345"
BOOK = r"s:\69exp\abc"
PARTY = rules.supplier_subject("purchase", TAX, "ACME")
UNNAMED = rules.supplier_subject("sales", "", "ร้าน ก")
ITEM = rules.item_subject("purchase", TAX, "ACME", "Paper A4")
# 每一类真实的归类键（能用写账规则自己的函数造的都用它造）→ 清单上该写成什么
SUBJECTS = {
    "party": {rules.party_subject("purchase", TAX, "00012", "ACME"): "acme · 00012", rules.party_subject("sales", TAX, "", "ACME"): "acme",
              f"sales|{rules.WALK_IN}|{BOOK}": "เงินสด · ABC 69"},
    "item": {ITEM: "papera4", rules.service_item_subject(ITEM): "papera4", "stock|PRD-1": "Printer paper"},
    "negallow": {ITEM: "papera4"}, "location": {ITEM: "papera4", rules.LOCATION_DEFAULT: ""},
    "account": {PARTY: "ACME Co.", ITEM: "ACME Co. · papera4", UNNAMED: "ร้านก", rules.REVENUE_SUBJECT: "",
                contracts.STOCK_ACCOUNT_PREFIX + "OU": "OU"},
    "payment": {PARTY: "ACME Co.", UNNAMED: "ร้านก"}, "vat": {PARTY: "ACME Co."}, "group": {f"purchase|{TAX}|00000": "ACME Co."},
    "intake_payment": {"erp-intake-pay:" + PARTY: "ACME Co.", "erp-intake-pay:sales|name:Shop A": "Shop A"},
    "department": {"*": ""},
    "receipt": {pos.method_subject("QR Code"): pos.norm_label("QR Code")},
    "service_vat": {rules.service_vat_subject("purchase", TAX, "ACME", BOOK): "ACME Co. · ABC 69",
                    rules.sales_service_vat_subject(BOOK): "guide.option.direction.sales · ABC 69",
                    rules.sales_service_vat_subject(): "guide.option.direction.sales"},
    "unit": {ITEM: "papera4", "own|unit|PRD-1|กล่อง": "Printer paper · กล่อง", "stock|PRD-1": "Printer paper",
             BOOK + "|" + book_questions.unit_subject("purchase", {"key": "P-01", "name": "", "unit": "box"}): "P-01 · box",
             book_questions.unit_subject("sales", {"key": "P-01", "name": "", "unit": "box"}): "P-01 · box"},
    "account_set": {"year:2026-01-01": "2026"}, "stock_group": {BOOK: "ABC 69"},
    "operator_form": {BOOK + "|HP": "ABC 69 · HP", "RR": "RR"}, "operator_dialog": {"0123456789abcdef": ""},
    "stock_book": {"stock_book:damage": "stock.purpose.damage", "stock_book:receipt": "nav.stockIn"},
    "exempt_mode": {"company": ""}, "vat_registered": {"company": ""}, "refund": {pos.REFUND_SUBJECT: ""},
    "cash_account": {book_questions.CASH_SUBJECT: ""},
    "pay_method": {pay_method.subject("purchase", "transfer", BOOK): "guide.option.direction.purchase · Transfer · ABC 69",
                   pay_method.subject("sales", "promptpay"): "guide.option.direction.sales · PromptPay"},
    "mrerp_menu": {**{kind: " · ".join(remembered.mrerp_terms("mrerp_menu", kind))
                      for kind in (*menus.PAGE_OF, menus.stock_out_kind("damage"), menus.stock_out_kind(""))}},
    "mrerp_default": {field: f"mrerp.default.{field}" for fields in masters.FIELDS_FOR_DIRECTION.values() for field in fields},
}
NAMES = {"parties": {TAX: "ACME Co."}, "products": {"PRD-1": "Printer paper"}, "books": {BOOK: "ABC 69"}}


def glossary() -> dict:
    found = {}
    for path in ROOT.glob("apps/*/*/i18n/messages.tsv"):
        with open(path, encoding="utf-8") as handle:
            for row in csv.DictReader(handle, delimiter="\t", quoting=csv.QUOTE_NONE):
                if row.get("key"):
                    found[row["key"]] = row
    return found


def titles() -> dict:
    """页面标题表：``{语言: 清单自己的叫法 + 出题那张卡的叫法}``（i18n.ts 里两张 ``kind`` 表，按语言顺序各出现四次）。"""
    text = (ROOT / "frontend/assistant/src/i18n.ts").read_text(encoding="utf-8")
    blocks = [dict(re.findall(r'(\w+): "([^"]*)"', block)) for block in re.findall(r"\bkind: \{(.*?)\} as Record<string, string>", text, re.S)]
    listed, asked = [b for b in blocks if "party_sales" in b], [b for b in blocks if "exempt_mode" in b]
    assert len(listed) == len(asked) == len(LANGS), "the title tables moved: look at frontend/assistant/src/i18n.ts"
    order = re.findall(r"^  (en|zh|th|ja): \{", text[text.index("const COMPANY"):], re.M)[:4]
    return {lang: {**two, **one} for lang, one, two in zip(order, listed, asked)}


def cowork_kinds() -> set:
    """Cowork 账套记忆收的全部类（`push/choices.KINDS`，不导入 Frappe）。"""
    tree = ast.parse((ROOT / "apps/pearnly_cowork/pearnly_cowork/push/choices.py").read_text(encoding="utf-8"))
    scope = {"RULE_KINDS": rules.KINDS, "DETAIL": rules.DETAIL, "UNIT": rules.UNIT, "OPERATOR_FORM": "operator_form"}
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") in ("OPERATOR_DIALOG", "NEGALLOW", "KINDS"):
            exec(compile(ast.Module([node], []), "choices", "exec"), scope)  # noqa: S102 — 本仓常量
    return set(scope["KINDS"])


class RememberedNames(unittest.TestCase):
    def test_every_kind_that_can_be_remembered_is_known_here(self):
        asked = contracts.KINDS | set(rules.KINDS) | cowork_kinds() | {rules.UNIT, new_item_negallow.KIND}
        self.assertEqual(asked - remembered.KINDS - remembered.UNLISTED, set(), "give it a wording in write_precheck/remembered.py")
        self.assertEqual(remembered.KINDS & remembered.UNLISTED, set())
        self.assertEqual(remembered._MRERP_FIELDS, {field for fields in masters.FIELDS_FOR_DIRECTION.values() for field in fields})

    def test_every_kind_has_a_title_in_four_languages(self):
        # 页面把这几类并进别的小节（`cc_service.CHOICE_KINDS`、`choiceSection`）
        section = {"account_set": "current_book", "intake_payment": "payment"}
        for lang, table in titles().items():
            wanted = {section.get(kind, kind) for kind in remembered.KINDS} | {"income", "stockAccount", "customer_code", "supplier_code"}
            self.assertEqual({kind for kind in wanted if not table.get(kind)}, set(), lang)

    def test_every_subject_reads_like_words(self):
        self.assertEqual(set(SUBJECTS), set(remembered.KINDS), "add a real subject of the new kind")
        for kind, samples in SUBJECTS.items():
            for subject, words in samples.items():
                with self.subTest(kind=kind, subject=subject):
                    shown = remembered.subject_text(remembered.subject_of(kind, subject), str, **NAMES)
                    self.assertEqual(shown, words)
                    self.assertNotRegex(shown, r"\||name:|__|^(purchase|sales|company|\*)$")

    def test_unknown_subjects_and_missing_names_never_show_the_key(self):
        for kind in (*remembered.KINDS, "something_new"):
            for subject in ("weird|key|name:x", "", None, "purchase", "purchase|", "a:b"):
                shown = remembered.subject_text(remembered.subject_of(kind, subject), str)
                self.assertNotIn("|", shown, (kind, subject))
                self.assertNotIn("name:", shown, (kind, subject))
        self.assertEqual(remembered.mrerp_terms("mrerp_default", "discount_account"), ())   # 没有词条的字段
        self.assertEqual(remembered.subject_text(remembered.subject_of("payment", PARTY), str), TAX)
        self.assertEqual(remembered.subject_text(remembered.subject_of("item", "stock|PRD-1"), str), "")

    def test_fixed_values_use_the_words_of_the_question(self):
        cases = {("exempt_mode", "split"): "guide.option.exempt_mode.split", ("item", "__new__"): "guide.option.new",
                 ("item", "__expense__"): "guide.option.item.__expense__", ("department", "__none__"): "guide.option.department.__none__",
                 ("intake_payment", "credit"): "guide.option.payment.credit", ("service_vat", "accrual"): "guide.option.service_vat.accrual",
                 ("negallow", "Y"): "express.item.negallow.yes", ("account", "5320"): "", ("payment", "other"): ""}
        for (kind, value), term in cases.items():
            self.assertEqual(remembered.value_term(kind, value), term)

    def test_every_word_used_exists_in_four_languages(self):
        words = glossary()
        used = {*remembered.terms(), *SUBJECTS["mrerp_default"].values(),
                *(f"intake.mrerpMenu.{kind}" for kind in menus.KINDS),
                *(f"intake.mrerpDefault.{field}" for side in masters.DOCUMENT_DIRECTIONS for field in masters.FIELDS_FOR_DIRECTION[side])}
        self.assertEqual((remembered.WALK_IN, remembered.WALK_IN_NAME), (rules.WALK_IN, rules.WALK_IN_CODE))
        self.assertEqual(set(remembered._PAID_BY), set(pay_method.METHODS))
        for app in ("pearnly_cowork", "pearnly_erp_portal"):  # 付款方式用英文原文作词条，两个产品各自的翻译包都要有
            for lang in ("zh", "th", "ja"):
                with open(ROOT / f"apps/{app}/{app}/translations/{lang}.csv", encoding="utf-8", newline="") as handle:
                    said = {row[0]: row[1] for row in csv.reader(handle) if len(row) > 1}
                self.assertEqual([word for word in remembered._PAID_BY.values() if not said.get(word)], [], (app, lang))
        used -= set(remembered._PAID_BY.values())
        for term in sorted(used):
            self.assertTrue(term in words and all(words[term][lang].strip() for lang in LANGS), term)

    def test_income_presets_all_have_words(self):
        source = (ROOT / "apps/pearnly_cowork/pearnly_cowork/companies/choices.py").read_text(encoding="utf-8")
        labels = next(ast.literal_eval(node.value) for node in ast.parse(source).body
                      if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "INCOME_LABELS")
        presets = (ROOT / "apps/pearnly_cowork/pearnly_cowork/reconciliation/presets.py").read_text(encoding="utf-8")
        self.assertIn('"income": {EXCLUDED: (YES, NO)},', presets, "a new income preset needs its words in INCOME_LABELS")
        self.assertEqual(set(labels), {("excluded", "yes"), ("excluded", "no")})
        words = glossary()
        self.assertTrue(all(words[key][lang].strip() for key in labels.values() for lang in LANGS))

    def test_accounts_are_titled_by_what_they_are_for(self):
        self.assertEqual([remembered.account_group("account", subject) for subject in ("revenue", "stock:OU", PARTY)], ["sales", "stock", ""])
        self.assertEqual(remembered.account_group("payment", "revenue"), "")


if __name__ == "__main__":
    unittest.main()
