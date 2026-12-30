"""票面单位与 ERP 物料单位（`products.ticket_units`，12-23 D-38 / D-39）：系统默认的单位不当成写过的；对不上的不换、要问。"""
import ast
import pathlib
import sys
import types
import unittest
from decimal import Decimal
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
for app in ("pearnly_core", "pearnly_erp_portal"):
    sys.path.insert(0, str(ROOT / "apps" / app))

try:
    import frappe  # noqa: F401
except ImportError:
    sys.modules["frappe"] = types.ModuleType("frappe")

from pearnly_erp_portal.products import ticket_units  # noqa: E402


class Unstated(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(ticket_units, "default_unit", return_value="ชิ้น"))

    def test_the_default_unit_nobody_wrote_counts_as_no_unit(self):
        made = {"express_code": None, "unit": None, "base_unit": "ชิ้น"}
        self.assertTrue(ticket_units.unstated(made, "ชิ้น"))
        self.assertTrue(ticket_units.unstated(made, ""))

    def test_a_unit_someone_wrote_is_kept_even_when_it_is_the_default_one(self):
        self.assertFalse(ticket_units.unstated({"unit": "ชิ้น", "base_unit": "ชิ้น"}, "ชิ้น"))
        self.assertFalse(ticket_units.unstated({"unit": None, "base_unit": "กล่อง"}, "กล่อง"))
        self.assertFalse(ticket_units.unstated({"unit": None, "base_unit": "ชิ้น"}, "โหล"))  # 行上写了别的
        self.assertFalse(ticket_units.unstated({"unit": None, "base_unit": "ชิ้น", "express_code": "P1"}, "ชิ้น"))  # Express 的物料


class LineUnit(unittest.TestCase):
    """提交时行上写什么单位：凭是谁写的，不凭它等不等于默认值。"""

    def setUp(self):
        self.enterContext(mock.patch.object(ticket_units, "default_unit", return_value="ชิ้น"))

    def unit(self, unit, *, stated=None, written=False, ledger=True):
        item = types.SimpleNamespace(name="P-1", unit=stated, base_unit="ชิ้น", express_code=None, units=[])
        selection = types.ModuleType("pearnly_erp_portal.masters.selection")
        selection.own_unit = lambda item, unit: unit or item.base_unit
        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.masters.selection": selection}), \
                mock.patch.object(ticket_units, "_ledger", return_value=ledger), \
                mock.patch.object(ticket_units.frappe, "db", mock.MagicMock(), create=True) as db:
            db.get_value.return_value = {"unit": stated, "base_unit": "ชิ้น"}
            return ticket_units.line_unit(item, unit, "CO-1", written=written), [call.args for call in db.set_value.call_args_list]

    def test_a_unit_nobody_wrote_is_left_blank_on_the_line(self):
        self.assertEqual(self.unit(""), ("", []))
        self.assertEqual(self.unit("", ledger=False), ("ชิ้น", []))  # 没接账本的公司没有人来问：照旧显示
        self.assertEqual(self.unit("", stated="ชิ้น"), ("ชิ้น", []))  # 有人写过的照用

    def test_the_default_unit_printed_on_the_ticket_is_recorded_as_written(self):
        self.assertEqual(self.unit("ชิ้น", written=True), ("ชิ้น", [("ERP Product", "P-1", "unit", "ชิ้น")]))
        self.assertEqual(self.unit("ชิ้น"), ("ชิ้น", []))  # 网页选物料带出来的默认值：不算有人写过

    def test_an_older_line_carrying_the_copied_default_is_asked_once(self):
        """以前提交的单分不清是票面写的还是系统补的：物料的单位没人写过就当没写，请人选；选过之后不再问。"""
        self.assertEqual(ticket_units.sent_unit({"unit": None, "base_unit": "ชิ้น"}, "ชิ้น"), "")
        self.assertEqual(ticket_units.sent_unit({"unit": "กล่อง", "base_unit": "กล่อง"}, ""), "กล่อง")


    def test_a_unit_picked_meanwhile_is_not_overwritten(self):
        item = types.SimpleNamespace(name="P-1", unit=None, base_unit="ชิ้น", express_code=None, units=[])
        selection = types.ModuleType("pearnly_erp_portal.masters.selection")
        selection.own_unit = lambda item, unit: unit
        db = mock.MagicMock()
        db.get_value.return_value = {"unit": "กล่อง", "base_unit": "กล่อง"}
        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.masters.selection": selection}), \
                mock.patch.object(ticket_units.frappe, "db", db, create=True):
            ticket_units.line_unit(item, "ชิ้น", "CO-1", written=True)
        self.assertTrue(db.get_value.call_args.kwargs["for_update"])
        db.set_value.assert_not_called()

    def test_rows_with_a_unit_and_no_item_yet_are_marked_before_the_item_is_filled_in(self):
        rows = [{"unit": "ชิ้น"}, {"unit": ""}, {"unit": "ชิ้น", "product": "P-1"}]
        ticket_units.mark_written(rows)
        self.assertEqual([bool(row.get(ticket_units.READ)) for row in rows], [True, False, False])


class Adopted(unittest.TestCase):
    def test_the_picked_unit_changes_the_lines_of_this_document_only_by_name(self):
        """按行名改这一张单的行：明细表的物料列没有索引，按物料更新会扫整张表、一路加锁，别人同时交单要等。"""
        source = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/express/push.py").read_text(encoding="utf-8")
        body = next(node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef) and node.name == "adopt_units")
        writes = [node for node in ast.walk(body) if isinstance(node, ast.Call) and getattr(node.func, "attr", "") in ("set_value", "sql", "update")
                  and getattr(node.func, "attr", "") != "get_value"]
        self.assertEqual(sorted(ast.unparse(node.args[1]) for node in writes), ["row.product", "same.name"])


class KeptPacks(unittest.TestCase):
    """主档同步重写单位表：ERP 里定的、账本没有的包装留着；从账本来的照账本增删（12-23 D-61）。"""
    table = [{"code": "อน", "name": "อัน"}, {"code": "กล", "name": "กล่อง", "short": "กล."}, {"code": "ชน", "name": "ชิ้น"}]

    def kept(self, units, *, base="อัน", ledger=None, raw=None, item=None):
        row = {"base_unit": base, "ledger": ledger, "units": [{"unit_name": name, "factor": "12", **({"source": source} if source else {})}
                                                                for name, source in units]}
        raw = {"unit": "อน", **(raw or {})}
        item = {"base_unit": "อัน", "unit": "อัน", "units": [], **(item or {})}
        return [(unit["unit_name"], unit["source"]) for unit in ticket_units.kept_packs(row, item, raw, self.table)]

    def test_the_first_sync_after_the_item_is_created_keeps_the_packs(self):
        self.assertEqual(self.kept([("กล่อง", None)]), [("กล่อง", "erp")])
        self.assertEqual(self.kept([("กล่อง", None)], base="อน"), [("กล่อง", "erp")])  # 基本单位写的是账本的单位码

    def test_later_syncs_keep_only_what_the_erp_set(self):
        self.assertEqual(self.kept([("กล่อง", "erp"), ("ลัง", None)], ledger="express"), [("กล่อง", "erp")])

    def test_another_base_unit_does_not_carry_the_packs_over_unless_it_was_created_from_here(self):
        self.assertEqual(self.kept([("กล่อง", None)], base="ก้อน"), [])
        self.assertEqual(self.kept([("กล่อง", "erp")], base="ก้อน"), [("กล่อง", "erp")])

    def test_the_books_win_when_they_have_the_unit(self):
        self.assertEqual(self.kept([("กล่อง", "erp")], item={"units": [{"unit_name": "กล่อง", "factor": "10"}]}), [])
        self.assertEqual(self.kept([("กล.", "erp")], raw={"purchase_unit": "กล"}), [])


class MrerpUnit(unittest.TestCase):
    def test_a_quantity_turned_into_the_base_unit_goes_with_the_base_unit(self):
        from pearnly_erp_portal.mrerp import contracts

        body = {"direction": "purchase", "number": "N-1", "date": "2026-12-23", "ref": "R", "subtotal": "3600.00", "vat": "0.00", "total": "3600.00",
                "paid": False, "company": {"tax_id": "", "branch": ""}, "party": {"name": "S", "tax_id": "", "branch": ""},
                "items": [{"name": "A", "qty": "2", "price": "1800", "amount": "3600.00", "unit": "กล่อง", "factor": "12",
                           "stock_pack": {"unit": "อัน", "factor": "12"}}]}
        line = contracts.history(body, company_name="CO")["fields"]["items"][0]
        self.assertEqual(line["unit"], "อัน")  # 建档用的单位
        from pearnly_core.mrerp import item_units

        self.assertEqual(item_units.fit(line, item_units.uniform("EA", line["unit"]), "purchase"), "")
        self.assertEqual((line["qty"], line["unit_price"], line["amount"]), ("24", "150.0000", "3600.00"))

    def test_the_unit_settled_for_the_new_item_is_the_base_unit_too(self):
        """推送前逐件定单位的是 `new_units.judge`，它放进载荷的单位盖过票面。"""
        from pearnly_core.mrerp import masters, new_units

        fields = {"seller_name": "S", "items": [{"name": "A", "unit": "กล่อง", "qty": "2", "stock_pack": {"unit": "อัน", "factor": "12"}}]}
        observed = {"unit": [{"code": "BOX", "name": "กล่อง"}, {"code": "EA", "name": "อัน"}], masters.ITEMS: ""}
        units, needed = new_units.judge(fields, "purchase", observed=observed, remembered={})
        self.assertEqual((units, needed), ({new_units.product_code("A"): "EA"}, []))


class PackedWithoutAUnit(unittest.TestCase):
    def test_a_line_without_a_unit_uses_the_base_unit_once_a_pack_is_set(self):
        """1 กล่อง = 12 ชิ้น 定过了就是认了 ชิ้น：没写单位的行按它交，不再问（问了选 กล่อง 会套到已换好的另一行上）。"""
        product = {"unit": None, "base_unit": "ชิ้น"}
        with mock.patch.object(ticket_units, "default_unit", return_value="ชิ้น"), \
                mock.patch.object(ticket_units.frappe, "db", mock.MagicMock(), create=True) as db:
            db.exists.return_value = "U-1"
            self.assertEqual(ticket_units.sent_unit(product, "", "P-1"), "ชิ้น")
            db.exists.return_value = None
            self.assertEqual(ticket_units.sent_unit(product, "", "P-1"), "")


class FormerBase(unittest.TestCase):
    """物料默认 ชิ้น 时过过账，后来选了 กล่อง：只有那张单自己的 ชิ้น 还按 1 算（12-24 预审：新单写 24 ชิ้น 被记成 24 กล่อง）。"""
    item = {"unit": "กล่อง", "base_unit": "กล่อง"}

    def sent(self, document):
        moved = {"product": "P-1", "unit": "ชิ้น", "factor": 1, "ref_id": "OLD"}
        exists = lambda doctype, filters: doctype == "ERP Stock Movement" and all(moved.get(key) == value for key, value in filters.items())
        with mock.patch.object(ticket_units, "default_unit", return_value="ชิ้น"), \
                mock.patch.object(ticket_units.frappe, "db", types.SimpleNamespace(exists=exists), create=True):
            return ticket_units.sent_unit(self.item, "ชิ้น", "P-1", document)

    def test_only_the_document_that_was_posted_that_way(self):
        self.assertEqual(self.sent("OLD"), "กล่อง")
        self.assertEqual(self.sent("NEW"), "ชิ้น")  # 新单写着的就是 ชิ้น：照写，由写账规则问
        self.assertEqual(self.sent(None), "กล่อง")  # 收银日汇总：合起来的都是已过账的小票


class Settle(unittest.TestCase):
    item = types.SimpleNamespace(name="P-1", base_unit="ชิ้น", unit="ชิ้น", units=[types.SimpleNamespace(unit_name="กล่อง")])

    def settle(self, unit, told=""):
        selection = types.ModuleType("pearnly_erp_portal.masters.selection")
        selection.units_of = lambda item: ["ชิ้น", "กล่อง"]
        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.masters.selection": selection}), \
                mock.patch.object(ticket_units, "answer_of", return_value=told), mock.patch.object(ticket_units, "allowed", lambda *a: ["ชิ้น", "กล่อง"]):
            return ticket_units.settle("CO-1", self.item, unit)

    def test_units_of_the_item_and_other_spellings_are_not_asked(self):
        self.assertEqual(self.settle("กล่อง"), ("กล่อง", False))
        self.assertEqual(self.settle("PCS"), ("ชิ้น", False))
        self.assertEqual(self.settle(""), ("", False))

    def test_another_unit_is_asked_until_answered_and_never_swapped(self):
        self.assertEqual(self.settle("โหล"), ("โหล", True))
        self.assertEqual(self.settle("โหล", "factor:12"), ("โหล", False))
        self.assertEqual(self.settle("โหล", "กล่อง"), ("กล่อง", False))
        self.assertEqual(self.settle("โหล", "ถุง"), ("โหล", True))  # 答过的单位物料已经没有了：再问

    def test_the_conversion_is_only_what_a_person_filled_in(self):
        for told, wanted in (("factor:12", Decimal(12)), ("factor:0.5", Decimal("0.5")), ("factor:0", None), ("factor:x", None), ("per:4", Decimal("0.25")), ("per:0", None), ("กล่อง", None), ("", None)):
            choices = types.ModuleType("pearnly_erp_portal.express.choices")
            choices.given_anywhere = lambda *a: []
            with self.subTest(told=told), mock.patch.object(ticket_units, "answer_of", return_value=told), mock.patch.object(ticket_units, "_new_subject_of", return_value="x"), \
                    mock.patch.dict(sys.modules, {choices.__name__: choices}), mock.patch("pearnly_erp_portal.express.choices", choices, create=True):
                self.assertEqual(ticket_units.factor_of("CO-1", "P-1", "โหล", "ชิ้น"), wanted)
        self.assertEqual([ticket_units.problem(["ชิ้น"], value) for value in ("ชิ้น", "factor:12")], ["", ""])
        self.assertTrue(all(ticket_units.problem(["ชิ้น"], value) for value in ("", "โหล", "factor", "factor:0", "factor:-1", "factor:abc")))
        self.assertEqual([bool(ticket_units.problem(["ชิ้น"], "factor:" + number)) for number in ("0.3333", "12.50000", "0.33333", "1.00001")],
                         [False, False, True, True])  # Express 换算率那一栏只存 4 位小数

    def test_both_directions_say_which_unit_equals_how_many_of_the_other(self):
        """物料按 กล่อง 记、票面按 ชิ้น 写：题面不写方向，填 12 就成了 1 个 = 12 箱，24 个记成 288 箱（D-97）。"""
        entries = [row for row in ticket_units.options(["กล่อง"], "ชิ้น", "กล่อง") if row.get("entry")]
        self.assertEqual([(row["code"], row["name"]) for row in entries], [("per", "1 กล่อง = ? ชิ้น"), ("factor", "1 ชิ้น = ? กล่อง")])
        self.assertEqual([bool(ticket_units.problem(["กล่อง"], value)) for value in ("per:12", "per", "per:0", "per:0.33333")], [False, True, True, True])
        self.assertEqual(self.settle("ถุง", "per:12"), ("ถุง", False))
        with mock.patch.object(ticket_units, "answer_of", return_value="per:12"):
            factor = ticket_units.factor_of("CO-1", "P-1", "ชิ้น", "กล่อง")
        from pearnly_erp_portal.inventory import contracts

        self.assertEqual(contracts.signed_base("purchase_in", 24, factor), Decimal(2))  # 不留 1.9999…
        self.assertEqual(contracts.signed_base("sale_out", 24, factor), Decimal(-2))

    def test_a_conversion_counts_only_for_the_base_unit_it_was_filled_in_for(self):
        self.assertNotEqual(ticket_units.subject("P-1", "โหล", "ชิ้น"), ticket_units.subject("P-1", "โหล", "กล่อง"))


class HandedOver(unittest.TestCase):
    def test_the_computer_gets_the_quantity_and_the_price_in_the_base_unit(self):
        """填了换算的行换成基本单位的数量，单价跟着换、金额不变，不带换算率（代录不看它，赊销直写只换数量，D-45）；别的行不动。"""
        rows = [{"qty": "2.00", "unit": "โหล", "factor": "12.00", "unit_price": "60.0000", "amount": "120.00"},
                {"qty": "1.00", "unit": "ลัง", "factor": "24.00", "unit_price": "10.0000", "amount": "10.00"}]
        out = ticket_units.in_base_units({"items": rows}, {0: ("ชิ้น", Decimal(12))})["items"]
        self.assertEqual(out, [{"qty": "24", "unit": "ชิ้น", "unit_price": "5.0000", "amount": "120.00"}, rows[1]])
        self.assertEqual(rows[0]["qty"], "2.00")

    def test_a_line_the_rules_marked_is_left_for_the_computer_that_takes_it(self):
        """Express 已有的物料（写账规则记了 ``base_unit``）：不先换，交单时旧电脑拿换好的个数、新电脑拿票面的单位；没编码的新物料照旧先换。"""
        from pearnly_core.express_rules.push import desktop_units

        line = {"qty": "2", "unit": "โหล", "factor": "12", "unit_price": "120.00", "amount": "240.00", "item_mode": "stock_sale"}
        payload = {"direction": "sales", "payload_version": 7, "items": [{**line, "code": "PN1", "base_unit": "ชน"}, dict(line)]}
        out = ticket_units.in_base_units(payload, {0: ("ชิ้น", Decimal(12)), 1: ("ชิ้น", Decimal(12))})
        self.assertEqual(out["items"][0], payload["items"][0])
        self.assertEqual((out["items"][1]["qty"], out["items"][1]["unit"], out["items"][1].get("factor")), ("24", "ชิ้น", None))
        for version, wanted in ((26, ("24", "ชน", None, "10.0000")), (28, ("2", "โหล", "12", "120.00")), (29, ("2", "โหล", "12", "120.00"))):
            with self.subTest(version=version):
                first, second = desktop_units.for_desktop(out, version)["items"]
                self.assertEqual((first["qty"], first["unit"], first.get("factor"), first["unit_price"]), wanted)
                self.assertNotIn("base_unit", first)
                self.assertEqual((second["qty"], second["unit"]), ("24", "ชิ้น"))

    def test_a_converted_quantity_express_cannot_hold_is_stopped_and_a_fine_one_goes_to_a_newer_desktop(self):
        from pearnly_core.express_rules.push import common, desktop_units

        def out(qty, factor):
            line = {"qty": qty, "unit": "โหล", "factor": factor, "amount": "20.00", "item_mode": next(iter(common.STOCK_ITEM_MODES))}
            return ticket_units.in_base_units({"payload_version": 7, "items": [line]}, {0: ("ชิ้น", Decimal(factor))})

        self.assertTrue(desktop_units.unfit(out("2.5", "0.3333")))  # 0.83325
        fine = out("2", "0.3333")
        self.assertFalse(desktop_units.unfit(fine))
        self.assertEqual(fine["payload_version"], common.FINE_QTY_PAYLOAD_VERSION)
        self.assertEqual(out("2", "12")["payload_version"], 7)

    def test_the_amount_never_changes_whatever_the_conversion_is(self):
        for factor, qty, price in (("2.5", "5", "4.0000"), ("7", "14", "1.4286"), ("12", "24", "0.8333"), ("0.5", "1", "20.0000"), ("0.3333", "0.6666", "30.0030")):
            with self.subTest(factor=factor):
                row = {"qty": "2.00", "unit": "โหล", "factor": format(Decimal(factor), ".2f"), "unit_price": "10.0000", "amount": "20.00"}
                out = ticket_units.in_base_units({"items": [row], "total": "21.40"}, {0: ("ชิ้น", Decimal(factor))})
                self.assertEqual((out["items"][0]["qty"], out["items"][0]["unit_price"], out["items"][0]["amount"], out["total"]),
                                 (qty, price, "20.00", "21.40"))

    def test_pieces_of_an_item_kept_in_boxes(self):
        """1 กล่อง = 12 ชิ้น：24 个交成 2 箱 @120；25 个除不尽，Express 放不下就不写。"""
        twelfth = Decimal(1) / Decimal(12)
        row = {"qty": "24.00", "unit": "ชิ้น", "factor": "0.08", "unit_price": "10.0000", "amount": "240.00"}
        out = ticket_units.in_base_units({"items": [row]}, {0: ("กล่อง", twelfth)})["items"]
        self.assertEqual(out, [{"qty": "2", "unit": "กล่อง", "unit_price": "120.0000", "amount": "240.00"}])
        rules = ticket_units.unit_rules
        self.assertEqual([rules.storable(rules.times(qty, twelfth)) for qty in ("24", "18", "25", "1")], [True, True, False, False])

    def test_mr_erp_gets_boxes_when_the_ticket_is_in_pieces(self):
        """真机 PG691224-829832：24 ชิ้น × 10，MR.ERP 只有 กล่อง。人答 1 กล่อง = 12 ชิ้น，采购、销售都交 2 กล่อง @120。"""
        from pearnly_core.mrerp import item_units

        with mock.patch.object(ticket_units, "answer_of", return_value="per:12"):
            factor = ticket_units.factor_of("CO-1", "P-1", "ชิ้น", "กล่อง")
        table = [["กล่อง", "1"], ["ชิ้น", str(factor.normalize())]]  # `express.push._unit_table` 拼的样子
        for direction in ("purchase", "sales"):
            line = {"qty": "24", "unit": "ชิ้น", "amount": "240.00", "unit_price": "10", "unit_table": table}
            self.assertEqual(item_units.fit(line, item_units.uniform("BOX", "กล่อง"), direction), "")
            self.assertEqual((line["qty"], line["unit_price"], line["amount"]), ("2", "120.0000", "240.00"))

    def test_mr_erp_is_told_the_printed_quantity_and_the_units_of_the_item(self):
        """换成哪个单位在共用层一处定（`pearnly_core.mrerp.item_units`，D-80），这里不先换。"""
        from pearnly_erp_portal.mrerp import contracts

        table = [["ชิ้น", "1"], ["โหล", "12"]]
        item = {"qty": "2.00", "price": "50.0000", "amount": "100.00", "unit": "โหล", "factor": "12", "unit_table": table}
        self.assertEqual(contracts._quantity(item), {"qty": "2.00", "unit_price": "50.0000", "amount": "100.00", "unit": "โหล", "unit_table": table})
        self.assertEqual(contracts._quantity({"qty": "2.00", "price": "50.0000", "amount": "100.00"}),
                         {"qty": "2.00", "unit_price": "50.0000", "amount": "100.00"})


if __name__ == "__main__":
    unittest.main()
