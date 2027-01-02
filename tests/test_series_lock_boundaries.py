"""取号等锁的两条边界（主会话 12-02）：

1. 预留号段只给内部编号（库存单 / 流水的文档名，留空号可接受）；对外单据号（IR / IS / TF / IA / 采购 / 销售…）照旧在本单事务里
   由 ``numbering.allocate`` 连续发，不预留、不跳号。
2. 物料自动编码的自用计数器第一次用时从已有最大号接上：含手工录过的更大编码；别的格式的旧编码（``P00012``、``PRD-9``）不算号、
   也不会和新号撞（新号只有 ``P-`` 加六位数字一种形状）。真实站点上的核对：``scripts/regression/product_code_counter_check.py``。
"""
import ast
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
ERP = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal"


def function(path, name):
    source = path.read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return ast.get_source_segment(source, node)
    raise AssertionError(f"{name} not in {path}")


class ExternalNumbersAreNeverReserved(unittest.TestCase):
    def test_only_internal_numbers_can_be_reserved_aside(self):
        bulk = (ERP / "express/bulk.py").read_text(encoding="utf-8")
        self.assertIn('RESERVABLE = ("ERP Stock Entry", "ERP Stock Movement", "ERP Serial No", "ERP Serial Movement")', bulk)
        self.assertIn("if doctype not in RESERVABLE:", function(ERP / "express/bulk.py", "reserve_aside"))

    def test_every_caller_reserves_a_document_name_or_a_movement_name_only(self):
        calls = []
        for path in (ROOT / "apps").rglob("*.py"):
            for line in path.read_text(encoding="utf-8").splitlines():
                if "def reserve_aside(" not in line:
                    calls += [(path.name, match) for match in re.findall(r"reserve_aside\(([^,)]+)", line)]
        self.assertEqual(sorted(calls), [("documents.py", "DOCTYPE"), ("documents.py", "stock.MOVEMENT"), ("serials.py", "doctype")])

    def test_units_reserve_their_record_names_and_nothing_printed_on_a_document(self):
        self.assertIn("for doctype in (DOCTYPE, MOVEMENT):\n            bulk.hold(doctype, bulk.reserve_aside(doctype, len(units)))",
                      function(ERP / "inventory/serials.py", "_turn_on"))

    def test_the_document_number_is_still_allocated_in_the_documents_own_transaction(self):
        create = function(ERP / "inventory/documents.py", "create_entry")
        self.assertIn("doc_no = numbering.allocate(direction=direction", create)
        self.assertLess(create.index("doc_no = numbering.allocate("), create.index("bulk.reserve_aside("))
        numbering = (ERP / "numbering/service.py").read_text(encoding="utf-8")
        for aside in ("reserve_aside", "counter_aside", "_aside_connection", "get_db("):
            self.assertNotIn(aside, numbering)
        allocate = function(ERP / "numbering/service.py", "allocate")
        self.assertIn("for update", allocate)          # 本单事务里加锁连续发
        self.assertNotIn("commit", allocate)            # 不另提交（失败随本单回滚，不跳号）


class ProductCodesContinueFromTheLargestExisting(unittest.TestCase):
    def setUp(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("product_contracts", ERP / "products/contracts.py")
        self.contracts = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(self.contracts)
        except ImportError:
            self.skipTest("products.contracts needs the bench")

    def test_the_floor_counts_hand_typed_larger_codes_and_skips_other_formats(self):
        existing = ["P-000041", "P-009000", "P00012", "PRD-99999", "P-12", "p-999999", "", None]
        self.assertEqual(self.contracts.next_code(existing), "P-009001")
        self.assertEqual(self.contracts.code_number("P-009001"), 9001)
        self.assertEqual(self.contracts.code_number("P00012"), 0)
        self.assertEqual(self.contracts.code_of(9002), "P-009002")

    def test_allocation_takes_the_counter_above_that_floor_and_still_skips_codes_in_use(self):
        allocate = function(ERP / "products/service.py", "_allocate_code")
        self.assertIn("contracts.code_of(highest_code() + 1)", allocate)   # 全租户的 P- 号都算进下限，在库里算
        self.assertNotIn("express_company", function(ERP / "products/service.py", "highest_code"))
        self.assertIn("bulk.counter_aside(CODE_COUNTER, floor=contracts.code_number(candidate) - 1)", allocate)
        self.assertIn('not codes.holders(candidate) and not frappe.db.exists(DOCTYPE, {"code": candidate})', allocate)
        counter = function(ERP / "express/bulk.py", "counter_aside")
        self.assertIn("number = max(int(row[0][0] or 0), int(floor or 0)) + count", counter)


if __name__ == "__main__":
    unittest.main()
