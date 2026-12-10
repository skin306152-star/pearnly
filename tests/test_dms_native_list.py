"""DMS 原生列表的翻页口径（2026-12-10）：每页 100 行；被对方渲染到一半断掉的页按 4 个 25 行小页重读。

ris 实测：客户列表每页 100 行有 7 页只回 24 行（HTML 不闭合），邮编表一页最后一行只剩半截；
每页 200 / 500 行翻页会提前变短。正常页的 `<div>` 开闭是平衡的（ris / testdms 的客户、员工、
销售列表第一页实测）。夹具只用合成编号，不含真实客户字段。
"""
from __future__ import annotations

from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_dms"))

from pearnly_dms.contracts.native_list import (  # noqa: E402
    NATIVE_LIST_PAGE_SIZE, REFILL_PAGE_SIZE, page_cut, refill_pages,
)


def employee_rows(ids):
    return "dt::" + "".join(
        f'<div data-val="{i}"><div class="detaildata"><p>E{i}</p><p>login{i}</p><p>Name {i}</p></div></div>'
        for i in ids)


def cut(body):
    return body[:body.rindex("<div")] + '<div data-val="x"><div class="detaildata"><p>E'


class NativeListTests(unittest.TestCase):
    def test_constants_and_small_page_numbers(self):
        self.assertEqual((NATIVE_LIST_PAGE_SIZE, REFILL_PAGE_SIZE), (100, 25))
        self.assertEqual(list(refill_pages(1)), [1, 2, 3, 4])
        self.assertEqual(list(refill_pages(3)), [9, 10, 11, 12])
        self.assertEqual(list(refill_pages(1, 25)), [])

    def test_a_whole_page_is_balanced_and_a_cut_page_is_not(self):
        body = employee_rows(range(1, 4))
        self.assertFalse(page_cut(body))
        self.assertTrue(page_cut(cut(body)))
        self.assertFalse(page_cut("ndt::"))


class EmployeeRosterTests(unittest.TestCase):
    def setUp(self):
        from pearnly_dms.masters import employees
        self.employees = employees
        self.ids = list(range(1, 131))

    def client(self, *, cut_small=False):
        calls = []

        def post(path, data):
            size, page = int(data["sdtamt"]), int(data["sdtpage"])
            calls.append((size, page))
            body = employee_rows(self.ids[(page - 1) * size:page * size])
            if (size, page) == (100, 1) or (cut_small and (size, page) == (25, 2)):
                return cut(body)
            return body
        return types.SimpleNamespace(_post_text=post), calls

    def test_a_cut_page_is_reread_in_small_pages(self):
        client, calls = self.client()
        rows = self.employees._fetch_once(client)
        self.assertEqual([row["id"] for row in rows], [str(i) for i in self.ids])
        self.assertEqual(calls, [(100, 1), (25, 1), (25, 2), (25, 3), (25, 4), (100, 2)])

    def test_a_small_page_still_cut_makes_the_roster_unavailable(self):
        client, _ = self.client(cut_small=True)
        self.assertIsNone(self.employees._fetch_once(client))



def sales_rows(ids):
    cells = lambda i: "".join(f"<p>{value}</p>" for value in
                              ("-", "-", f"BK{i:05d}", "d", "c", "t", "a", "m", "w", "f", "s", "x", "e"))
    return "dt::" + "".join(f'<div data-val="{i}"><div class="detaildata">{cells(i)}</div></div>' for i in ids)


class SalesSearchTests(unittest.TestCase):
    """菜单 5 的销售查询：每页 100；半页不能被当成"最后一页"悄悄少给结果。"""

    def setUp(self):
        stubs = {name: types.ModuleType(name) for name in (
            "frappe", "pearnly_dms.ocr.ocr_service", "pearnly_dms.query.query_access", "pearnly_dms.snapshots.store")}
        stubs["pearnly_dms.ocr.ocr_service"].resolve_dms_endpoint = lambda *a: None
        stubs["pearnly_dms.query.query_access"].can_query = lambda *a: True
        guard = patch.dict(sys.modules, stubs)
        guard.start()
        self.addCleanup(guard.stop)
        sys.modules.pop("pearnly_dms.query.sales_readback", None)
        import importlib
        self.sales = importlib.import_module("pearnly_dms.query.sales_readback")
        self.ids = list(range(1, 131))

    def client(self, *, cut_small=False):
        calls = []

        def post(path, data):
            size, page = int(data["sdtamt"]), int(data["sdtpage"])
            calls.append((size, page))
            body = sales_rows(self.ids[(page - 1) * size:page * size])
            if (size, page) == (100, 1) or (cut_small and (size, page) == (25, 3)):
                return cut(body)
            return body
        return types.SimpleNamespace(_post_text=post), calls

    def test_a_cut_page_is_an_error_not_a_short_answer(self):
        # 不拆小页补读：这张表按用户选的列排序，小页与整页顺序对不上时没有原生计数可核对。
        client, calls = self.client()
        with self.assertRaises(Exception) as raised:
            self.sales._field_page(client, "booking_no", "1", "1", "BK", 200, 1)
        self.assertEqual(getattr(raised.exception, "error_code", None), "ERR_DMS_TECHNICAL")
        self.assertEqual(calls, [(100, 1)])

    def test_whole_pages_are_read_at_the_native_page_size(self):
        client, calls = self.client()
        client._post_text = lambda path, data, post=client._post_text: (
            sales_rows(self.ids[(int(data["sdtpage"]) - 1) * 100:int(data["sdtpage"]) * 100]))
        rows, more = self.sales._field_page(client, "booking_no", "1", "1", "BK", 200, 1)
        self.assertEqual(len(rows), 130)
        self.assertFalse(more)

if __name__ == "__main__":
    unittest.main()
