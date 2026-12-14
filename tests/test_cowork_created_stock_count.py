"""Cowork 写账成功回执里「这张新建了几件库存品」（`push.native.completion.created_stock_count`）：进货与销售的新建都算（12-01）。

只取这个纯函数（模块本身要 frappe），常量照共用层的真值。
"""
import ast
import sys
import unittest
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "apps" / "pearnly_core"))

from pearnly_core.express_rules.push import common  # noqa: E402

SOURCE = root / "apps/pearnly_cowork/pearnly_cowork/push/native/completion.py"


def _count():
    node = next(n for n in ast.parse(SOURCE.read_text(encoding="utf-8")).body
                if isinstance(n, ast.FunctionDef) and n.name == "created_stock_count")
    space = {"common": common}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(SOURCE), "exec"), space)
    return space["created_stock_count"]


class CreatedStockCount(unittest.TestCase):
    def test_a_sale_that_creates_stock_items_counts_like_a_purchase(self):
        count = _count()
        modes = [{"mode": "stock_sale", "created": True}, {"mode": "stock_item", "created": True},
                 {"mode": "stock_sale", "created": False}, {"mode": "non_stock_item", "created": True}, "bad"]
        self.assertEqual(count("legacy", modes), 2)
        self.assertEqual(count("legacy", None), 0)

    def test_other_branches_never_change_the_count(self):
        self.assertEqual(_count()("managed", [{"mode": "stock_sale", "created": True}]), 0)


class WrittenNewParty(unittest.TestCase):
    """12-04 审查（窗口期）：按「新建」写成的对方，收写成回执时把这份账套记成「新建」的同一对方改记成回执带回的码
    （`completion._written_new_party` → 共用 `choices.written_new_party`，ERP 收回执同调），主档读回前的下一张不再新建。"""

    def test_the_remembered_new_is_rewritten_with_the_receipt_code(self):
        import json
        import types
        from unittest import mock

        from pearnly_core.express_rules.push import choices as rules

        node = next(n for n in ast.parse(SOURCE.read_text(encoding="utf-8")).body
                    if isinstance(n, ast.FunctionDef) and n.name == "_written_new_party")
        key = rules.party_subject("purchase", "0105555000011", "00000", "ร้าน A")
        recorded = []
        store = types.SimpleNamespace(remembered=lambda connection, account_set: {"party": {key: rules.NEW}},
                                      record=lambda *args, only_if=None: recorded.append((*args, only_if)))
        package = types.ModuleType("pearnly_cowork.push")
        package.choices = store
        space = {"common": common, "json": json}
        exec(compile(ast.Module(body=[node], type_ignores=[]), str(SOURCE), "exec"), space)
        payload = {"direction": "purchase", "supplier": {"code": "", "confirmed_new": True, "name": "ร้าน A",
                                                         "tax_id": "0105555000011", "branch": "00000"}}
        row = types.SimpleNamespace(connection="C1", account_key="K1", payload_json=json.dumps(payload))
        with mock.patch.dict(sys.modules, {"pearnly_cowork": types.ModuleType("pearnly_cowork"),
                                           "pearnly_cowork.push": package, "pearnly_cowork.push.choices": store}):
            space["_written_new_party"](row, {"meta": {"party_code": "S77"}})
            space["_written_new_party"](row, {"meta": {}})  # 回执没带码：照旧
        # 只在这一项此刻仍是「新建」时改（`push.choices.record` 加锁读出再比，同时来的回执、期间有人改过都不覆盖）
        self.assertEqual(recorded, [("C1", "K1", "party", key, "S77", rules.NEW)])


class WrittenLineAccounts(unittest.TestCase):
    """12-10 用户定（费用科目按「对方 × 品名」记）：写成的进项，每一条直接科目行实际记的科目按行记进这份账套的费用科目记忆
    （`completion._written_line_accounts` → 共用 `choices.written_line_accounts`，ERP 收回执同调；直写、代录同一个回执）。"""

    def test_each_direct_line_is_recorded_by_party_and_item(self):
        import json
        import types
        from unittest import mock

        from pearnly_core.express_rules.push import choices as rules

        node = next(n for n in ast.parse(SOURCE.read_text(encoding="utf-8")).body
                    if isinstance(n, ast.FunctionDef) and n.name == "_written_line_accounts")
        recorded = []
        store = types.SimpleNamespace(record=lambda *args, **kw: recorded.append(args))
        package = types.ModuleType("pearnly_cowork.push")
        package.choices = store
        space = {"json": json}
        exec(compile(ast.Module(body=[node], type_ignores=[]), str(SOURCE), "exec"), space)
        tax = "0105555000011"
        payload = {"direction": "purchase", "doctype": "HP", "account_source": "chosen", "items_account": "5320-01",
                   "supplier": {"code": "S1", "name": "ร้าน A", "tax_id": tax},
                   "items": [{"name": "ค่าขนส่ง", "item_mode": "direct_account"}]}
        row = types.SimpleNamespace(connection="C1", account_key="K1", payload_json=json.dumps(payload))
        with mock.patch.dict(sys.modules, {"pearnly_cowork": types.ModuleType("pearnly_cowork"),
                                           "pearnly_cowork.push": package, "pearnly_cowork.push.choices": store}):
            space["_written_line_accounts"](row)
            space["_written_line_accounts"](types.SimpleNamespace(connection="C1", account_key="", payload_json="{}"))
        self.assertEqual(recorded, [("C1", "K1", "account", rules.item_subject("purchase", tax, "ร้าน A", "ค่าขนส่ง"),
                                     "5320-01", "ร้าน A")])


if __name__ == "__main__":
    unittest.main()
