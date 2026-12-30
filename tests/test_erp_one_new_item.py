#!/usr/bin/env python3
"""同一批里几张票的同一个新品名，都答「新建」也只建一件（D-106，12-25）。不连库。

- 人答「新建」时看不到、随后被本公司别的票建出来的那件接着用；这张单前面几行刚建的也接着用；
- 收票以前就有的同名件、别家公司的单建的、条码不同的不接着用：照人说的另建；
- 采购、销售同一个判据。写入前重判改成对到那件，在 `integrations/test_line_intake.py`（要镜像里的 Frappe）。
"""
import pathlib
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "apps/pearnly_core"), str(ROOT / "apps/pearnly_erp_portal")]

import cc_desktop_fake as fake  # noqa: E402

frappe = fake.install()

from pearnly_erp_portal.masters import new_master, selection  # noqa: E402
from pearnly_erp_portal.products import purchase, sales  # noqa: E402


class Row(dict):
    __getattr__ = dict.get
    __setattr__ = dict.__setitem__


RECEIVED, BEFORE, AFTER = "2026-12-25 00:10:00", "2026-12-25 00:05:00", "2026-12-25 00:12:00"


def item(name="PRD-1", title="Flow Paint", creation=AFTER, company=None, document="PUR-1", origin="purchase", barcode=None, unit="กล่อง"):
    kind = "Purchase Document" if origin == "purchase" else "ERP Sales Document"
    return Row(name=name, product_name=title, creation=creation, express_company=company, barcode=barcode, origin=origin, unit=unit, base_unit=unit,
                        origin_doctype=kind, origin_name=document, is_active=1)


class Base(unittest.TestCase):
    def setUp(self):
        self.items, self.companies = [], {"PUR-1": "CO-1", "PUR-9": "CO-9", "SAL-1": "CO-1"}

        def get_all(doctype, filters=None, **kw):
            if doctype != "ERP Product":   # 这几张单里哪些是这家公司的
                return [name for name in filters["name"][1] if self.companies.get(name) == filters["company"]]
            if "name" in filters:
                return [row for row in self.items if row.name in filters["name"][1]]
            return sorted((row for row in self.items if row.creation >= filters["creation"][1] and row.origin in filters["origin"][1]),
                          key=lambda row: row.creation)

        self.enterContext(mock.patch.object(frappe, "get_all", get_all))


class MadeSince(Base):
    def found(self, title="Flow Paint", **kw):
        return selection.same_new_item(selection.made_since("CO-1", kw.pop("since", RECEIVED), kw.pop("mine", ())), title, **kw)

    def test_the_item_another_document_of_the_batch_just_made_is_used(self):
        self.items = [item()]
        self.assertEqual(self.found(), "PRD-1")
        self.assertEqual(self.found(" flow  PAINT "), "PRD-1")          # 只差空格、大小写
        self.items = [item(origin="sales", document="SAL-1")]             # 采购、销售互相认
        self.assertEqual(self.found(), "PRD-1")
        self.items = [item(company="CO-1")]                               # 已经挂上账本代码的
        self.assertEqual(self.found(), "PRD-1")

    def test_an_item_that_was_there_before_the_ticket_is_left_alone(self):
        self.items = [item(creation=BEFORE)]
        self.assertIsNone(self.found())

    def test_another_company_s_item_is_not_shared(self):
        self.items = [item(document="PUR-9")]
        self.assertIsNone(self.found())
        self.items = [item(company="CO-9")]
        self.assertIsNone(self.found())

    def test_names_that_differ_by_a_dot_are_two_items(self):
        self.items = [item(title="Bolt 15")]
        self.assertIsNone(self.found("Bolt 1.5"))

    def test_barcodes_decide_when_both_have_one(self):
        self.items = [item(barcode="885001")]
        self.assertIsNone(self.found(barcode="885002"))                   # 同名、条码不同：两件
        self.assertEqual(self.found("Other words", barcode="885001"), "PRD-1")
        self.assertEqual(self.found(), "PRD-1")                           # 这张没读到条码：按名称

    def test_the_one_in_the_same_unit_comes_first(self):
        self.items = [item("PRD-1", unit="กล่อง"), item("PRD-2", unit="แพ็ค", creation="2026-12-25 00:12:30")]
        self.assertEqual(self.found(unit="แพ็ค"), "PRD-2")
        self.assertEqual(self.found(unit="กล่อง"), "PRD-1")
        self.assertEqual(self.found(unit="ลัง"), "PRD-1")                 # 都说不通：最早那件，单位去问
        self.assertEqual(self.found(), "PRD-1")

    def test_earlier_lines_of_the_same_document_count_even_without_a_time(self):
        self.items = [item(document=None)]
        self.assertEqual(self.found(since="", mine=["PRD-1"]), "PRD-1")
        self.assertIsNone(self.found(since=""))


class Resolve(Base):
    """提交时：采购、销售各走一遍同一个判据。"""

    def setUp(self):
        super().setUp()
        self.made = []

        def get_doc(value, name=None, **kw):
            if isinstance(value, dict):
                row = item(name=f"PRD-{len(self.items) + 1}", title=value["product_name"], document=None, origin=value["origin"], unit=value["unit"])
                self.made.append(row.name)
                self.items.append(row)
                return type("Doc", (), {"name": row.name, "insert": lambda self, **k: None})()
            return Row(name=name, is_active=1, unit="กล่อง", base_unit="กล่อง", code="P-1", barcode=None, express_company=None)

        self.enterContext(mock.patch.object(frappe, "get_doc", get_doc))
        self.settled = []
        self.enterContext(mock.patch.object(new_master, "settle", side_effect=lambda *given: self.settled.append((given, len(self.made)))))
        for module in (purchase, sales):
            self.enterContext(mock.patch.object(module.guard, "require"))
            self.enterContext(mock.patch.object(module.service, "_allocate_code", return_value="P-1"))
            self.enterContext(mock.patch.object(module.service, "_assert_unique"))
            self.enterContext(mock.patch.object(module.ticket_units, "line_unit", lambda doc, unit, company, written=False: unit))

    def line(self, since=RECEIVED):
        return {"description": "Flow Paint", "qty": 2, "unit": "กล่อง", "line_total": 100, "unit_price": 50, "item_type": "goods", "new_item": since}

    def test_two_documents_and_two_lines_make_one_item(self):
        for module, document in ((purchase, "PUR-1"), (sales, "SAL-1")):
            with self.subTest(module.__name__):
                self.items.clear(), self.made.clear()
                created = []
                first = [module.resolve(self.line(), company="CO-1", created=created) for _ in range(2)]
                self.items[0].origin_name = document                          # 单据保存后回填来由
                second = module.resolve(self.line(), company="CO-1", created=[])
                self.assertEqual({row["product"] for row in (*first, second)}, {"PRD-1"})
                self.assertEqual((self.made, created), (["PRD-1"], ["PRD-1"]))
                self.assertEqual([(given[:2], made) for given, made in self.settled], [(("ERP Product", "Flow Paint"), 0)])  # 建之前排队核一遍，接着用的不核
                self.settled.clear()

    def test_two_lines_of_one_document_in_different_units_are_one_item(self):
        # 用户 12-30：建成一件，第一行的单位当它的单位；第二行的换算收单时先问好（`operator._units_asked`），没答的提交时按「单位未定义」拒
        created = []
        first = purchase.resolve(self.line(), company="CO-1", created=created)
        second = purchase.resolve({**self.line(), "unit": "แพ็ค"}, company="CO-1", created=created)
        self.assertEqual((first["product"], second["product"], second["unit"], created), ("PRD-1", "PRD-1", "แพ็ค", ["PRD-1"]))

    def test_a_same_name_item_from_before_still_gets_a_new_one(self):
        self.items = [item(creation=BEFORE)]
        self.assertEqual(purchase.resolve(self.line(), company="CO-1", created=[])["product"], "PRD-2")


class Settle(unittest.TestCase):
    """D-153：建之前先拿全站编号那把锁，再看别人刚提交的同一件；这个事务看不到的就整笔重来。真库并发在流程 `erp.one-new-item-race`。"""

    def run_with(self, committed, visible, *given):
        steps = []
        fake_db = mock.Mock(sql=lambda query, values=(): steps.append((" ".join(query.split()), values)) or [(name,) for name in visible])
        aside = mock.Mock(side_effect=lambda query, values: steps.append(("aside", values)) or list(committed))
        with mock.patch.object(frappe, "db", fake_db), mock.patch("pearnly_erp_portal.express.bulk.committed", aside), \
                mock.patch.object(frappe, "QueryDeadlockError", type("QueryDeadlockError", (Exception,), {}), create=True):
            try:
                new_master.settle(*given)
                return steps, False
            except frappe.QueryDeadlockError:
                return steps, True

    def test_one_just_made_by_someone_else_starts_the_transaction_over(self):
        steps, again = self.run_with(["PRD-7"], [], "ERP Product", "Flow Paint", "885")
        self.assertTrue(again)
        self.assertIn("for update", steps[0][0])                           # 先排队，再读：反过来就又看不到
        self.assertEqual(steps[1], ("aside", ("Flow Paint", "885")))

    def test_what_this_transaction_already_sees_is_left_to_the_caller(self):
        for committed, visible in (([], []), (["PRD-7"], ["PRD-7"]), ([], ["PRD-8"])):  # 最后一种：自己这张单前面刚建的
            self.assertFalse(self.run_with(committed, visible, "ERP Product", "Flow Paint")[1])

    def test_a_party_is_matched_by_name_or_tax_id_and_nothing_given_does_nothing(self):
        steps, _again = self.run_with([], [], "ERP Supplier", " Flow party ", None)
        self.assertEqual(steps[1], ("aside", ("Flow party",)))
        self.assertIn("`supplier_name` = %s or `tax_id` = %s", self.run_with([], [], "ERP Supplier", "A", "0105561000097")[0][2][0])
        self.assertEqual(self.run_with([], [], "ERP Customer", "", None), ([], False))


if __name__ == "__main__":
    unittest.main()
