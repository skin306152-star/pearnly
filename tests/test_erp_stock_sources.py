"""库存流水 → 点开的那张单（`inventory/sources.py`，12-12 polymer：流水整行点开单据）。

真代码 + 假站点：每种来源类型映射到哪张单；作废冲回打开原单；不是单据的行不给；读不到的单（权限查询过滤掉的）不给；
查询都有上限、按类各一次。
"""
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/inventory/sources.py"


class StockSources(unittest.TestCase):
    def setUp(self):
        self.movements = [  # 原单的流水（作废冲回按同一 ref_id 认原来源）
            {"ref_id": "PUR-1", "ref_type": "purchase"}, {"ref_id": "PUR-1", "ref_type": "void"},
            {"ref_id": "STE-9", "ref_type": "stock_entry"}, {"ref_id": "SALE-2", "ref_type": "sale"},
        ]
        # 当前用户读得到的单（模拟各 DocType 的 permission_query_conditions）
        self.readable = {"ERP Stock Entry": {"STE-1", "STE-2", "STE-9"}, "Purchase Document": {"PUR-1"},
                         "ERP Sales Document": {"SD-1"}, "ERP Sale": {"SALE-1", "SALE-2", "RF-1"}}
        self.lists = []
        self.no_role = set()  # 当前用户的角色没有读权限的 DocType（原生 get_list 对它会直接抛错）
        frappe = ModuleType("frappe")
        frappe.get_all = self.get_all
        frappe.get_list = self.get_list
        frappe.has_permission = lambda doctype, ptype="read", **kwargs: doctype not in self.no_role
        sys.modules["frappe"] = frappe
        spec = importlib.util.spec_from_file_location("stock_sources_under_test", SOURCES)
        self.sources = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.sources)

    def get_all(self, doctype, filters, fields, limit_page_length=None, **kwargs):
        self.assertEqual(doctype, "ERP Stock Movement")
        ids, types = filters["ref_id"][1], filters["ref_type"][1]
        self.assertNotIn("void", types)
        self.assertTrue(limit_page_length and limit_page_length >= len(ids))
        seen = {(row["ref_id"], row["ref_type"]) for row in self.movements if row["ref_id"] in ids and row["ref_type"] in types}
        return [SimpleNamespace(ref_id=ref_id, ref_type=ref_type) for ref_id, ref_type in sorted(seen)]

    def get_list(self, doctype, filters, pluck, limit_page_length=None, **kwargs):
        names = filters["name"][1]
        if doctype in self.no_role:
            raise PermissionError(doctype)
        self.assertEqual(pluck, "name")
        self.assertTrue(limit_page_length and limit_page_length >= len(names))
        self.lists.append(doctype)
        return [name for name in names if name in self.readable.get(doctype, set())]

    def test_every_source_type_maps_to_its_document(self):
        pairs = [("stock_entry", "STE-1"), ("count", "STE-2"), ("purchase", "PUR-1"),
                 ("ERP Sales Document", "SD-1"), ("sale", "SALE-1"), ("refund", "RF-1")]
        found = self.sources.targets(pairs)
        self.assertEqual({key: value["doctype"] for key, value in found.items()}, {
            ("stock_entry", "STE-1"): "ERP Stock Entry", ("count", "STE-2"): "ERP Stock Entry",
            ("purchase", "PUR-1"): "Purchase Document", ("ERP Sales Document", "SD-1"): "ERP Sales Document",
            ("sale", "SALE-1"): "ERP Sale", ("refund", "RF-1"): "ERP Sale"})
        self.assertEqual(found[("count", "STE-2")]["name"], "STE-2")
        self.assertEqual(sorted(self.lists), sorted(set(self.lists)), "每类单据只查一次权限")

    def test_void_opens_the_original_document(self):
        found = self.sources.targets([("void", "PUR-1"), ("void", "STE-9"), ("void", "SALE-2")])
        self.assertEqual(found[("void", "PUR-1")], {"doctype": "Purchase Document", "name": "PUR-1"})
        self.assertEqual(found[("void", "STE-9")], {"doctype": "ERP Stock Entry", "name": "STE-9"})
        self.assertEqual(found[("void", "SALE-2")], {"doctype": "ERP Sale", "name": "SALE-2"})

    def test_rows_that_are_not_documents_are_not_openable(self):
        found = self.sources.targets([("opening", "OPN-1"), ("express_sync", None), ("serial_opening", "P1"),
                                      (None, None), ("void", "GONE-1"), ("test", "X")])
        self.assertEqual(found, {})
        self.assertEqual(self.lists, [], "没有单据可开时不查权限")

    def test_documents_the_user_cannot_read_are_not_openable(self):
        self.readable["Purchase Document"] = set()  # 没有采购读权限（或不是本公司）
        found = self.sources.targets([("purchase", "PUR-1"), ("void", "PUR-1"), ("stock_entry", "STE-1")])
        self.assertEqual(list(found), [("stock_entry", "STE-1")])

    def test_a_user_without_the_role_for_a_document_type_still_gets_the_other_rows(self):
        self.no_role = {"Purchase Document", "ERP Sale"}  # 库管：没有采购、收银岗位
        found = self.sources.targets([("purchase", "PUR-1"), ("sale", "SALE-1"), ("stock_entry", "STE-1")])
        self.assertEqual(list(found), [("stock_entry", "STE-1")])
        self.assertEqual(self.lists, ["ERP Stock Entry"])

    def test_attach_fills_each_row_for_the_serial_list(self):
        rows = [{"out_ref_type": "sale", "out_ref": "SALE-1"}, {"out_ref_type": None, "out_ref": None}]
        self.sources.attach(rows, ref_type="out_ref_type", ref_id="out_ref")
        self.assertEqual(rows[0]["open"], {"doctype": "ERP Sale", "name": "SALE-1"})
        self.assertIsNone(rows[1]["open"])

    def test_a_product_origin_opens_the_document_it_came_from(self):
        # 物料来由（12-12）：采购 / 销售自动建的打开那张单，盘点新建的打开那份盘点；手建、导入、同步的不是单据
        self.readable["ERP Stock Count"] = {"STC-1"}
        self.assertEqual(self.sources.origin_target("purchase", "PUR-1"), {"doctype": "Purchase Document", "name": "PUR-1"})
        self.assertEqual(self.sources.origin_target("sales", "SD-1"), {"doctype": "ERP Sales Document", "name": "SD-1"})
        self.assertEqual(self.sources.origin_target("stocktake", "STC-1"), {"doctype": "ERP Stock Count", "name": "STC-1"})
        for origin, name in (("manual", None), ("import", None), ("express", "X"), ("purchase", None), ("stocktake", "STC-9")):
            self.assertIsNone(self.sources.origin_target(origin, name), origin)

    def test_a_product_origin_the_user_cannot_read_is_not_openable(self):
        self.no_role = {"Purchase Document"}
        self.assertIsNone(self.sources.origin_target("purchase", "PUR-1"))
        self.readable["ERP Sales Document"] = set()
        self.assertIsNone(self.sources.origin_target("sales", "SD-1"))

    def test_readable_is_the_shared_check_for_other_openers(self):
        # 收银小票的班次号（12-12）用同一个判断：读得到的才给开
        self.readable["ERP Shift"] = {"SH-1"}
        self.assertEqual(self.sources.readable("ERP Shift", {"SH-1", "SH-2"}), {"SH-1"})
        self.no_role = {"ERP Shift"}
        self.assertEqual(self.sources.readable("ERP Shift", {"SH-1"}), set())

    def test_large_cards_are_queried_in_bounded_chunks(self):
        names = [f"STE-{index}" for index in range(1200)]
        self.readable["ERP Stock Entry"] = set(names)
        found = self.sources.targets([("stock_entry", name) for name in names])
        self.assertEqual(len(found), 1200)
        self.assertEqual(self.lists, ["ERP Stock Entry"] * 3)


if __name__ == "__main__":
    unittest.main()
