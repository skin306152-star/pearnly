"""量大闸门（scripts/check-scale.py）、入口清单（scripts/scale/entries.py）、出表（report.py）与预算骨架（scripts/perf/scale_budget.py）。"""
import importlib.util
import json
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


check = load("check_scale", "scripts/check-scale.py")
report = load("scale_report", "scripts/scale/report.py")
budget = load("scale_budget", "scripts/perf/scale_budget.py")
scale = check.scale

API = '''import frappe
from frappe.utils.background_jobs import enqueue as other
from pearnly_core.exports import service as exports
from .tools import slow, everything as rows_of, parse_sheet


@frappe.whitelist()
def quick(name):
    return frappe.db.get_value("X", name, "title")


@frappe.whitelist()
def reuses_slow(names):
    return slow(names)


@frappe.whitelist()
def whole():
    return rows_of()


@frappe.whitelist()
def by_page(start=0, limit=20):
    return rows_of()


@frappe.whitelist()
def passes_on(**kwargs):
    return page_of(**kwargs)


def page_of(start=0, limit=20):
    return rows_of()


@frappe.whitelist()
def read_sheet(content):
    return parse_sheet(content)


@frappe.whitelist()
def read_sheet_later(content):
    frappe.enqueue("pearnly_core.sample.api.work", job_id="one", timeout=60)
    return safely(parse_sheet, content)


def safely(fn, *args):
    return fn(*args)


def work():
    pass


@frappe.whitelist()
def own_file():
    frappe.local.response.filecontent = b""


@frappe.whitelist()
def shared_file():
    return exports.deliver(count="a", build="b")


def unnamed():
    frappe.enqueue("pearnly_core.sample.api.work_two")


def work_two():
    pass


class Thing:
    @frappe.whitelist()
    def act(self):
        return self.helper()

    def helper(self):
        return [frappe.db.get_value("X", n) for n in self.names]
'''
TOOLS = '''import frappe


def slow(names):
    return [frappe.db.get_value("X", n, "title") for n in names]


def everything():
    return frappe.get_all("X", fields=["name"])


def parse_sheet(content):
    from openpyxl import load_workbook

    return load_workbook(content)
'''


class Repository(unittest.TestCase):
    """真仓库只扫一遍，各条共用。"""

    @classmethod
    def setUpClass(cls):
        cls.found, cls.code = scale.collect()
        cls.ids = {e.id for e in cls.found}
        cls.config = scale.rules()

    def test_every_whitelisted_function_is_listed(self):
        """另数一遍：逐行数装饰器，与清单里的接口数相等。"""
        counted = 0
        for path in (ROOT / "apps").rglob("*.py"):
            parts = path.relative_to(ROOT).parts
            if {"tests", "test", "patches", "node_modules"} & set(parts) or path.name.startswith("test_"):
                continue
            counted += len(re.findall(r"^[ \t]*@frappe\.whitelist\b", path.read_text(encoding="utf-8"), re.M))
        self.assertEqual(counted, sum(1 for e in self.found if e.kind == "api"))

    def test_everything_the_product_map_discovers_is_listed(self):
        import product_map as pm

        self.assertEqual(set(), set(pm.discover(pm.Repo())) - self.ids)

    def test_scheduled_methods_and_tables_are_listed(self):
        for name in ("schedule:pearnly_dms.menu.rich_menu.reconcile", "schedule:pearnly_dms.adapter.nightly_refresh.run",
                     "schedule:pearnly_erp_portal.express.push.poll", "table:ERP Stock Movement", "table:Pearnly Export",
                     "line-webhook:pearnly_dms.line.handlers.handle", "desktop-request:express_masters",
                     "guide:pearnly_erp_portal.inventory.cc_guide:stocktake", "nav:dms:pearnly-records"):
            self.assertIn(name, self.ids)

    def test_each_entry_has_one_class_or_a_written_reason(self):
        self.assertEqual([], [e.id for e in self.found if not e.klass and not e.rule])
        self.assertEqual(set(range(1, 11)), {e.klass for e in self.found} - {0})

    def test_known_entries_land_in_their_class(self):
        klass = {e.id: e.klass for e in self.found}
        for name, expected in {"api:pearnly_erp_portal.inventory.api.api_create_stock_count": 2,
                               "api:pearnly_erp_portal.inventory.api.api_stock_export": 3,
                               "api:pearnly_erp_portal.products.service.api_list_products": 4,
                               "api:pearnly_erp_portal.express.api.retry": 1, "job:pearnly_core.execution.work.run": 5,
                               "api:pearnly_core.assistant.api.send": 6, "ops:deploy.sh": 10, "ops:offsite-backup.sh": 9,
                               "schedule:pearnly_core.execution.work.sweep": 8}.items():
            self.assertEqual(expected, klass[name], name)

    def test_the_rules_that_are_written_are_used(self):
        used = {e.rule for e in self.found}
        self.assertEqual([], [r["why"] for r in self.config["rule"] if r["why"] not in used])

    def test_one_budget_for_each_of_the_ten_classes(self):
        self.assertEqual(list(range(1, 11)), [c["id"] for c in self.config["class"]])
        klass = {e.id: e.klass for e in self.found}
        for item in self.config["class"]:
            with self.subTest(item["id"]):
                limit = item["budget"]
                self.assertEqual(item["id"], klass.get(limit["entry"]), limit["entry"])
                self.assertEqual(sorted(set(item["sizes"])), item["sizes"])
                self.assertEqual(3, len(item["sizes"]))
                self.assertIn(limit["state"], ("draft", "set"))
                self.assertGreater(limit["seconds"], 0)
                if limit["state"] == "set":
                    self.assertTrue(limit.get("method") and limit.get("measured"), "定下来的预算要有跑法和实测来源")

    def test_reports_cover_every_entry_once(self):
        with tempfile.TemporaryDirectory() as folder:
            out = pathlib.Path(folder)
            left, wrong = report.write(out, self.found, self.config, "abc")
            self.assertEqual([], wrong)
            text = "".join(p.read_text(encoding="utf-8") for p in sorted(out.glob("待跑表-*.md")) + [out / "单列.md"])
            rows = re.findall(r"^\|(?: \d+ \|)? `([^`]+)`", text, re.M)
            self.assertEqual(sorted(report.escape(i) for i in self.ids), sorted(rows))
            self.assertEqual(10, len(list(out.glob("待跑表-*.md"))))
            self.assertEqual(3 * sum(1 for e in self.found if e.klass), left)


class Sample(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        base = pathlib.Path(cls.folder.name) / "apps/pearnly_core/pearnly_core/sample"
        base.mkdir(parents=True)
        (base / "__init__.py").write_text("")
        (base / "api.py").write_text(API)
        (base / "tools.py").write_text(TOOLS)
        cls.code = scale.Code(pathlib.Path(cls.folder.name))

        class NoMap:
            discover_endpoints = staticmethod(lambda repo: {})
            caller_index = staticmethod(lambda repo: ({}, []))

        cls.found = scale.endpoints(cls.code, None, NoMap) + scale.jobs(cls.code, None, NoMap)
        for entry in cls.found:
            if entry.function:
                for mark, level in cls.code.reach(entry.function).items():
                    entry.marks.setdefault(mark, level)
                if cls.code.paged(entry.function):
                    entry.marks["paged"] = 0
            entry.klass = 4
        cls.out = {rule: [n.rpartition(".")[2] for n in names] for rule, names in check.violations(cls.found, cls.code).items()}

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def test_a_new_endpoint_calling_an_old_slow_helper_is_reported(self):
        self.assertEqual(["act", "reuses_slow"], sorted(self.out["loop"]))

    def test_paging_parameters_count_also_when_handed_on(self):
        self.assertEqual(["whole"], self.out["list"])

    def test_a_sheet_read_in_the_request_is_reported_unless_a_job_takes_it(self):
        self.assertEqual(["read_sheet"], self.out["import"])
        later = next(e for e in self.found if e.id.endswith(".read_sheet_later"))
        self.assertIn("parse", later.marks)   # 当参数传出去的函数也认得

    def test_a_file_answered_outside_the_shared_export_is_reported(self):
        self.assertEqual(["own_file"], self.out["download"])

    def test_a_job_without_a_name_is_reported(self):
        self.assertEqual(["work_two"], self.out["job"])


class Ratchet(unittest.TestCase):
    def test_a_new_violation_and_a_fixed_leftover_both_fail(self):
        text = "\n".join(check.problems({"loop": ["api:a.new"]}, {"loop": ["api:a.fixed"]}, None))
        self.assertIn("新增［loop］api:a.new", text)
        self.assertIn("已改好还留在名单里［loop］api:a.fixed", text)
        self.assertEqual([], check.problems({"loop": ["api:a.x"]}, {"loop": ["api:a.x"]}, {"loop": ["api:a.x", "api:a.y"]}))

    def test_adding_to_the_list_by_hand_fails(self):
        both = {"loop": ["api:a.old", "api:a.new"]}
        self.assertIn("名单只许减不许加", "\n".join(check.problems(both, both, {"loop": ["api:a.old"]})))

    def test_a_moved_function_is_not_an_addition_but_a_copy_is(self):
        before = {"loop": ["api:a.one.rows"]}
        self.assertEqual([], check.added({"loop": ["api:a.two.rows"]}, before))
        self.assertEqual([("loop", "api:a.two.rows")], check.added({"loop": ["api:a.one.rows", "api:a.two.rows"]}, before))

    def test_a_set_budget_may_only_get_tighter(self):
        def one(seconds, size=100, state="set"):
            return {"class": [{"id": 1, "budget": {"entry": "x", "seconds": seconds, "size": size, "state": state}}]}

        self.assertEqual([], check.loosened(one(4), one(5)))
        self.assertEqual([], check.loosened(one(9), one(5, state="draft")))
        self.assertEqual([], check.loosened(one(9), None))
        for worse in (one(6), one(5, size=50), one(5, state="draft"), {"class": []}):
            self.assertEqual(1, len(check.loosened(worse, one(5))))


class Results(unittest.TestCase):
    def read(self, *lines):
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / report.RESULTS
            path.write_text(report.HEADER + "".join(line + "\n" for line in lines), encoding="utf-8")
            return report.read_results(path)

    def test_the_last_line_of_a_cell_wins(self):
        done, wrong = self.read("api:a\t小\t不通过\t9\t慢\tabc\t01-03", "api:a\t小\t通过\t1.5\t\tabd\t01-04")
        self.assertEqual([], wrong)
        self.assertEqual("通过：1.5 秒", report.cell(done, "api:a", "小"))
        self.assertEqual(report.WAITING, report.cell(done, "api:a", "大"))

    def test_a_pass_needs_seconds_and_a_commit_and_a_skip_needs_a_reason(self):
        done, wrong = self.read("api:a\t小\t通过\t\t读代码一致\tabc\t", "api:a\t中\t通过\t2\t\t\t", "api:a\t大\t没跑到\t\t没有样本\t\t", "api:a\t巨大\t通过\t1\t\tabc\t")
        self.assertEqual(({}, 4), (done, len(wrong)))


    def test_a_skip_says_who_runs_it_when_or_that_it_never_will(self):
        done, wrong = self.read("api:a\t小\t没跑到\t\t没有样本；去处：第 8 类，perf，随文件夹录入\t\t", "api:a\t大\t没跑到\t\t不用跑：上限 10 MB，超出当场拒\t\t")
        self.assertEqual((2, []), (len(done), wrong))


class Written(unittest.TestCase):
    def test_what_people_wrote_for_a_class_stays_after_the_tables_are_made_again(self):
        config = scale.rules()
        with tempfile.TemporaryDirectory() as folder:
            out = pathlib.Path(folder)
            (out / "补充-01.md").write_text("## 指到这一类的缺陷\n\n- D-1\n", encoding="utf-8")
            for _turn in range(2):
                report.write(out, [], config, "abc")
            text = next(out.glob("待跑表-01-*.md")).read_text(encoding="utf-8")
            self.assertEqual((1, True), (text.count("D-1"), text.endswith("- D-1\n")))
            self.assertNotIn("D-1", next(out.glob("待跑表-02-*.md")).read_text(encoding="utf-8"))


class Budget(unittest.TestCase):
    LIMIT = {"size": 100, "seconds": 2, "state": "set", "method": "a.b", "counted": "X"}

    def test_too_slow_is_red_only_once_the_budget_is_set(self):
        run = lambda limit, ms, rows=100: budget.run(limit, lambda m, k: {"ms": ms}, lambda d: rows)[0]  # noqa: E731
        self.assertEqual(budget.PASS, run(self.LIMIT, 1500))
        self.assertEqual(budget.FAIL, run(self.LIMIT, 2500))
        self.assertEqual(budget.DRAFT, run({**self.LIMIT, "state": "draft"}, 2500))
        self.assertEqual(budget.NOT_RUN, run(self.LIMIT, 1, rows=99))
        self.assertEqual(budget.NOT_RUN, run({"size": 1, "seconds": 1, "state": "draft"}, 1))

    def test_not_run_is_never_a_pass(self):
        self.assertEqual([1, 2, 0], [budget.exit_code(r) for r in ([budget.FAIL, budget.NOT_RUN], [budget.PASS, budget.NOT_RUN], [budget.PASS])])


if __name__ == "__main__":
    unittest.main()
