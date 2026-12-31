"""盘点表导入（12-31：线上 883 行等了 68 秒、仓名认不出的整张表一行没进）：整张表认一次码、同一仓名认一次；仓认不出的行不留下刚建的物料；
进度只给发起的本人。逐字段与逐行写相同由实验栈核（docs/work/2026-12-31-count-import-search.md）。

Run with Frappe installed. No Site, Redis or network: database reads are replaced.
"""
import types
import unittest
from decimal import Decimal
from unittest import mock


class CountImport(unittest.TestCase):
    def setUp(self):
        import frappe

        self.frappe = frappe
        self.catalogue = {"A-1": [{"name": "PRD-1"}], "TWICE": [{"name": "PRD-1"}, {"name": "PRD-2"}]}
        self.asked = []

        def candidates_of(values, company, active_only=True):
            values = list(values)
            self.asked.append(values)
            return {value: self.catalogue.get(value, []) for value in values}

        from pearnly_erp_portal.inventory import count_import

        self.module = count_import
        products = [frappe._dict(name="PRD-1", track_serial=0), frappe._dict(name="PRD-2", track_serial=0)]
        for patch in (mock.patch.object(count_import.codes, "candidates_of", candidates_of),
                      mock.patch.object(count_import.frappe, "get_all", lambda _doctype, filters, **_rest: [
                          row for row in products if row.name in filters["name"][1]])):
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_whole_sheet_is_looked_up_at_once(self):
        rows = [{"product_code": "A-1", "barcode": f"N{i}"} for i in range(50)]
        known = self.module.Codes(rows, "CO-1")
        self.assertEqual(len(self.asked), 2)  # 在用的一次、没认到的再连停用的一次
        self.assertEqual({known.product(row).name for row in rows}, {"PRD-1"})

    def test_a_code_several_items_share_is_neither_picked_nor_created(self):
        known = self.module.Codes([{"product_code": "TWICE"}], "CO-1")
        self.assertIsNone(known.product({"product_code": "TWICE"}))
        self.assertFalse(known.unused({"product_code": "TWICE"}))

    def test_a_code_taken_by_an_item_made_on_an_earlier_row_is_read_again(self):
        from pearnly_erp_portal.inventory import count

        known = self.module.Codes([{"barcode": "NEW"}], "CO-1")
        self.assertTrue(known.unused({"barcode": "NEW"}))
        known.created({"name": "PRD-7", "barcode": "NEW"})
        with mock.patch.object(count, "products_of_code", return_value=[{"name": "PRD-7"}]):
            self.assertEqual(known.product({"barcode": "NEW"})["name"], "PRD-7")

    def test_a_warehouse_name_is_resolved_once_and_leaves_no_popup(self):
        calls = []

        def resolve(value, create, company):
            calls.append(value)
            raise self.frappe.ValidationError  # 系统里有这个仓、已停用

        with mock.patch.object(self.module.warehouses, "resolve", resolve), \
                mock.patch.object(self.module.frappe, "clear_last_message") as cleared:
            places = self.module.Places([{"warehouse": "WH-001"}], "WH-1", "CO-1")
            self.assertEqual([places.find("WH-001") for _row in range(9)], [None] * 9)
        self.assertEqual(calls, ["WH-001"])
        cleared.assert_called_once_with()

    def test_the_one_name_a_sheet_uses_that_we_do_not_know_means_the_chosen_warehouse(self):
        known = {"Main": "WH-2"}
        with mock.patch.object(self.module.warehouses, "resolve", lambda value, create, company: known.get(value)), \
                mock.patch.object(self.module.warehouses, "required", lambda value, company: value):
            one = self.module.Places([{"warehouse": "WH-001"}, {"warehouse": ""}], "WH-1", "CO-1")
            self.assertEqual((one.find("WH-001"), one.find("")), ("WH-1", "WH-1"))
            two = self.module.Places([{"warehouse": "WH-001"}, {"warehouse": "Main"}], "WH-1", "CO-1")
            self.assertEqual((two.find("WH-001"), two.find("Main")), (None, "WH-2"))

    def test_the_book_is_the_system_stock_and_the_sheet_number_is_kept_beside_it(self):
        from pearnly_erp_portal.inventory import count

        product = {"name": "PRD-1", "product_name": "SEAL", "code": "A-1", "is_active": 1}
        with mock.patch.object(count, "flt", lambda value, _digits: float(value)):  # 离线没有站点的舍入设置
            values = count._item_values("STC-1", product, "WH-1", 0, sheet_qty=Decimal(23))
            plain = count._item_values("STC-1", product, "WH-1", 5)
        self.assertEqual((values["book_qty"], values["sheet_qty"], values["sheet_set"]), (0, 23, 1))
        self.assertNotIn("sheet_set", plain)

    def _apply(self, rows, places):
        """跑 `apply_import` 的取舍（写库换成记下交给成批写的行）→ (结果, 交去写的, 当场建的)。"""
        from pearnly_erp_portal.inventory import count

        written, made = [], []

        class Batch:
            def __init__(self, _task):
                self.waiting = []

            def add(self, product, warehouse, row):
                self.waiting.append((product["name"], warehouse, row.get("counted_qty")))

            def refusal(self, _warehouse, row):
                return "no such location" if row.get("location") == "X9" else ""

            def write(self):
                written.extend(self.waiting)
                self.waiting = []

        def create(**values):
            made.append(values)
            return {"name": "PRD-9"}

        task = types.SimpleNamespace(name="STC-1", status="Active", warehouse="WH-1")
        database = types.SimpleNamespace(commit=lambda: None, get_value=lambda *_a, **_k: {"name": "PRD-9", "barcode": "NEW"})
        with mock.patch.object(count.guard, "require"), mock.patch.object(count, "_get", return_value=task), \
                mock.patch.object(count.count_state, "lock_task"), mock.patch.object(count, "count_company", return_value="CO-1"), \
                mock.patch.object(count.companies, "unit_tracking", return_value=False), \
                mock.patch.object(count, "create_product_here", create), mock.patch.object(count, "_refresh_totals"), \
                mock.patch.object(count.count_live, "changed"), mock.patch.object(count.frappe, "db", database), \
                mock.patch.object(count.count_import, "Batch", Batch), \
                mock.patch.object(self.module, "Places", lambda *_args: types.SimpleNamespace(find=places.get)):
            return count.apply_import(count="STC-1", rows=rows), written, made

    def test_a_row_whose_warehouse_is_unknown_creates_no_item(self):
        result, written, made = self._apply([{"barcode": "NEW", "product_name": "new", "warehouse": "WH-001"}], {})
        self.assertEqual(result, {"rows": 0, "counted": 0, "problems": [{"row": 2, "reason": "warehouse_not_found", "value": "WH-001"}]})
        self.assertEqual((written, made), ([], []))

    def test_a_row_with_an_unlisted_location_is_reported_and_creates_no_item(self):
        rows = [{"barcode": "NEW", "product_name": "new", "warehouse": "main", "counted_qty": Decimal(1), "location": "X9"},
                {"product_code": "A-1", "warehouse": "main", "counted_qty": Decimal(2)}]
        result, written, made = self._apply(rows, {"main": "WH-1"})
        self.assertEqual(result, {"rows": 1, "counted": 1, "problems": [{"row": 2, "reason": "no such location"}]})
        self.assertEqual((len(written), made), (1, []))

    def test_known_new_and_unknown_rows(self):
        rows = [{"product_code": "A-1", "warehouse": "main", "counted_qty": Decimal(0)},
                {"barcode": "NEW", "product_name": "new", "warehouse": "main"}, {"barcode": "NO-NAME", "warehouse": "main"}]
        result, written, made = self._apply(rows, {"main": "WH-1"})
        self.assertEqual(result, {"rows": 2, "counted": 1, "problems": [{"row": 4, "reason": "code_not_found"}]})
        self.assertEqual(written, [("PRD-1", "WH-1", Decimal(0)), ("PRD-9", "WH-1", None)])
        self.assertEqual(len(made), 1)

    def _held(self, **values):
        held = {"user": "a@x", "status": "running", "done": 3, "total": 9, "at": self.module.time.time(), **values}
        store = {"erp-count-import:job1": held, "erp-count-import:STC-1": "job1"}
        return types.SimpleNamespace(get_value=lambda key, **_: store.get(key))

    def _ask(self, function, *args, cache, user="a@x", alive=True):
        def throw(message, error=self.frappe.ValidationError):
            raise error(message)

        with mock.patch.object(self.module.frappe, "cache", cache), mock.patch.object(self.module.frappe, "throw", throw), \
                mock.patch.object(self.module, "_", str), mock.patch.object(self.module, "is_job_enqueued", return_value=alive), \
                mock.patch.object(self.module.frappe, "session", types.SimpleNamespace(user=user)):
            return function(*args)

    def test_only_the_person_who_started_it_sees_the_progress(self):
        self.assertEqual(self._ask(self.module.state, "job1", cache=self._held()), {"status": "running", "done": 3, "total": 9})
        for user, job in (("b@x", "job1"), ("a@x", "gone")):
            with self.assertRaises(self.frappe.PermissionError):
                self._ask(self.module.state, job, cache=self._held(), user=user)

    def test_an_import_whose_process_died_is_told_as_failed(self):
        old = self.module.time.time() - 60
        self.assertEqual(self._ask(self.module.state, "job1", cache=self._held(at=old))["status"], "running")
        self.assertEqual(self._ask(self.module.state, "job1", cache=self._held(at=old), alive=False)["status"], "failed")
        self.assertEqual(self._ask(self.module.state, "job1", cache=self._held(at=old - 600))["status"], "failed")
        self.assertEqual(self._ask(self.module.state, "job1", cache=self._held(status="queued", at=old - 600))["status"], "queued")

    def test_an_import_that_ends_while_being_asked_about_is_not_told_as_failed(self):
        at = self.module.time.time() - 60
        answers = [{"user": "a@x", "status": status, "done": 9, "total": 9, "at": at} for status in ("running", "done")]
        cache = types.SimpleNamespace(get_value=lambda _key, **_: answers.pop(0))
        self.assertEqual(self._ask(self.module.state, "job1", cache=cache, alive=False)["status"], "done")

    def test_a_count_is_not_finished_or_deleted_while_its_sheet_goes_in(self):
        refuse = self.module.refuse_while_importing
        with self.assertRaises(self.frappe.ValidationError):
            self._ask(refuse, "STC-1", cache=self._held())
        self._ask(refuse, "STC-1", cache=self._held(status="done"))
        self._ask(refuse, "STC-1", cache=self._held(), alive=False)
        self._ask(refuse, "STC-2", cache=self._held())


if __name__ == "__main__":
    unittest.main()
