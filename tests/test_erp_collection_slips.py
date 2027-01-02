#!/usr/bin/env python3
"""下载收款凭证（`collection.vouchers`、接口、列表的录入日期条件）：凭证说明、文件名、汇总表与包内一一对得上、取不到就整次不成、
没有符合的不出包、录入日期按整天算。在产品镜像里跑（要 Frappe 与 openpyxl）；取数与取图用替身。
"""
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
import json
from pathlib import Path
import os
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "apps" / app) for app in ("pearnly_core", "pearnly_erp_portal")]
if Path("/home/frappe/frappe-bench/sites").is_dir():
    os.chdir("/home/frappe/frappe-bench/sites")

import frappe  # noqa: E402

from pearnly_core.originals import registered, store  # noqa: E402
from pearnly_erp_portal.collection import api, contracts, records, vouchers as V  # noqa: E402


def row(name, docnum="", cash=0, total=0, status=contracts.WRITTEN, day="2026-12-22"):
    return frappe._dict(name=name, docnum=docnum, cash=cash, transfer=total - cash, discount=0, total=total, status=status, reason="",
                        doc_date=date.fromisoformat(day), creation=datetime(2026, 12, 22, 23, 59, 59), collector="a@x", customer="C01",
                        customer_name="=1+1", invoice_summary="IV1 1.00", source="line", method_summary="SCB", book_label="TEST2")


def pay(amount, voucher=None, role=contracts.TRANSFER, name="SCB"):
    return frappe._dict(prefix="TR", type_name=name, role=role, amount=amount, voucher=voucher)


ROWS = [row("COL1", "RE1", total=100), row("COL2", "RE2", cash=210, total=210), row("COL3", "RE3", cash=20, total=120),
        row("COL4", "RE4", total=300), row("COL5", "", total=50, status=contracts.QUEUED), row("COL6", "", total=70, status=contracts.DRAFT),
        row("COL7", "RE1", total=9), row("COL8", "RE8", total=1000, status=contracts.WITHDRAWN)]
PAYMENTS = {"COL1": [pay(100, "F1")], "COL2": [], "COL3": [pay(100, "F3")],
            "COL4": [pay(200, "F4a"), pay(90, "F4b", name="BBL"), pay(10, role=contracts.DISCOUNT, name="DC")],
            "COL5": [pay(50, "F5")], "COL6": [pay(70)], "COL7": [pay(9, "F7")], "COL8": [pay(1000, "F8")]}
NAMES = {"F1": "RE1.jpg", "F3": "RE3.jpg", "F4a": "RE4-1.jpg", "F4b": "RE4-2.jpg", "F5": "COL5.jpg", "F7": "RE1_2.jpg", "F8": "RE8.jpg"}


INVOICES = {"COL1": [("IV1", date(2026, 12, 1), 150.1, 60.05, "S1"), ("=IV2", None, 39.95, 39.95, "")], "COL2": [("IV3", date(2026, 12, 2), 210, 210, "S2")]}


def invoice_rows(doctype, filters=None, fields=None, **_rest):
    assert doctype == "ERP Collection Invoice"
    return [frappe._dict(zip(fields, (name, *line))) for name in reversed(filters["parent"][1]) for line in INVOICES.get(name, [])]


class Slips(unittest.TestCase):
    def setUp(self):
        frappe.local.lang, frappe.local.flags, frappe.local.message_log = "en", frappe._dict(), []
        frappe.local.response = frappe._dict()
        for target, name, value in (
                (V, "_", lambda text: text), (V, "selected", lambda params=None: (ROWS, PAYMENTS)),
                (V, "display_name", lambda user: user), (V, "display_names", lambda users: {user: user for user in users}),
                (V.frappe, "get_all", invoice_rows), (V.texts, "reason", lambda value: f"said {value}" if value else ""),
                (V.companies, "active_company", lambda: "CO"), (V.records, "mrerp_books", lambda: False),
                (V.frappe, "session", frappe._dict(user="me@x")), (V.frappe, "db", frappe._dict(get_value=lambda *a, **k: "ACME")),
                (V.frappe.utils, "now_datetime", lambda: datetime(2026, 12, 23, 16, 0)),
                (V.frappe.utils, "format_datetime", lambda value, form: str(value)[:16]),
                (V.frappe.utils, "nowdate", lambda: "2026-12-23"), (V.packing.time, "sleep", lambda seconds: None),
                (registered, "entries", lambda files: {file: {"filename": "slip.JPG", "byte_size": 3, "ref": file, "attached_to": (
                    records.DOCTYPE, next((name for name, items in PAYMENTS.items() if any(i.voucher == file for i in items)), None))}
                                                       for file in files})):
            p = patch.object(target, name, value, create=True)
            p.start()
            self.addCleanup(p.stop)
        self.path = os.path.join(tempfile.mkdtemp(), "x.part")
        open(self.path, "wb").close()

    def test_the_sheet_says_the_status_the_list_says(self):
        said = [V._state(frappe._dict(row("C", status=status), reason=reason, withdraw_requested=asked)) for status, reason, asked in (
            (contracts.DRAFT, "", 0), (contracts.QUEUED, "", 0), (contracts.WRITING, "", 1), (contracts.WRITTEN, "", 1),
            (contracts.WITHDRAWN, "", 1))]
        self.assertEqual(said, ["erp.collection.status.draft", contracts.STATUS_WORDS[contracts.QUEUED], contracts.WITHDRAWING,
                                contracts.STATUS_WORDS[contracts.WRITTEN], contracts.STATUS_WORDS[contracts.WITHDRAWN]])

    def pack(self, params=None, more=lambda done=None: True):
        state, done, turns = {}, False, 0
        while not done:
            state, done = V.step({"params": params or {}}, state, self.path, more)
            turns += 1
            self.assertLess(turns, 50)
        return state, zipfile.ZipFile(self.path)

    def book(self, pack):
        from openpyxl import load_workbook
        return load_workbook(BytesIO(pack.read(pack.namelist()[0])))

    def sheet(self, pack):
        return self.book(pack).active

    def lines(self, params=None):
        with patch.object(store, "read", lambda ref: b"x"):
            _state, pack = self.pack(params)
        return {sheet.title: list(sheet.iter_rows(values_only=True)) for sheet in self.book(pack)}

    def test_the_list_has_every_column_the_old_export_had(self):
        failed = row("COL9", total=70, cash=70, status=contracts.FAILED)
        failed.reason = "[X] raw"
        with patch.object(V, "selected", lambda params=None: ([ROWS[0], failed], {"COL1": PAYMENTS["COL1"], "COL9": []})):
            lines = self.lines()["Collection List"]
        start = next(index for index, line in enumerate(lines) if line[0] == "Express No.")
        self.assertEqual(lines[start], ("Express No.", "ID", "Collection Date", "Entry Date", "Collector", "Source", "Customer Code", "Customer Name",
                                        "Invoices", "Cash", "Bank Transfer", "Discount", "Collection Method", "Total", "Slip Count", "File Name",
                                        "Slips", "Status", "Reason", "Account Set"))
        first, second = (dict(zip(lines[start], line)) for line in lines[start + 1:])
        self.assertEqual([first[key] for key in ("Source", "Customer Code", "Collection Method", "Reason", "Account Set")],
                         ["erp.collection.source.line", "C01", "SCB", None, "TEST2"])
        self.assertEqual((second["Status"], second["Reason"]), ("Failed", "said [X] raw"))

    def test_every_invoice_and_every_method_has_its_own_line(self):
        with patch.object(V, "INVOICE_CHUNK", 1):  # 一批一条也不漏、次序同清单
            sheets = self.lines()
        self.assertEqual(list(sheets), ["Collection List", "Invoices", "Payments"])
        self.assertEqual([tuple(str(v)[:10] if isinstance(v, datetime) else v for v in line) for line in sheets["Invoices"]],
                         [("Collection", "Invoice No", "Invoice Date", "Outstanding Amount", "Amount", "Salesman"),
                          ("COL1", "IV1", "2026-12-01", 150.1, 60.05, "S1"), ("COL1", "'=IV2", None, 39.95, 39.95, None),
                          ("COL2", "IV3", "2026-12-02", 210, 210, "S2")])
        self.assertEqual(sheets["Payments"][0], ("Collection", "Prefix", "Collection Method", "Amount"))
        self.assertEqual(sheets["Payments"][1:], [(item.name, one.prefix, one.type_name, one.amount) for item in ROWS for one in PAYMENTS[item.name]])

    def test_a_control_character_does_not_stop_the_archive(self):
        with patch.dict(INVOICES, {"COL1": [("IV1\x0b", None, 1, 1, "S\x001")]}):
            sheets = self.lines()
        self.assertEqual((sheets["Invoices"][1][1], sheets["Invoices"][1][5]), ("IV1", "S1"))

    def test_the_amounts_add_up_to_the_cent(self):
        rows = [row(f"C{n}", cash=0.1, total=0.1) for n in range(3)]
        self.assertEqual(V._by_method(rows, {item.name: [] for item in rows}), [["Cash", 3, 0, Decimal("0.3")]])

    def test_the_status_and_source_picked_are_written_at_the_top(self):
        top = lambda params: {line[0]: line[2] for line in self.lines(params)["Collection List"][:12]}  # noqa: E731
        self.assertEqual([top({})[key] for key in ("Collector", "Status", "Source", "Collections")], ["All", "All", "All", 8])
        picked = top({"status": [contracts.QUEUED, contracts.WRITING], "source": "line"})
        self.assertEqual((picked["Status"], picked["Source"]), ("Entering", "erp.collection.source.line"))  # 同一个词只写一次

    def test_only_what_the_dialog_shows_narrows_the_download(self):
        # 列表上的搜索与筛选不带进来（用户 12-27）；状态、来源只认列表筛选里有的
        shown = {"date_from": "2026-12-22", "status": ["queued", "writing"], "source": "web"}
        self.assertEqual(V.chosen({**shown, "collector": "", "q": "X", "conditions": '[["status","=","failed"]]', "company": "B"}), shown)
        self.assertEqual(V.chosen(None), {})
        for wrong in ({"status": "nope"}, {"status": ["queued", {"a": 1}]}, {"source": "pos"}):
            with self.subTest(wrong=wrong), self.assertRaises(frappe.ValidationError):
                V.chosen(wrong)
        doctype = Path(V.__file__).parents[1] / "pearnly_erp_portal/doctype/erp_collection/erp_collection.json"
        options = {field["fieldname"]: (field.get("options") or "").split("\n") for field in json.loads(doctype.read_text(encoding="utf-8"))["fields"]}
        self.assertEqual((set(options["status"]), set(options["source"])), (set(contracts.STATUS_WORDS), set(contracts.SOURCES)))

    def test_what_is_said_about_each_collection(self):
        notes = {item.name: V.note(item, PAYMENTS[item.name]) for item in ROWS}
        self.assertEqual([notes[name] for name in ("COL1", "COL2", "COL3", "COL6")], [V.ATTACHED, V.CASH_ONLY, V.PARTLY_CASH, V.MISSING])
        self.assertEqual(V.note(row("X"), []), V.NOTHING)  # 全部由减项 / 定金抵掉，不能说成现金
        self.assertEqual(V.note(row("X", total=2), [pay(1, "F"), pay(1)]), V.MISSING)  # 两笔转账缺一张也是缺

    def test_files_are_named_after_the_express_number(self):
        self.assertEqual(V.file_names(ROWS, PAYMENTS, lambda file: ".jpg"), NAMES)
        odd = row("COL9", 'RE/1:*"')
        self.assertEqual(V.file_names([odd], {"COL9": [pay(1, "F")]}, lambda file: ".pdf"), {"F": "RE-1-.pdf"})
        # 「RE4」两张叫 RE4-1、RE4-2；另一条单号恰好就是 RE4-1 的不能盖掉它
        pair = [row("A", "RE4"), row("B", "RE4-1")]
        names = V.file_names(pair, {"A": [pay(1, "a"), pay(1, "b")], "B": [pay(1, "c")]}, lambda file: ".jpg")
        self.assertEqual(len(set(names.values())), 3)

    def test_every_slip_is_in_the_archive_under_the_name_the_sheet_says(self):
        with patch.object(store, "read", lambda ref: ref.encode()):
            state, pack = self.pack({"date_from": "2026-12-14", "date_to": "2026-12-23"})
        self.assertEqual(state["filename"], "Collection Slips_20261214-20261223.zip")
        inside = [name.split("/", 1) for name in pack.namelist()]
        self.assertEqual({folder for folder, _name in inside}, {"Collection Slips_20261214-20261223"})
        self.assertEqual(inside[0][1], "00_Collection List.xlsx")
        self.assertEqual({name: pack.read(f"{folder}/{name}").decode() for folder, name in inside[1:]}, {v: k for k, v in NAMES.items()})
        lines = list(self.sheet(pack).iter_rows(values_only=True))
        start = next(index for index, line in enumerate(lines) if line[0] == "Express No.")
        body = lines[start + 1:]
        self.assertEqual(len(body), len(ROWS))
        self.assertEqual(sorted(name for line in body for name in (line[15] or "").split("\n") if name), sorted(NAMES.values()))
        self.assertEqual(body[0][7], "'=1+1")  # 客户名不能变成公式

    def test_the_top_of_the_sheet_explains_this_download(self):
        with patch.object(store, "read", lambda ref: b"x"):
            _state, pack = self.pack({"date_from": "2026-12-22", "date_to": "2026-12-22", "collector": "a@x"})
        lines = list(self.sheet(pack).iter_rows(values_only=True))
        left = {line[0]: line[2] for line in lines[:12]}
        self.assertEqual((left["Collection Date"], left["Entry Date"], left["Collector"], left["Downloaded By"]),
                         ("2026-12-22", "All", "a@x", "me@x"))
        self.assertEqual((left["Collections"], left["Transfer Slips"], left[V.CASH_ONLY], left[V.MISSING]), (8, 7, 1, 1))
        right = {line[7]: line[8:11] for line in lines[1:9] if line[7]}
        self.assertEqual((right["Cash"], right["SCB"], right["BBL"], right["DC"]), ((2, 0, 230), (6, 5, 529), (1, 1, 90), (1, 0, 10)))
        self.assertEqual((right["Total"], right["Cancelled"]), ((7, 6, 859), (1, 1, 1000)))  # 已取消的不进合计、单列

    def test_dates_are_written_with_a_dash_and_one_day_once(self):
        self.assertEqual([V._span(*pair) for pair in (("a", "b"), ("a", "a"), ("a", None), (None, "b"), (None, None))],
                         ["a - b", "a", "a - …", "… - b", "All"])
        named = [V._label(params) for params in ({"date_from": "2026-12-22", "date_to": "2026-12-22"}, {"entry_from": "2026-12-01"},
                                                  {"entry_to": "2026-12-02"}, {})]
        self.assertEqual([name.rsplit("_", 1)[1] for name in named], ["20261222", "20261201-20261223", "-20261202", "20261223"])

    def test_only_cash_still_gives_the_sheet(self):
        with patch.object(V, "selected", lambda params=None: ([ROWS[1]], {"COL2": []})):
            _state, pack = self.pack()
        self.assertEqual(len(pack.namelist()), 1)

    def test_a_slip_that_cannot_be_read_stops_the_whole_archive_and_says_which(self):
        tries = []

        def read(ref):
            if ref == "F3":
                tries.append(ref)
                raise OSError("gone")
            return b"x"
        with patch.object(store, "read", read), self.assertRaises(frappe.ValidationError) as caught:
            self.pack()
        self.assertIn("RE3", str(caught.exception))
        self.assertEqual(len(tries), 3)

    def test_a_file_that_hangs_on_something_else_is_not_fetched(self):
        # 记录里指着的文件真挂在别的单据上：不能借这个包把它带出去
        asked = []
        with patch.object(registered, "entries", lambda files: {file: {"filename": "x.jpg", "byte_size": 1, "ref": file, "attached_to": (
                "Purchase Document", "PUR-1")} for file in files}), patch.object(store, "read", lambda ref: asked.append(ref) or b"x"), \
                self.assertRaises(frappe.ValidationError):
            self.pack()
        self.assertEqual(asked, [])

    def test_a_step_cut_off_midway_is_written_again_from_its_start(self):
        with patch.object(store, "read", lambda ref: ref.encode()):
            state, _done = V.step({"params": {}}, {}, self.path, lambda: True)
            turns = iter([True, False])
            with patch.object(V, "BATCH_FILES", 2):
                state, done = V.step({"params": {}}, state, self.path, lambda done=None: next(turns))
            self.assertFalse(done)
            saved = json.dumps(state)
            # 接着写时进程没了：目录被盖掉一半，文件尾巴是残的
            with open(self.path, "r+b") as handle:
                handle.seek(state["cut"])
                handle.write(b"garbage" * 500)
            state, done = V.step({"params": {}}, json.loads(saved), self.path, lambda done=None: True)
        self.assertTrue(done)
        pack = zipfile.ZipFile(self.path)
        self.assertIsNone(pack.testzip())
        self.assertEqual({name.split("/")[1]: pack.read(name).decode() for name in pack.namelist()[1:]}, {v: k for k, v in NAMES.items()})
        self.assertEqual(len(pack.namelist()), len(set(pack.namelist())))

    def test_a_short_outage_is_ridden_out(self):
        failed = set()

        def read(ref):
            if ref not in failed:
                failed.add(ref)
                raise OSError("busy")
            return ref.encode()
        with patch.object(store, "read", read):
            _state, pack = self.pack()
        self.assertEqual(len(pack.namelist()), 1 + len(NAMES))

    def test_nothing_matching_makes_no_archive(self):
        from pearnly_core.exports import service, stepped
        with patch.object(V, "total", lambda params, company: 0), patch.object(stepped, "enqueue") as queued:
            self.assertEqual(api.api_collection_slips_download('{"date_from": "2025-01-01"}'), service.EMPTY)  # 弹窗里说
        queued.assert_not_called()

    def test_the_job_carries_its_company_and_checks_it_again(self):
        from pearnly_core.exports import stepped
        with patch.object(V, "total", lambda params, company: 3), patch.object(stepped, "enqueue", return_value="J") as queued:
            self.assertEqual(api.api_collection_slips_download('{"collector": "a@x"}'), {"export_job": "J"})
        self.assertEqual(queued.call_args.kwargs, {"count": "pearnly_erp_portal.collection.vouchers.total",
                                                   "step": "pearnly_erp_portal.collection.vouchers.step",
                                                   "args": {"params": {"collector": "a@x"}, "company": "CO"}})
        # 后台做、下载前再查都按任务里的公司：人切到别家（当前公司 CO）也还是 B；不再能用 B 就拒
        seen = []
        with patch.object(V, "selected", lambda params=None: seen.append(getattr(frappe.local, V.companies._ACTING)[1]) or ([ROWS[1]], {"COL2": []})), \
                patch.object(V.companies, "allowed_companies", lambda user=None: ["CO", "B"]):
            V.step({"params": {}, "company": "B"}, {}, self.path, lambda: True)
            with patch.object(records, "total", lambda params: seen.append(getattr(frappe.local, V.companies._ACTING)[1]) or 1):
                self.assertEqual(V.total({}, company="B"), 1)
        self.assertEqual(seen, ["B", "B"])
        with patch.object(V.companies, "allowed_companies", lambda user=None: ["CO"]), self.assertRaises(frappe.PermissionError):
            V.total({}, company="B")

    def test_large_slips_are_fetched_a_few_at_a_time(self):
        mb = 1024 ** 2
        files = [[str(n), "", "", size * mb] for n, size in enumerate((40, 10, 10, 10, 1, 1, 1, 1, 1, 1, 1, 1))]
        sizes, at = [], 0
        while at < len(files):
            sizes.append(len(V._batch(files, at)))
            at += sizes[-1]
        self.assertEqual(sizes, [1, 2, 8, 1])

    def test_a_hanging_server_is_not_asked_again_and_again(self):
        clock, tries = [0.0], []

        def read(ref):
            tries.append(ref)
            clock[0] += 100
            raise OSError("timed out")
        with patch.object(V.packing.time, "monotonic", lambda: clock[0]), patch.object(V, "selected", lambda params=None: ([ROWS[0]], {"COL1": PAYMENTS["COL1"]})), \
                patch.object(store, "read", read), self.assertRaises(frappe.ValidationError):
            self.pack()
        self.assertEqual(len(tries), 1)


class EntryDate(unittest.TestCase):
    def filters(self, **params):
        with patch.object(records.guard, "scope_filters", lambda doctype: {}), patch.object(records.guard, "require", lambda code: None), \
                patch.object(records.companies, "active_company", lambda: "CO"):
            return records.query(params)[0]

    def test_one_day_is_the_whole_day(self):
        self.assertEqual([item for item in self.filters(entry_from="2026-12-20", entry_to="2026-12-20") if item[0] == "creation"],
                         [["creation", ">=", "2026-12-20"], ["creation", "<=", "2026-12-20 23:59:59.999999"]])

    def test_either_end_may_be_left_open(self):
        self.assertEqual([item[1] for item in self.filters(entry_from="2026-12-20") if item[0] == "creation"], [">="])
        self.assertEqual([item[1] for item in self.filters(date_to="2026-12-20", entry_to="2026-12-20")][1:], ["<=", "<="])
        self.assertEqual(self.filters(), [["company", "=", "CO"]])


if __name__ == "__main__":
    unittest.main()
