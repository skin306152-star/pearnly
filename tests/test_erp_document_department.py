#!/usr/bin/env python3
"""单据上的部门（2026-12-22，`masters.document_department`）离线检查，不连库：Frappe 与账套资料用内存替身。

- 存单：人给的部门要是这家公司启用的（档名或部门编号都认），别家公司 / 停用的拒；单上原来挂着的停用部门照旧留；给空串就是不记；
  没给这一栏才取建议值。
- 建议值：仓库绑定的 → 这类单据的默认部门（几种写法都一样才给）；没报、定不下来、账本里没有了都不给。
- 写账：选了的带账本部门码；清空了预填的写「不记部门」；没有建议又空着的不带。
- 共用写账规则收到的载荷：带码 → ``depcod``；不记 → ``depcod_none``；不带 → 两个键都没有。
"""
from __future__ import annotations

import importlib.util
import pathlib
import sys
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))
MODULE = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/masters/document_department.py"


class Row(dict):
    __getattr__ = dict.get


class Refused(Exception):
    pass


ROWS = []
DATA = {}


def _find(doctype, filters):
    rows = [row for row in ROWS if row["doctype"] == doctype]
    if isinstance(filters, str):
        return [row for row in rows if row["name"] == filters]
    return [row for row in rows if all((row.get(k) in v[1]) if isinstance(v, list) else row.get(k) == v for k, v in filters.items())]


def get_value(doctype, filters, fields="name", as_dict=False):
    row = next(iter(_find(doctype, filters)), None)
    if row is None:
        return None
    return Row({key: row.get(key) for key in fields}) if isinstance(fields, list) else row.get(fields)


def get_all(doctype, filters=None, fields=None, as_list=False, **_):
    rows = _find(doctype, filters or {})
    return [tuple(row.get(key) for key in fields) for row in rows] if as_list else [Row(row) for row in rows]


def throw(message, *_args):
    raise Refused(message)


def load():
    frappe = types.ModuleType("frappe")
    frappe._ = lambda text: text
    frappe.throw, frappe.get_all = throw, get_all
    frappe.db = types.SimpleNamespace(get_value=get_value, exists=lambda doctype, filters: get_value(doctype, filters))
    package = types.ModuleType("pearnly_erp_portal")
    masters = types.ModuleType("pearnly_erp_portal.masters")
    masters.departments = types.SimpleNamespace(DOCTYPE="ERP Department")
    express = types.ModuleType("pearnly_erp_portal.express")
    express.book_match = types.SimpleNamespace(book_for=lambda company, day=None: DATA.get(company) and {"key": company},
                                               data_of=lambda book: DATA[book["key"]])
    express.contracts = types.SimpleNamespace(rows=lambda value: [row for row in value or [] if row.get("code")])
    # 账套资料取部门用法那一段用真代码（其余要连库 / 文件锁，不载入）
    import ast
    source = (MODULE.parents[1] / "express/facts.py").read_text()
    node = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == "departments")
    from pearnly_core.cc_desktop.wire import report_rules
    scope = {"report_rules": report_rules}
    exec(compile(ast.Module([node], []), "facts.py", "exec"), scope)
    express.facts = types.SimpleNamespace(departments=scope["departments"])
    stubs = {"frappe": frappe, "pearnly_erp_portal": package, "pearnly_erp_portal.masters": masters,
             "pearnly_erp_portal.express": express}
    spec = importlib.util.spec_from_file_location("document_department_under_test", MODULE)
    module = importlib.util.module_from_spec(spec)
    return module, spec, stubs


class DocumentDepartment(unittest.TestCase):
    def setUp(self):
        module, spec, stubs = load()
        saved = {name: sys.modules.get(name) for name in stubs}
        sys.modules.update(stubs)

        def restore():
            for name, value in saved.items():
                sys.modules.pop(name, None) if value is None else sys.modules.__setitem__(name, value)
        self.addCleanup(restore)
        spec.loader.exec_module(module)
        self.m = module
        ROWS[:] = [
            {"doctype": "ERP Department", "name": "D1", "company": "A", "department_code": "01", "department_name": "ขาย",
             "express_code": "01", "is_active": 1},
            {"doctype": "ERP Department", "name": "D2", "company": "A", "department_code": "02", "department_name": "คลัง",
             "express_code": "02", "is_active": 1},
            {"doctype": "ERP Department", "name": "D3", "company": "A", "department_code": "03", "department_name": "เก่า",
             "express_code": "03", "is_active": 0},
            {"doctype": "ERP Department", "name": "D9", "company": "B", "department_code": "09", "department_name": "อื่น",
             "express_code": "", "is_active": 1},
            {"doctype": "ERP Warehouse", "name": "W1", "express_code": "01"},
            {"doctype": "ERP Warehouse", "name": "W2", "express_code": "02"},
        ]
        DATA.clear()

    def defaults(self, usage=None, **books):
        """``books``：各本簿的默认部门（ISRUN）；``usage``：近一年各单种各部门几张。"""
        DATA["A"] = {"warehouses": [{"code": "01", "name": "หลัก"}, {"code": "02", "name": "สาขา", "department": "02"}],
                     "departments": [{"code": "01"}, {"code": "02"}],
                     "facts": {"department_books": books, **({"department_usage": usage} if usage else {})}}

    def test_a_given_department_must_be_an_active_one_of_the_same_company(self):
        settle = lambda *a, **k: self.m.settle(*a, **k)["department"]  # noqa: E731
        self.assertEqual(settle("A", "purchase", "D1"), "D1")
        self.assertEqual(settle("A", "purchase", "02"), "D2", "部门编号也认")
        for bad in ("D9", "09", "D3", "没有的"):
            with self.assertRaises(Refused, msg=bad):
                settle("A", "purchase", bad)
        self.assertEqual(settle("A", "purchase", "D3", keep="D3"), "D3", "原单挂着的停用部门照旧留")

    def test_blank_means_none_and_a_missing_field_takes_the_offer(self):
        self.defaults(RR="01", HP="01")
        self.assertIsNone(self.m.settle("A", "purchase", "")["department"])
        self.assertIsNone(self.m.settle("A", "purchase", None)["department"])
        self.assertEqual(self.m.settle("A", "purchase")["department"], "D1")
        self.assertEqual(self.m.settle("A", "purchase", keep="D2")["department"], "D2")

    def test_a_transfer_carries_one_too_with_its_own_book_default(self):
        self.defaults(RL="01")
        self.assertEqual(self.m.settle("A", self.m.kind_of("transfer"))["department"], "D1")
        self.assertEqual(self.m.settle("A", self.m.kind_of("transfer"), "D2")["department"], "D2")
        self.assertIsNone(self.m.settle("A", self.m.kind_of("别的"), "D1")["department"])

    def test_the_offer_comes_from_the_warehouse_then_the_document_type(self):
        self.defaults(RR="01", HP="01", IV="01", HS="02", PI="", OU="01")
        offered = self.m.offered
        self.assertEqual(offered("A", "purchase"), "D1")
        self.assertEqual(offered("A", "purchase", warehouse="W1"), "D1", "没绑部门的仓不影响")
        self.assertEqual(offered("A", "purchase", warehouse="W2"), "D2", "仓库绑定的部门优先")
        self.assertIsNone(offered("A", "sales"), "赊销与现销不一样：不替人猜")
        self.assertIsNone(offered("A", "stock_in"), "用过、定不下来")
        self.assertEqual(offered("A", "stock_out"), "D1", "没报的单别不影响")
        self.assertIsNone(offered("A", "stock_adjust"), "一种都没报")

    def test_a_department_used_all_year_comes_before_the_book_default(self):
        self.defaults(usage={"RR": {"02": 40, "": 5}, "HP": {"02": 3}}, RR="01", HP="01")
        self.assertEqual(self.m.offered("A", "purchase"), "D2", "近一年固定用的")
        for usage in ({"RR": {"02": 5}}, {"RR": {"02": 15, "01": 15}}, {"RR": {"77": 90}}):
            self.defaults(usage=usage, RR="01", HP="01")
            self.assertEqual(self.m.offered("A", "purchase"), "D1", f"没有固定用的照单据簿默认：{usage}")

    def test_books_that_hardly_ever_use_departments_get_none_like_cowork(self):
        """用户 12-22：平时基本不填部门的账套预填「不记部门」，不取单据簿默认；仓库绑了部门的照样先用绑的。"""
        self.defaults(usage={"RR": {"": 100, "02": 3}}, RR="01", HP="01")
        blank = {"department": None, "department_cleared": 1}
        self.assertEqual(self.m.settle("A", "purchase"), blank)
        self.assertEqual(self.m.settle("A", "purchase", ""), blank)
        self.assertEqual(self.m.settle("A", "purchase", "D1"), {"department": "D1", "department_cleared": 0})
        self.assertEqual(self.m.offered("A", "purchase", warehouse="W2"), "D2")

    def test_no_offer_without_ledger_facts_or_when_the_department_is_gone(self):
        self.assertIsNone(self.m.offered("A", "purchase"), "没接账本 / 还没读过")
        self.assertIsNone(self.m.offered("C", "purchase"), "一个部门都没有")
        self.defaults(RR="03", HP="03")
        self.assertIsNone(self.m.offered("A", "purchase"), "账本里没有了的部门不建议")
        DATA["A"] = {"warehouses": [], "facts": {}}
        self.assertIsNone(self.m.offered("A", "purchase"), "旧版 CC 桌面版不报")

    def test_what_goes_to_the_ledger(self):
        from pearnly_core.express_rules.push.choices import DEPARTMENT_NONE
        wire = lambda **doc: self.m.wire(Row(doc))  # noqa: E731
        self.assertEqual(wire(department="D2"), "02")
        self.assertEqual(wire(department="D3"), "", "停用的不带")
        self.assertEqual(wire(department="D9"), "", "自己建的、账本里没有")
        self.assertEqual(wire(department=None, department_cleared=1), DEPARTMENT_NONE)
        self.defaults(RR="01", HP="01")
        self.assertEqual(wire(department=None), "", "存单之后账套资料才读到、那时才有的建议：不算人清空过")

    def test_clearing_counts_only_when_something_was_offered(self):
        self.assertEqual(self.m.settle("A", "purchase", "")["department_cleared"], 0)
        self.defaults(RR="01", HP="01")
        self.assertEqual(self.m.settle("A", "purchase", "")["department_cleared"], 1)
        self.assertEqual(self.m.settle("A", "purchase", "D1")["department_cleared"], 0)
        self.assertEqual(self.m.settle("A", "purchase")["department_cleared"], 0)

    def test_a_document_saved_again_with_its_blank_department_untouched_keeps_what_it_meant(self):
        """12-23 审查：「修改」或再存一张部门空着的单，「明确不记」照原单，不按这一刻有没有建议重算；人这次才清空的照旧按这一刻判。"""
        self.defaults(RR="01", HP="01")  # 原单存的时候还没有建议（空着、不算清空），之后账套才报了默认
        again = self.m.settle("A", "purchase", "", was_cleared=0)
        self.assertEqual((again["department"], again["department_cleared"]), (None, 0))
        DATA.clear()                      # 原单是人清空的，之后建议没了：仍是明确不记
        self.assertEqual(self.m.settle("A", "purchase", None, was_cleared=1)["department_cleared"], 1)
        self.defaults(RR="01", HP="01")
        self.assertEqual(self.m.settle("A", "purchase", "", keep="D1", was_cleared=0)["department_cleared"], 1, "这次才清空")
        self.assertEqual(self.m.settle("A", "purchase", "D2", was_cleared=1)["department_cleared"], 0)
        self.assertEqual(self.m.settle("A", "purchase", was_cleared=0)["department"], "D1", "没给这一栏的照旧取建议")

    def test_labels(self):
        self.assertEqual(self.m.label("D1"), "01 · ขาย")
        self.assertEqual(self.m.label(None), "")
        rows = self.m.attach_names([{"department": "D2"}, {"department": None}])
        self.assertEqual([row["department_name"] for row in rows], ["คลัง", ""])


if __name__ == "__main__":
    unittest.main()
