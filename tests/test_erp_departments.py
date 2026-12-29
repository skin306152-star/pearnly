#!/usr/bin/env python3
"""ERP 部门主档（2026-12-22）的离线检查，不连库：Frappe 用内存替身。

- 账本读回落库（`express.masters._departments`）：按部门码建 / 认领自建的同码 / 改名 / 账本里没有了就停用；结果里没有部门这一键
  （旧版 CC 桌面版、MR.ERP）一条不动；Express 码截到 4 位、MR.ERP 照原样；别家公司的部门不碰。
- 服务（`masters.departments`）：接了账本的公司拒新建；别家公司拒；没有维护权拒；列表在服务端分页与搜索、只回本公司；
  原生权限钩子按公司拦。
- 账本锁（`express.locks`）：读回的部门，账本里有的栏位不能改；自建的照常改。
- CC 工具 `erp_departments`：只读，回网页同一个查询的结果。
"""
from __future__ import annotations

import ast
import importlib.util
import json
import pathlib
import sys
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
ERP = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal"


class Row(dict):
    __getattr__ = dict.get


class Refused(Exception):
    pass


class NotPermitted(Refused):
    pass


class Missing(Refused):
    pass


def function(path, name, namespace):
    """只取一个函数（连同它前面的常量由调用方给）：整份模块要连库，离线只验这一段的行为。"""
    tree = ast.parse(path.read_text())
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    exec(compile(ast.Module([node], []), str(path), "exec"), namespace)
    return namespace[name]


class Table:
    """`tabERP Department` 的内存替身：只做用到的 get_all / exists / count / get_value。"""

    def __init__(self, rows=()):
        self.rows = [Row(row) for row in rows]
        self.next = len(self.rows) + 1

    @staticmethod
    def _match(row, key, want):
        value = row.get(key)
        if isinstance(want, (list, tuple)):
            op, operand = want
            if op == "in":
                return value in operand
            if op == "!=":
                return value != operand
            if op == "like":
                return operand.strip("%").lower() in str(value or "").lower()
            raise AssertionError(op)
        return value == want

    def find(self, filters=None, or_filters=None):
        if isinstance(filters, list):
            filters = {key: (value if op == "=" else [op, value]) for key, op, value in filters}
        out = [row for row in self.rows if all(self._match(row, k, v) for k, v in (filters or {}).items())]
        if or_filters:
            out = [row for row in out if any(self._match(row, k, [op, v]) for k, op, v in or_filters)]
        return out

    def get_all(self, doctype, filters=None, or_filters=None, fields=None, pluck=None, order_by=None, limit_start=0,
                limit_page_length=0, **_):
        rows = sorted(self.find(filters, or_filters), key=lambda row: str(row.get("department_code") or ""))
        rows = rows[limit_start:limit_start + limit_page_length] if limit_page_length else rows[limit_start:]
        return [row[pluck] for row in rows] if pluck else [Row(row) for row in rows]


# ── 账本读回落库 ────────────────────────────────────────────────────────────────
class SyncTests(unittest.TestCase):
    def setUp(self):
        self.table = Table([
            {"name": "DEP-1", "company": "CO-1", "department_code": "01", "department_name": "ขาย", "express_code": "01",
             "ledger": "express", "is_active": 1},
            {"name": "DEP-2", "company": "CO-1", "department_code": "02", "department_name": "เก่า", "express_code": "02",
             "ledger": "express", "is_active": 1},
            {"name": "DEP-3", "company": "CO-1", "department_code": "03", "department_name": "ตั้งเอง", "express_code": None,
             "ledger": None, "is_active": 1},
            {"name": "DEP-9", "company": "CO-2", "department_code": "02", "department_name": "อื่น", "express_code": "02",
             "ledger": "express", "is_active": 1},
        ])
        self.writes = []
        table, writes = self.table, self.writes

        def upsert(doctype, name, values, current=None):
            if name and current is not None and all(str(current.get(k) or "") == str(v or "") for k, v in values.items()):
                return 0
            writes.append((name, dict(values)))
            if name:
                next(row for row in table.rows if row["name"] == name).update(values)
            else:
                table.rows.append(Row({"name": f"DEP-N{len(table.rows)}", **values}))
            return 1

        frappe = types.SimpleNamespace(get_all=table.get_all)
        contracts = types.SimpleNamespace(rows=lambda value: [r for r in value or [] if isinstance(r, dict)
                                                              and str(r.get("code") or "").strip()])
        self.namespace = {"frappe": frappe, "contracts": contracts, "EXPRESS": "express", "DEPARTMENT": "ERP Department",
                          "_upsert": upsert,
                          "_retire": lambda doctype, names, current=None: sum(
                              upsert(doctype, name, {"is_active": 0}, (current or {}).get(name)) for name in names)}
        self.namespace["WAREHOUSE"] = "ERP Warehouse"
        for step in ("_give_way", "_add_named", "_next_named"):
            function(ERP / "express/masters.py", step, self.namespace)   # 换现用账套让出编码那一步（D-260），没换过的什么都不做
        self.sync = function(ERP / "express/masters.py", "_departments", self.namespace)

    def row(self, name):
        return next(row for row in self.table.rows if row["name"] == name)

    def test_builds_claims_renames_and_retires_by_the_ledger_code(self):
        changed = self.sync("CO-1", "BOOK", {"departments": [
            {"code": "01", "name": "ฝ่ายขาย", "short": "ขาย"},      # 改名
            {"code": "03", "name": "ตั้งเอง"},                       # 认领自建的同码
            {"code": "04", "name": "ใหม่"},                          # 新建
        ]})
        self.assertEqual(changed, 4)
        self.assertEqual(self.row("DEP-1")["department_name"], "ฝ่ายขาย")
        self.assertEqual(self.row("DEP-1")["short_name"], "ขาย")
        self.assertEqual((self.row("DEP-3")["express_code"], self.row("DEP-3")["ledger"]), ("03", "express"))
        self.assertEqual(self.row("DEP-2")["is_active"], 0, "账本里没有了：停用，不删")
        made = [row for row in self.table.rows if row["name"].startswith("DEP-N")]
        self.assertEqual([(row["company"], row["department_code"], row["express_book"]) for row in made],
                         [("CO-1", "04", "BOOK")])
        self.assertEqual(self.row("DEP-9")["is_active"], 1, "别家公司的同码部门不碰")

    def test_landing_the_same_result_again_changes_nothing(self):
        data = {"departments": [{"code": "01", "name": "ขาย"}, {"code": "02", "name": "เก่า"}]}
        self.sync("CO-1", "BOOK", data)
        self.writes.clear()
        self.assertEqual(self.sync("CO-1", "BOOK", data), 0)
        self.assertEqual(self.writes, [])

    def test_a_result_without_departments_leaves_everything_alone(self):
        for data in ({}, {"departments": None}):
            self.assertEqual(self.sync("CO-1", "BOOK", data), 0)
        self.assertEqual(self.writes, [])
        self.assertEqual(self.row("DEP-2")["is_active"], 1)

    def test_a_short_name_is_only_written_when_the_reader_gave_one(self):
        self.row("DEP-1")["short_name"] = "เดิม"
        self.sync("CO-1", "BOOK", {"departments": [{"code": "01", "name": "ขาย"}, {"code": "02", "name": "เก่า"}]})
        self.assertEqual(self.row("DEP-1")["short_name"], "เดิม")

    def test_express_codes_are_four_characters_and_mrerp_codes_are_kept(self):
        self.sync("CO-3", "BOOK", {"departments": [{"code": "ABCDEFG", "name": "x"}]})
        self.sync("CO-4", "BOOK", {"departments": [{"code": "ABCDEFG", "name": "x"}]}, "mrerp")
        made = {row["company"]: (row["department_code"], row["ledger"]) for row in self.table.rows
                if row["company"] in ("CO-3", "CO-4")}
        self.assertEqual(made, {"CO-3": ("ABCD", "express"), "CO-4": ("ABCDEFG", "mrerp")})

    def test_a_repeated_code_in_one_result_lands_once(self):
        self.sync("CO-5", "BOOK", {"departments": [{"code": "A", "name": "one"}, {"code": "A", "name": "two"}]})
        self.assertEqual([row["department_name"] for row in self.table.rows if row["company"] == "CO-5"], ["one"])

    def test_apply_lands_departments_with_the_other_masters(self):
        source = (ERP / "express/masters.py").read_text()
        self.assertIn('counts["departments"] = _departments(company, book, data, ledger, landing)', source)


# ── 服务与权限 ──────────────────────────────────────────────────────────────────
class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.table = Table([
            {"name": "DEP-1", "company": "CO-1", "department_code": "01", "department_name": "Sales", "is_active": 1},
            {"name": "DEP-2", "company": "CO-1", "department_code": "02", "department_name": "Accounts", "is_active": 0},
            {"name": "DEP-9", "company": "CO-2", "department_code": "01", "department_name": "Other", "is_active": 1,
             "ledger": "express", "express_code": "01"},
        ])
        self.caps, self.allowed, self.linked, self.inserted = {"company.read", "departments.manage"}, ["CO-1"], set(), []
        self.companies = {"CO-1": Row(express_enabled=0, mrerp_enabled=0), "CO-2": Row(express_enabled=1, mrerp_enabled=0)}
        table, test = self.table, self

        def throw(message, exc=Refused):
            raise exc(message)

        class Doc(Row):
            def insert(self, ignore_permissions=False):
                self["name"] = "DEP-NEW"
                test.inserted.append(Row(self))
                table.rows.append(Row(self))

            def save(self, ignore_permissions=False):
                next(row for row in table.rows if row["name"] == self["name"]).update(self)

            def set(self, key, value):
                self[key] = value

        frappe = types.ModuleType("frappe")
        frappe._ = lambda text: text
        frappe.throw = throw
        frappe.PermissionError, frappe.DoesNotExistError = NotPermitted, Missing
        frappe.whitelist = lambda *a, **k: (lambda fn: fn)
        frappe.session = types.SimpleNamespace(user="u@x")
        frappe.get_all = table.get_all
        frappe.get_doc = lambda *args: Doc(args[0]) if isinstance(args[0], dict) else Doc(
            next(row for row in table.rows if row["name"] == args[1]))
        frappe.db = types.SimpleNamespace(
            exists=lambda doctype, filters: bool(table.find({"name": filters} if isinstance(filters, str) else filters)),
            count=lambda doctype, filters: len(table.find(filters)),
            get_value=lambda doctype, name, field, as_dict=False: test.companies.get(name) if doctype == "ERP Company" else next(
                (row.get(field) for row in table.rows if row["name"] == name), None),
            escape=lambda value: "'" + str(value).replace("'", "''") + "'", commit=lambda: None)

        def document_company(value=None, user=None):
            value = value or "CO-1"
            if value not in test.allowed:
                raise NotPermitted("Not permitted")
            return value

        def require(capability, user=None):
            if capability not in test.caps:
                raise NotPermitted("Not permitted")

        company = types.ModuleType("pearnly_erp_portal.masters.company")
        company.document_company, company.allowed_companies = document_company, lambda user=None: list(test.allowed)
        guard = types.ModuleType("pearnly_erp_portal.access.guard")
        guard.has, guard.require = (lambda capability, user=None: capability in test.caps), require
        push = types.ModuleType("pearnly_erp_portal.express.push")
        push.linked = lambda name: name in test.linked
        packages = {name: types.ModuleType(name) for name in ("pearnly_erp_portal", "pearnly_erp_portal.masters",
                                                               "pearnly_erp_portal.access", "pearnly_erp_portal.express")}
        packages["pearnly_erp_portal.masters"].company = company
        packages["pearnly_erp_portal.access"].guard = guard
        packages["pearnly_erp_portal.express"].push = push
        # 搜索认哪几列由声明给（`search_rules`，真模块）；`link_search.masters` 这里只做「一个词」的那一段
        spec = importlib.util.spec_from_file_location("search_rules_for_departments", ERP / "masters/search_rules.py")
        rules = importlib.util.module_from_spec(spec)
        sys.path.insert(0, str(ROOT / "apps/pearnly_core"))
        try:
            spec.loader.exec_module(rules)
        finally:
            sys.path.remove(str(ROOT / "apps/pearnly_core"))
            for name in [name for name in sys.modules if name == "pearnly_core" or name.startswith("pearnly_core.")]:
                del sys.modules[name]
        link_search = types.ModuleType("pearnly_erp_portal.masters.link_search")

        def masters(doctype, filters, text, *, read=None):
            test.searches.append((doctype, read))
            text = " ".join(str(text or "").split())
            return filters, [[column, "like", rules.pattern(text)] for column in rules.fields(doctype)] if text else None

        link_search.masters, test.searches = masters, []
        packages["pearnly_erp_portal.masters"].link_search = packages[link_search.__name__] = link_search
        filters_module = types.ModuleType("pearnly_core.desk.list_filters")
        filters_module.count = lambda doctype, filters, or_filters=None, ignore_permissions=False: len(
            table.find(filters, or_filters))
        packages["pearnly_core"], packages["pearnly_core.desk"] = (types.ModuleType(n) for n in ("pearnly_core", "pearnly_core.desk"))
        packages["pearnly_core.desk"].list_filters = packages["pearnly_core.desk.list_filters"] = filters_module
        patched = mock.patch.dict(sys.modules, {"frappe": frappe, **packages, company.__name__: company,
                                                guard.__name__: guard, push.__name__: push})
        patched.start()
        self.addCleanup(patched.stop)
        # 归哪种账本管：部门与仓库同一条规则，用真模块（`express.locks.ledger_of`）
        locks = types.ModuleType("pearnly_erp_portal.express.locks")
        exec(compile((ERP / "express/locks.py").read_text(), "locks.py", "exec"), locks.__dict__)
        packages["pearnly_erp_portal.express"].locks = sys.modules[locks.__name__] = locks
        self.module = types.ModuleType("departments_under_test")
        exec(compile((ERP / "masters/departments.py").read_text(), "departments.py", "exec"), self.module.__dict__)
        self.frappe = frappe

    def test_a_company_without_books_builds_its_own(self):
        made = self.module.create_department(company="CO-1", department_code=" 05 ", department_name=" Stores ")
        self.assertEqual(made, {"name": "DEP-NEW"})
        self.assertEqual((self.inserted[0]["company"], self.inserted[0]["department_code"],
                          self.inserted[0]["department_name"], self.inserted[0]["is_active"]), ("CO-1", "05", "Stores", 1))

    def test_a_company_on_books_cannot_build_here(self):
        self.linked.add("CO-1")
        self.companies["CO-1"]["express_enabled"] = 1
        with self.assertRaises(Refused) as caught:
            self.module.create_department(company="CO-1", department_code="05", department_name="Stores")
        self.assertEqual(str(caught.exception), self.module.LEDGER_FIRST)
        # 账本暂时断开、但已有读回的部门：照旧归账本管
        self.allowed.append("CO-2")
        with self.assertRaises(Refused):
            self.module.create_department(company="CO-2", department_code="05", department_name="Stores")
        self.assertEqual(self.inserted, [])

    def test_a_company_that_left_its_books_builds_its_own_again(self):
        self.allowed.append("CO-2")
        self.companies["CO-2"]["express_enabled"] = 0  # 取消接 Express：读回的旧部门还在
        self.assertFalse(self.module.list_departments("CO-2")["managed"])
        self.module.create_department(company="CO-2", department_code="05", department_name="Stores")
        self.assertEqual(len(self.inserted), 1)

    def test_an_mrerp_company_is_managed_before_the_first_read_and_told_to_use_mrerp(self):
        self.companies["CO-1"]["mrerp_enabled"] = 1
        with self.assertRaises(Refused) as caught:
            self.module.create_department(company="CO-1", department_code="05", department_name="Stores")
        self.assertEqual(str(caught.exception), self.module.MRERP_FIRST)
        self.assertEqual(self.inserted, [])

    def test_a_large_page_is_returned_whole(self):
        self.table.rows += [Row(name=f"D{i}", company="CO-1", department_code=f"X{i:04}", is_active=1) for i in range(700)]
        self.assertEqual(len(self.module.list_departments("CO-1", True, 0, 2500)["items"]), 702)

    def test_another_company_and_a_reader_are_refused(self):
        with self.assertRaises(NotPermitted):
            self.module.create_department(company="CO-2", department_code="05", department_name="Stores")
        with self.assertRaises(NotPermitted):
            self.module.update_department("DEP-9", department_name="Mine now")
        self.caps.discard("departments.manage")
        with self.assertRaises(NotPermitted):
            self.module.create_department(company="CO-1", department_code="05", department_name="Stores")
        with self.assertRaises(NotPermitted):
            self.module.update_department("DEP-1", is_active=0)
        self.assertEqual(self.inserted, [])

    def test_ticking_departments_alone_lets_someone_maintain_them(self):
        self.caps = {"company.read", "departments.manage"}
        self.module.update_department("DEP-1", is_active=0, department_name="Sales team")
        row = next(row for row in self.table.rows if row["name"] == "DEP-1")
        self.assertEqual((row["is_active"], row["department_name"]), (0, "Sales team"))

    def test_the_list_is_paged_and_searched_on_the_server_for_one_company(self):
        found = self.module.list_departments("CO-1", True, 0, 1)
        self.assertEqual(([row["name"] for row in found["items"]], found["total"], found["managed"]), (["DEP-1"], 2, False))
        self.assertEqual([row["name"] for row in self.module.list_departments("CO-1", True, 1, 1)["items"]], ["DEP-2"])
        searched = self.module.list_departments("CO-1", True, 0, 50, "accou")
        self.assertEqual(([row["name"] for row in searched["items"]], searched["total"]), (["DEP-2"], 1))
        # 认哪几列走声明里那一份（`link_search.masters`），取数用不看本人权限的那个（范围由公司条件给）
        self.assertEqual(self.searches[-1], ("ERP Department", self.frappe.get_all))
        self.assertEqual(self.module.list_departments("CO-1", False)["total"], 1)
        with self.assertRaises(NotPermitted):
            self.module.list_departments("CO-2")

    def test_native_permission_hooks_follow_the_company(self):
        mine = types.SimpleNamespace(company="CO-1", name="DEP-1", is_new=lambda: False)
        theirs = types.SimpleNamespace(company="CO-2", name="DEP-9", is_new=lambda: False)
        self.assertTrue(self.module.permission(mine, "read"))
        self.assertTrue(self.module.permission(mine, "write"))
        self.assertFalse(self.module.permission(theirs, "read"))
        self.assertEqual(self.module.list_query(), "`tabERP Department`.`company` in ('CO-1')")
        self.assertTrue(self.module.permission("DEP-1", "read"))
        self.assertFalse(self.module.permission("DEP-9", "read"))
        self.caps.discard("departments.manage")
        self.assertTrue(self.module.permission(mine, "read"))
        self.assertFalse(self.module.permission(mine, "write"))
        self.caps.clear()
        self.assertFalse(self.module.permission(mine, "read"))
        self.assertEqual(self.module.list_query(), "1=0")
        self.allowed.clear()
        self.caps.add("company.read")
        self.assertEqual(self.module.list_query(), "1=0")

    def test_the_cc_tool_reads_the_same_list(self):
        packages = sys.modules["pearnly_erp_portal.masters"]
        packages.departments = self.module
        namespace = {"_json": lambda value: json.dumps(value, ensure_ascii=False), "LIST_MAX": 20}
        tool = function(ERP / "masters/cc_tools.py", "departments", namespace)
        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.masters.departments": self.module}):
            out = json.loads(tool({"search": "sal"}))
        self.assertEqual(out, {"total": 1, "kept_in_ledger": False, "departments": [
            {"id": "DEP-1", "code": "01", "name": "Sales", "name_english": "", "short_name": "", "active": True}]})


# ── 账本锁 ──────────────────────────────────────────────────────────────────────
class LockTests(unittest.TestCase):
    def setUp(self):
        frappe = types.ModuleType("frappe")
        frappe._ = lambda text: text

        def throw(message):
            raise Refused(message)
        frappe.throw = throw
        patched = mock.patch.dict(sys.modules, {"frappe": frappe})
        patched.start()
        self.addCleanup(patched.stop)
        self.namespace = {}
        exec(compile((ERP / "express/locks.py").read_text(), "locks.py", "exec"), self.namespace)

    def doc(self, before, **changes):
        class Doc(dict):
            doctype = "ERP Department"
            flags = types.SimpleNamespace(express_sync=False)
            is_new = staticmethod(lambda: False)
            get_doc_before_save = staticmethod(lambda: before)
        return Doc({**before, **changes})

    def test_a_department_read_from_the_books_cannot_be_changed_here(self):
        before = {"department_code": "01", "department_name": "ขาย", "short_name": "ขาย", "name_alt": "", "is_active": 1,
                  "company": "CO-1", "express_code": "01", "ledger": "express"}
        for change in ({"department_name": "x"}, {"department_code": "09"}, {"is_active": 0}, {"short_name": "x"},
                       {"name_alt": "Sales"}, {"express_code": ""}, {"ledger": ""}):
            with self.assertRaises(Refused):
                self.namespace["guard"](self.doc(before, **change))
        self.namespace["guard"](self.doc(before))

    def test_a_department_built_here_stays_editable(self):
        before = {"department_code": "01", "department_name": "Sales", "is_active": 1, "company": "CO-1",
                  "express_code": None}
        self.namespace["guard"](self.doc(before, department_name="Sales team", is_active=0))


class ControllerTests(unittest.TestCase):
    """控制器：页面之外的保存路径（原生接口、导入）同样拦——接账本的公司不能新建、同公司代码不重、不能换归属。"""

    def setUp(self):
        self.managed, self.rows = set(), [Row({"name": "DEP-1", "company": "CO-1", "department_code": "01"})]
        test = self

        def throw(message, exc=Refused):
            raise exc(message)

        frappe = types.ModuleType("frappe")
        frappe._, frappe.throw, frappe.PermissionError = (lambda text: text), throw, NotPermitted
        frappe.db = types.SimpleNamespace(
            exists=lambda doctype, f: any(r["company"] == f["company"] and r["department_code"] == f["department_code"]
                                          and r["name"] != f["name"][1] for r in test.rows),
            get_value=lambda doctype, name, field: next((r[field] for r in test.rows if r["name"] == name), None))
        document = types.ModuleType("frappe.model.document")
        document.Document = type("Document", (), {})
        model = types.ModuleType("frappe.model")
        locks = types.ModuleType("pearnly_erp_portal.express.locks")
        locks.guard = lambda doc: None
        departments = types.ModuleType("pearnly_erp_portal.masters.departments")
        departments.clean_code = lambda value: str(value or "").strip()[:20]
        departments.CODE_TAKEN, departments.ledger_first = "taken", (lambda company: "ledger first")
        departments.NAME_FIELDS = ("department_code", "department_name", "name_alt", "short_name")
        real = {"frappe": frappe, "_": frappe._}  # 「由谁维护」那句用真的 `express.locks.message`
        source = (ERP / "express/locks.py").read_text(encoding="utf-8").replace("import frappe\nfrom frappe import _\n", "")
        exec(compile(source, "locks.py", "exec"), real)
        locks.message = real["message"]
        departments.ledger_managed = lambda company: company in test.managed
        express = types.ModuleType("pearnly_erp_portal.express")
        express.locks = locks
        masters = types.ModuleType("pearnly_erp_portal.masters")
        masters.departments = departments
        patched = mock.patch.dict(sys.modules, {
            "frappe": frappe, "frappe.model": model, "frappe.model.document": document,
            "pearnly_erp_portal": types.ModuleType("pearnly_erp_portal"), "pearnly_erp_portal.express": express,
            "pearnly_erp_portal.express.locks": locks, "pearnly_erp_portal.masters": masters,
            "pearnly_erp_portal.masters.departments": departments})
        patched.start()
        self.addCleanup(patched.stop)
        namespace = {}
        path = ERP / "pearnly_erp_portal/doctype/erp_department/erp_department.py"
        exec(compile(path.read_text(), str(path), "exec"), namespace)
        self.cls = namespace["ERPDepartment"]

    def doc(self, new=True, sync=False, before=None, **values):
        doc = self.cls()
        doc.name, doc.company, doc.department_code, doc.department_name = None, "CO-1", "", ""
        doc.__dict__.update(values)
        doc.flags = types.SimpleNamespace(express_sync=sync)
        doc.is_new = lambda: new
        doc.get = lambda field: doc.__dict__.get(field)
        doc.get_doc_before_save = lambda: Row(before) if before is not None else None
        return doc

    def test_a_company_on_books_takes_new_departments_only_from_the_sync(self):
        self.managed.add("CO-1")
        with self.assertRaises(Refused) as caught:
            self.doc(name="DEP-2", department_code="05", department_name="x").validate()
        self.assertEqual(str(caught.exception), "ledger first")
        self.doc(name="DEP-2", department_code="05", department_name="x", sync=True).validate()

    def test_a_company_on_books_cannot_rename_here_even_what_it_built_before(self):
        was = {"department_code": "01", "department_name": "Stores", "name_alt": "", "short_name": None, "is_active": 1}
        self.managed.add("CO-1")
        for change in ({"department_name": "renamed"}, {"department_code": "09"}, {"name_alt": "Store"},
                       {"short_name": "ST"}):
            with self.assertRaises(Refused) as caught:
                self.doc(new=False, name="DEP-1", before=was, **{"department_code": "01", "department_name": "Stores",
                                                                 "name_alt": "", "short_name": "", **change}).validate()
            self.assertEqual(str(caught.exception), "ledger first")
        # 停用不算改名；账本同步自己写不受限
        self.doc(new=False, name="DEP-1", before=was, department_code="01", department_name="Stores", name_alt="",
                 short_name="", is_active=0).validate()
        self.doc(new=False, sync=True, name="DEP-1", before=was, department_code="01", department_name="renamed").validate()
        # 没接账本的公司照旧能改
        self.managed.clear()
        self.doc(new=False, name="DEP-1", before=was, department_code="01", department_name="renamed").validate()

    def test_a_company_on_books_cannot_delete_a_department(self):
        self.doc(new=False, name="DEP-1", express_code="01").on_trash()  # 没接账本：这里不拦（角色本来就没有删除权）
        self.managed.add("CO-1")
        with self.assertRaises(Refused) as caught:
            self.doc(new=False, name="DEP-1", express_code="01", ledger="express").on_trash()
        self.assertEqual(str(caught.exception), "Maintained in Express")
        with self.assertRaises(Refused) as caught:  # 从 MR.ERP 读回的说 MR.ERP（12-24 D-81）
            self.doc(new=False, name="DEP-1", express_code="01", ledger="mrerp").on_trash()
        self.assertEqual(str(caught.exception), "Maintained in MR.ERP")
        with self.assertRaises(Refused) as caught:
            self.doc(new=False, name="DEP-1", express_code="").on_trash()
        self.assertEqual(str(caught.exception), "ledger first")

    def test_a_code_is_trimmed_and_unique_inside_its_company(self):
        doc = self.doc(name="DEP-2", department_code=" 05 ", department_name=" Stores ")
        doc.validate()
        self.assertEqual((doc.department_code, doc.department_name), ("05", "Stores"))
        with self.assertRaises(Refused):
            self.doc(name="DEP-2", department_code="01", department_name="x").validate()
        self.doc(name="DEP-2", company="CO-2", department_code="01", department_name="x").validate()

    def test_a_department_cannot_move_to_another_company(self):
        with self.assertRaises(NotPermitted):
            self.doc(new=False, name="DEP-1", company="CO-2", department_code="01", department_name="x").validate()


class MenuTests(unittest.TestCase):
    def test_ticking_departments_gives_nothing_but_department_upkeep(self):
        namespace = {}
        exec(compile((ERP / "access/menu.py").read_text(), "menu.py", "exec"), namespace)
        self.assertEqual(namespace["capabilities"]({namespace["role"]("departments")}),
                         {"departments.manage", "company.read"})
        self.assertIn("departments", namespace["NON_BUSINESS"])


if __name__ == "__main__":
    unittest.main()
