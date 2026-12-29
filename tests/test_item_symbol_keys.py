"""D-119（12-26）：品名里两个数字之间的 / . - 分得开（1/2 寸不是 12 寸），每个按品名比的地方各核一次；记住的答案换键的判法。"""
import unittest
from pathlib import Path

from pearnly_core.express_rules.push import choices as C, common, item_names, new_item_negallow, question_context, stock_acc_group
from pearnly_core.mrerp.push.xlsx import lookups
from pearnly_cowork.contracts import recognized_names

ROOT = Path(__file__).resolve().parents[1]
TAX = "0105536080112"
# (票面, 账套里长得像的另一件)
DIFFERENT = (("ท่อ PVC 1/2 นิ้ว", "ท่อ PVC 12 นิ้ว"), ("สายไฟ 1.5 sq", "สายไฟ 15 sq"), ("น้ำมัน 10-40", "น้ำมัน 1040"),
             ("ท่อ 1/2", "ท่อ 1.2"), ("ท่อ 3 / 4 นิ้ว", "ท่อ 34 นิ้ว"))
SAME = (("ท่อ 1 / 2 นิ้ว", "ท่อ 1/2นิ้ว"), ("กระดาษ 1,000 แผ่น", "กระดาษ 1000 แผ่น"), ("กล่อง-A4", "กล่อง A4"), ("ปูน (ถุง)", "ปูน ถุง"),
        ("Paper Co., Ltd. 5-", "paper 5"), ("ท่อ 1/-2", "ท่อ 1/2"))


def asked(paper, ledger, direction="purchase", **config):
    fields = {"seller_name": "ACME", "seller_tax": TAX, "items": [{"name": paper, "qty": "1", "unit": "PCS"}]}
    return C.resolve(fields, direction=direction, posting_kind="stock", remembered={},
                     config={"reported_products": [{"code": "P12", "name": ledger, "kind": "stock"}], **config})


class Keys(unittest.TestCase):
    def test_the_keys(self):
        for one, other in DIFFERENT:
            with self.subTest(one=one):
                self.assertNotEqual(C.item_norm(one), C.item_norm(other))
                self.assertNotEqual(lookups._norm_product_name(one), lookups._norm_product_name(other))
                self.assertNotEqual(recognized_names.item_key(one), recognized_names.item_key(other))
                self.assertNotEqual(C.item_subject("purchase", TAX, "", one), C.item_subject("purchase", TAX, "", other))
        for one, other in SAME:
            with self.subTest(one=one):
                self.assertEqual(C.item_norm(one), C.item_norm(other))

    def test_party_names_keep_the_old_key(self):
        self.assertEqual(C.norm_name("ร้าน 7-11 (สาขา 1/2)"), "ร้าน711สาขา12")
        self.assertEqual(C.supplier_subject("purchase", "", "ร้าน 7-11"), "purchase|name:ร้าน711")
        self.assertEqual(C.item_subject("purchase", "", "ร้าน 7-11", "ท่อ 1/2"), "purchase|name:ร้าน711|ท่อ1/2")

    def test_express_does_not_take_the_other_size(self):
        for paper, ledger in DIFFERENT:
            with self.subTest(paper=paper):
                out = asked(paper, ledger)
                self.assertEqual([item["kind"] for item in out["needed"] if item["kind"] == "item"], ["item"])
                self.assertFalse(out["applied"].get("items"))
        out = asked("ท่อ PVC 1 / 2 นิ้ว", "ท่อ PVC 1/2 นิ้ว")
        self.assertEqual([item for item in out["needed"] if item["kind"] == "item"], [])

    def test_the_answer_for_one_size_reaches_only_that_line(self):
        applied = {"items": {C.item_norm("ท่อ 12"): "P12"}}
        payload = {"direction": "purchase", "payload_version": 1, "items": [{"name": "ท่อ 1/2", "item_mode": "stock_purchase"},
                                                                          {"name": "ท่อ 12", "item_mode": "stock_purchase"}]}
        modes = common.STOCK_ITEM_MODES
        for item in payload["items"]:
            item["item_mode"] = sorted(modes)[0]
        C.apply_to_payload(payload, applied)
        self.assertEqual([item.get("code") for item in payload["items"]], [None, "P12"])

    def test_mrerp_does_not_take_the_other_size(self):
        table = lookups._build_product_lookup({"products": [{"item_name": "ท่อ 12 นิ้ว", "item_name_norm": "ท่อ12นิ้ว", "erp_code": "P12"},
                                                            {"item_name": "ท่อ 3/4 นิ้ว", "item_name_norm": "ท่อ34นิ้ว", "erp_code": "P34"}]})
        self.assertIsNone(lookups._resolve_product_code("ท่อ 1/2 นิ้ว", table))
        self.assertIsNone(lookups._resolve_product_code("ท่อ 34 นิ้ว", table))
        self.assertEqual(lookups._resolve_product_code("ท่อ 3 / 4 นิ้ว", table), "P34")

    def test_the_line_a_question_is_about_and_the_read_back(self):
        fields = {"seller_name": "ACME", "seller_tax": TAX, "items": [{"name": "ท่อ 12", "qty": "1"}, {"name": "ท่อ 1/2", "qty": "2"}]}
        found = question_context._line({"kind": "item", "subject": "x", "label": "ท่อ 1/2"}, fields, "purchase")
        self.assertEqual((found["row"], found["same_name"]), (2, 1))
        payload = {"items": [{"name": "ท่อ 1/2", "negallow": "Y"}, {"name": "ท่อ 12", "negallow": "Y"}]}
        masters = {"products": [{"name": "ท่อ 1/2", "negallow": "N"}, {"name": "ท่อ 12", "negallow": "Y"}]}
        self.assertEqual(new_item_negallow.readback(payload, masters), ["ท่อ 1/2"])

    def test_a_new_item_is_new_when_only_the_other_size_exists(self):
        payload = {"items": [{"name": "ท่อ 1/2", "item_mode": sorted(common.STOCK_ITEM_MODES)[0]}]}
        config = {"reported_products": [{"code": "P12", "name": "ท่อ 12", "kind": "stock"}]}
        self.assertTrue(stock_acc_group.new_item_group(payload, config).fail_reason)  # 要新建一件，得先有科目组
        config["reported_products"][0]["name"] = "ท่อ 1 / 2"
        self.assertFalse(stock_acc_group.new_item_group(payload, config).fail_reason)

    def test_no_item_name_is_compared_with_the_party_rule(self):
        """按品名比的地方不许再用对方名称那一套；只有这几处比的是对方。"""
        allowed = {"pearnly_cowork/assistant/company_tools.py", "pearnly_core/express_rules/push/choices.py", "pearnly_erp_portal/express/prepare.py", "pearnly_erp_portal/express/book_codes.py",
                   "pearnly_cowork/assistant/operator_source.py", "pearnly_cowork/readback/history_rules.py",
                   "pearnly_core/mrerp/push/known_parties.py", "pearnly_core/mrerp/push/party_tax.py", "pearnly_cowork/push/mrerp/questions.py",
                   "pearnly_erp_portal/patches/v1_40_item_symbol_keys.py", "pearnly_cowork/patches/v0_0_37_item_symbol_keys.py"}
        found = set()
        for path in (ROOT / "apps").rglob("*.py"):
            name = path.relative_to(ROOT / "apps").as_posix().split("/", 1)[1]
            if not path.name.startswith("test_") and ("import norm_name" in (text := path.read_text(encoding="utf-8"))
                                                      or ".norm_name(" in text or "norm_name," in text or ", norm_name" in text):
                found.add(name)
        self.assertEqual(found - allowed, set())


class Moving(unittest.TestCase):
    def moved(self, kind, subject, label):
        return item_names.moved(kind, subject, label, C.norm_name, C.item_norm)

    def test_the_original_name_gives_the_new_key(self):
        head = f"purchase|{TAX}|"
        self.assertEqual(self.moved("item", head + "ท่อ12", "ท่อ 1/2"), head + "ท่อ1/2")
        self.assertIsNone(self.moved("item", head + "ท่อ12", "ท่อ 12"))
        self.assertEqual(self.moved("item", f"sales|{TAX}|@service|ค่าเช่า12", "ค่าเช่า 1/2"), f"sales|{TAX}|@service|ค่าเช่า1/2")
        self.assertEqual(self.moved("unit", "purchase|name:ร้าน711|ท่อ12", "ท่อ 1/2"), "purchase|name:ร้าน711|ท่อ1/2")
        long = "ก" * 46 + "1/2 ยาว"  # 键按前 50 字算，记下的写法可以更长
        self.assertEqual(self.moved("item", head + C.norm_name(long[:50]), long), head + C.item_norm(long[:50]))
        for kind, subject, label in (("item", head + "ท่อ12", "ท่อ 1/2"), ("item", head + "x", "x")):
            again = self.moved(kind, subject, label) or subject
            self.assertIsNone(self.moved(kind, again, label))  # 换过的再跑不动

    def test_without_the_original_name(self):
        head = f"purchase|{TAX}|"
        self.assertEqual(self.moved("item", head + "ท่อ12", ""), item_names.UNSURE)
        self.assertEqual(self.moved("account", head + "ท่อ12", "ร้านเหล็ก"), item_names.UNSURE)  # 按行记的科目，记下的是对方名
        self.assertIsNone(self.moved("item", head + "ท่อ1", ""))
        self.assertIsNone(self.moved("item", head + "ท่อ1/2x12", ""))  # 键里已有符号：新规则记的

    def test_an_answer_from_a_page_opened_before_the_change(self):
        head = f"purchase|{TAX}|"
        self.assertEqual(C.current_subject("item", head + "ท่อ12", "ท่อ 1/2"), head + "ท่อ1/2")
        for subject, label in ((head + "ท่อ12", "ท่อ 12"), (head + "ท่อ1/2", "ท่อ 1/2"), (head + "ท่อ12", ""), (head + "ท่อ12", "ร้านเหล็ก")):
            self.assertEqual(C.current_subject("item", subject, label), subject)

    def test_keys_without_an_item_are_left_alone(self):
        for kind, subject, label in (("account", f"purchase|{TAX}", "ร้าน 1/2"), ("account", "revenue", ""), ("location", "*", ""),
                                     ("item", "stock|PRD-0012", "ท่อ 1/2"), ("unit", "unit|purchase|P-12|กล่อง12", "ท่อ 1/2"),
                                     ("unit", "own|unit|PRD-0012|12", ""), ("party", f"purchase|{TAX}|00012|ร้าน12", "ร้าน 1/2"),
                                     ("payment", f"purchase|{TAX}", ""), ("service_vat", f"BOOK12|purchase|{TAX}", "")):
            with self.subTest(kind=kind, subject=subject):
                self.assertIsNone(self.moved(kind, subject, label))


if __name__ == "__main__":
    unittest.main()
