"""网页没认出的叫法，写进 MR.ERP 以前问一次：用已有的哪一件，还是新建（12-30 物料身份，`mrerp/items.py`）。"""
import unittest
from unittest import mock

import test_erp_express_direct as base

from pearnly_core.express_rules.push import new_item_negallow  # noqa: E402
from pearnly_core.mrerp import new_units  # noqa: E402
from pearnly_erp_portal.express import choices  # noqa: E402
from pearnly_erp_portal.mrerp import contracts, items  # noqa: E402

fake, C = base.fake, base.C
CO, BOOK, NICK = "CO-1", "2026", "น็อต"


class Settle(base.Base):
    def setUp(self):
        super().setUp()
        fake.STATE.db.table("ERP Company")[CO] = {"name": CO, "mrerp_enabled": 1}
        for name, code, title in (("P1", "M001", "น็อต M10"), ("P2", "M002", "น็อต M12")):
            fake.STATE.db.table("ERP Product")[name] = {"name": name, "express_code": code, "product_name": title, "express_company": CO, "ledger": contracts.LEDGER_MRERP,
                                                        "is_active": 1, "express_stock": 1}
        self.seen = {"items": "".join(sorted(new_units.item_mark(title) for title in ("น็อต M10", "น็อต M12")))}

    def body(self, *products, name=NICK):
        return base.doc(party={"code": "", "name": "ABC", "tax_id": "", "branch": ""}, items=[
            {"name": name, "code": "", "unit": "ชิ้น", "qty": "1", "price": "10", "amount": "10.00", "loccod": "", "stock": True, "code_product": product, "code_local": "1"}
            for product in products])

    def settle(self, body, seen=None):
        with mock.patch.object(items, "question_context", mock.Mock(with_context=lambda needed, *a: [{**one, "context": {}} for one in needed], with_why=lambda context, why: context)):
            return items.settle(CO, BOOK, body, self.seen if seen is None else seen)

    def tell(self, product, value):
        choices.remember(CO, "item", f"stock|{product}", value, book=BOOK)

    def test_it_is_asked_once_and_the_answer_is_used(self):
        body, (question,) = self.settle(self.body("L1"))
        self.assertEqual((question["subject"], question[new_item_negallow.QUESTION_FLAG]), ("stock|L1", True))   # MR.ERP 没有「允许负库存」，带了会整批拒
        options = items.with_options(CO, [question])[0]["options"]
        self.assertEqual([row["code"] for row in options], [C.NEW, "M001", "M002"])
        self.tell("L1", "M002")
        body, asked = self.settle(self.body("L1"))
        self.assertEqual((body["items"][0]["code"], body["items"][0]["name"], asked), ("M002", NICK, []))
        self.tell("L1", C.NEW)
        self.assertEqual(self.settle(self.body("L1"))[1], [])

    def test_two_lines_of_one_name_go_to_the_two_items_picked(self):
        """导入按品名认物料：同一叫法的两行定成两件，各用那件在 MR.ERP 的名称，不并成一件。"""
        self.tell("L1", "M001")
        for other, wanted in (("M002", ["M001", "M002"]), (C.NEW, ["M001"])):
            with self.subTest(other=other):
                self.tell("L2", other)
                body, asked = self.settle(self.body("L1", "L2"))
                found = contracts.products(body)
                self.assertEqual((asked, sorted(row["erp_code"] for row in found)), ([], wanted))
                self.assertNotIn(NICK, [row["item_name"] for row in found])

    def test_what_mrerp_has_or_was_never_read_is_not_asked(self):
        self.assertEqual(self.settle(self.body("L1", name="น็อต M10"))[1], [])
        self.assertEqual(self.settle(self.body("L1"), seen={})[1], [])


if __name__ == "__main__":
    unittest.main()
