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


if __name__ == "__main__":
    unittest.main()
