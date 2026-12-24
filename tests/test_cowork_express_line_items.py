# Source regression assertions: ec2e5c957e6b; only imports and explicit date/IO injection adapted.
"""Express V1 安全明细抽取 + 对账闸单测(确定性纯函数 · 无 DB/网络)。

钉死:行合计≈税前额才采信(ok);缺品名/金额→incomplete;无行→empty;对不上→mismatch;
逐行四舍五入容差吸收;缺数量默认 1、缺单价由金额反推。绝不为"好看"采信不自洽明细。
"""
from __future__ import annotations
import sys
import unittest
import contextlib
from datetime import date
from decimal import Decimal
from pathlib import Path
from pearnly_core.express_rules.push.common import ITEM_MODE_DIRECT, ITEM_MODE_NONSTOCK, ITEMS_EMPTY, ITEMS_INCOMPLETE, ITEMS_MISMATCH, ITEMS_OK, extract_line_items, sanitize_push_meta

def _fields(items):
    return {'items': items}

class SanitizePushMetaTests(unittest.TestCase):

    def test_keeps_whitelisted_and_drops_unknown(self):
        m = sanitize_push_meta({'companion_version': '1.1.13', 'doc_type': 'sales', 'created_customer': 1, 'written': 1, 'duplicate_skipped': 0, 'tables_written': ['ARTRN', 'STCRD', 'ISVAT'], 'evil': 'x' * 9999})
        self.assertEqual(m['companion_version'], '1.1.13')
        self.assertIs(m['created_customer'], True)
        self.assertIs(m['written'], True)
        self.assertIs(m['duplicate_skipped'], False)
        self.assertEqual(m['tables_written'], ['ARTRN', 'STCRD', 'ISVAT'])
        self.assertNotIn('evil', m)

    def test_non_dict_returns_empty(self):
        self.assertEqual(sanitize_push_meta('nope'), {})
        self.assertEqual(sanitize_push_meta(None), {})

    def test_str_value_length_capped(self):
        m = sanitize_push_meta({'account_dir': 'z' * 500})
        self.assertLessEqual(len(m['account_dir']), 200)

class ExtractLineItemsTests(unittest.TestCase):

    def test_ok_lines_sum_to_base(self):
        items = [{'name': '58AUTOMAT(10/1L)', 'qty': '1', 'price': '170.00', 'subtotal': '170.00'}, {'name': '58หัวเชื้อดีเซล', 'qty': '7', 'price': '33.00', 'subtotal': '231.00'}, {'name': '58น้ำกลั่น', 'qty': '7', 'price': '10.00', 'subtotal': '70.00'}, {'name': '58PERFORMA SEMI', 'qty': '1', 'price': '625.00', 'subtotal': '625.00'}, {'name': '58PTT V-120D', 'qty': '4', 'price': '511.78', 'subtotal': '2045.12'}]
        r = extract_line_items(_fields(items), Decimal('3141.12'))
        self.assertEqual(r['status'], ITEMS_OK)
        self.assertEqual(len(r['items']), 5)
        self.assertEqual(r['line_sum'], '3141.12')
        self.assertEqual(r['items'][0]['name'], '58AUTOMAT(10/1L)')
        self.assertEqual(r['items'][0]['amount'], '170.00')

    def test_a_price_two_decimals_cannot_hold_is_also_given_exact(self):
        """D-53（12-24）：票面 8.125 以前只交 8.12。``unit_price`` 照旧两位（旧版 CC 桌面版只认它），放不下的另带 ``price_exact``。"""
        r = extract_line_items(_fields([{'name': 'A', 'qty': '8', 'price': '8.125', 'subtotal': '65.00'},
                                        {'name': 'B', 'qty': '3', 'subtotal': '10.00'},
                                        {'name': 'C', 'qty': '1', 'price': '5.50', 'subtotal': '5.50'}]), Decimal('80.50'))
        self.assertEqual(r['status'], ITEMS_OK)
        self.assertEqual([(i['unit_price'], i.get('price_exact')) for i in r['items']],
                         [('8.12', '8.125'), ('3.33', '3.33333333'), ('5.50', None)])

    def test_a_spread_line_gets_its_own_exact_price(self):
        """含税单价摊回不含税：单价按摊后的金额重算，不留票面那个。"""
        r = extract_line_items(_fields([{'name': 'A', 'qty': '8', 'price': '13.375', 'subtotal': '107.00'},
                                        {'name': 'B', 'qty': '3', 'price': '35.6667', 'subtotal': '107.00'}]),
                               Decimal('200.00'), total=Decimal('214.00'))
        self.assertEqual([(i['amount'], i['unit_price'], i.get('price_exact')) for i in r['items']],
                         [('100.00', '12.50', None), ('100.00', '33.33', '33.33333333')])

    def test_empty_no_items(self):
        self.assertEqual(extract_line_items({}, Decimal('100'))['status'], ITEMS_EMPTY)
        self.assertEqual(extract_line_items(_fields([]), Decimal('100'))['status'], ITEMS_EMPTY)

    def test_incomplete_line_missing_amount(self):
        items = [{'name': 'A', 'qty': '1', 'price': '50', 'subtotal': '50'}, {'name': 'B'}]
        r = extract_line_items(_fields(items), Decimal('50'))
        self.assertEqual(r['status'], ITEMS_INCOMPLETE)

    def test_incomplete_line_missing_name(self):
        items = [{'name': '', 'qty': '1', 'price': '50', 'subtotal': '50'}]
        self.assertEqual(extract_line_items(_fields(items), Decimal('50'))['status'], ITEMS_INCOMPLETE)

    def test_mismatch_sum_far_from_base(self):
        items = [{'name': 'A', 'qty': '1', 'price': '50', 'subtotal': '50'}]
        r = extract_line_items(_fields(items), Decimal('999.00'))
        self.assertEqual(r['status'], ITEMS_MISMATCH)
        self.assertEqual(r['line_sum'], '50.00')

    def test_rounding_within_tolerance_is_ok(self):
        items = [{'name': 'A', 'qty': '3', 'price': '33.47', 'subtotal': '100.40'}]
        r = extract_line_items(_fields(items), Decimal('100.00'))
        self.assertEqual(r['status'], ITEMS_OK)

    def test_missing_qty_defaults_one(self):
        items = [{'name': 'A', 'price': '100', 'subtotal': '100'}]
        r = extract_line_items(_fields(items), Decimal('100'))
        self.assertEqual(r['status'], ITEMS_OK)
        self.assertEqual(r['items'][0]['qty'], '1.00')

    def test_amount_from_qty_times_price_when_subtotal_missing(self):
        items = [{'name': 'A', 'qty': '4', 'price': '25'}]
        r = extract_line_items(_fields(items), Decimal('100'))
        self.assertEqual(r['status'], ITEMS_OK)
        self.assertEqual(r['items'][0]['amount'], '100.00')

    def test_unit_price_back_derived_when_missing(self):
        items = [{'name': 'A', 'qty': '4', 'subtotal': '100'}]
        r = extract_line_items(_fields(items), Decimal('100'))
        self.assertEqual(r['items'][0]['unit_price'], '25.00')

    def test_item_mode_default_nonstock(self):
        items = [{'name': 'A', 'qty': '1', 'price': '100', 'subtotal': '100'}]
        r = extract_line_items(_fields(items), Decimal('100'))
        self.assertEqual(r['items'][0]['item_mode'], ITEM_MODE_NONSTOCK)

    def test_item_mode_override(self):
        items = [{'name': 'A', 'qty': '1', 'price': '100', 'subtotal': '100'}]
        r = extract_line_items(_fields(items), Decimal('100'), item_mode=ITEM_MODE_DIRECT)
        self.assertEqual(r['items'][0]['item_mode'], ITEM_MODE_DIRECT)

    def test_comma_amounts_parsed(self):
        items = [{'name': 'A', 'qty': '1', 'price': '1,234.00', 'subtotal': '1,234.00'}]
        r = extract_line_items(_fields(items), Decimal('1234.00'))
        self.assertEqual(r['status'], ITEMS_OK)
        self.assertEqual(r['items'][0]['amount'], '1234.00')
if __name__ == '__main__':
    unittest.main(verbosity=2)
