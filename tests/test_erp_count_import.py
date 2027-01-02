"""盘点表导入（12-31：线上 883 行等了 68 秒、仓名认不出的整张表一行没进）：表就是账本，仓名照记、不丢行；整张表认一次码；上传来的不生成调整单；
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

    def test_a_row_is_what_the_sheet_says(self):
        from pearnly_erp_portal.inventory import count

        product = {"name": "PRD-1", "product_name": "Our name", "code": "P-1", "barcode": "885", "unit": "box", "is_active": 1}
        sheet = {"product_name": "Their name", "internal_code": "T-1", "product_code": "T-9", "unit": "PCS", "warehouse": " WH-001 ",
                 "book_qty": Decimal(23)}
        with mock.patch.object(count, "flt", lambda value, _digits: float(value)):  # 离线没有站点的舍入设置
            row = count._item_values("STC-1", product, "WH-1", 0, sheet=sheet)
            blank = count._item_values("STC-1", product, "WH-1", 7, sheet={"book_qty": None})
        self.assertEqual([row[key] for key in ("product_name", "code", "unit", "barcode", "sheet_warehouse", "book_qty")],
                         ["Their name", "T-1", "PCS", "885", "WH-001", 23])
        self.assertEqual((blank["product_name"], blank["sheet_warehouse"], blank["book_qty"]), ("Our name", None, 0))

    def test_lines_are_one_row_only_when_place_and_unit_are_the_same(self):
        from pearnly_erp_portal.inventory import count

        product = {"name": "PRD-1", "base_unit": "PCS"}
        key = lambda **row: count.sheet_key(product, row)  # noqa: E731
        self.assertEqual(key(warehouse=" A ", unit=""), key(warehouse="A", unit="PCS"))
        self.assertNotEqual(key(warehouse="A", unit="box"), key(warehouse="A", unit="PCS"))
        self.assertNotEqual(key(warehouse="A"), key(warehouse="a"))

    def _apply(self, rows):
        """跑 `apply_import` 的取舍（写库换成记下交给成批写的行）→ (结果, 交去写的, 当场建的)。"""
        from pearnly_erp_portal.inventory import count

        written, made = [], []

        class Batch:
            def __init__(self, _task):
                self.waiting = []

            def add(self, product, row):
                self.waiting.append((product["name"], row.get("warehouse"), row.get("counted_qty")))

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
                mock.patch.object(count.count_import, "create_ahead", return_value={}), mock.patch.object(count.count_import, "Batch", Batch):
            return count.apply_import(count="STC-1", rows=rows), written, made

    def test_no_row_is_lost_for_its_warehouse_name(self):
        rows = [{"product_code": "A-1", "warehouse": "WH-001", "counted_qty": Decimal(0)}, {"product_code": "A-1", "warehouse": "Shed 2"},
                {"barcode": "NEW", "product_name": "new", "warehouse": "nobody knows"}, {"barcode": "NO-NAME", "warehouse": "main"}]
        result, written, made = self._apply(rows)
        self.assertEqual(result, {"rows": 3, "counted": 1, "problems": [{"row": 5, "reason": "code_not_found"}]})
        self.assertEqual(written, [("PRD-1", "WH-001", Decimal(0)), ("PRD-1", "Shed 2", None), ("PRD-9", "nobody knows", None)])
        self.assertEqual(len(made), 1)

    def test_a_count_from_a_sheet_never_becomes_an_adjustment(self):
        from pearnly_erp_portal.inventory import count

        def throw(message, *_args):
            raise self.frappe.ValidationError(message)

        task = self.frappe._dict(status="Closed", from_sheet=1)
        with mock.patch.object(count.guard, "require"), mock.patch.object(count.count_state, "lock_task"), \
                mock.patch.object(count, "_get", return_value=task), mock.patch.object(count, "_", str), \
                mock.patch.object(count.frappe, "throw", throw), mock.patch.object(count.stock_documents, "create_entry") as made:
            with self.assertRaisesRegex(self.frappe.ValidationError, "from an uploaded sheet"):
                count.adjustment_draft("STC-1")
        made.assert_not_called()

    def _held(self, **values):
        held = {"user": "a@x", "status": "running", "done": 3, "total": 9, "at": self.module.time.time(), **values}
        store = {self.module.sheet_import.key("job1"): held, self.module.sheet_import.key("STC-1"): "job1"}
        return types.SimpleNamespace(get_value=lambda key, **_: store.get(key))

    def _ask(self, function, *args, cache, user="a@x", alive=True):
        def throw(message, error=self.frappe.ValidationError):
            raise error(message)

        shared = self.module.sheet_import
        with mock.patch.object(self.module.frappe, "cache", cache), mock.patch.object(self.module.frappe, "throw", throw), \
                mock.patch.object(self.module, "_", str), mock.patch.object(shared, "_", str), \
                mock.patch.object(shared, "is_job_enqueued", return_value=alive), \
                mock.patch.object(self.module.frappe, "session", types.SimpleNamespace(user=user)):
            return function(*args)

    def test_only_the_person_who_started_it_sees_the_progress(self):
        self.assertEqual(self._ask(self.module.sheet_import.state, "job1", cache=self._held()), {"status": "running", "done": 3, "total": 9})
        for user, job in (("b@x", "job1"), ("a@x", "gone")):
            with self.assertRaises(self.frappe.PermissionError):
                self._ask(self.module.sheet_import.state, job, cache=self._held(), user=user)

    def test_an_import_whose_process_died_is_told_as_failed(self):
        old = self.module.time.time() - 60
        self.assertEqual(self._ask(self.module.sheet_import.state, "job1", cache=self._held(at=old))["status"], "running")
        self.assertEqual(self._ask(self.module.sheet_import.state, "job1", cache=self._held(at=old), alive=False)["status"], "failed")
        self.assertEqual(self._ask(self.module.sheet_import.state, "job1", cache=self._held(at=old - 600))["status"], "failed")
        self.assertEqual(self._ask(self.module.sheet_import.state, "job1", cache=self._held(status="queued", at=old - 600))["status"], "queued")

    def test_an_import_that_ends_while_being_asked_about_is_not_told_as_failed(self):
        at = self.module.time.time() - 60
        answers = [{"user": "a@x", "status": status, "done": 9, "total": 9, "at": at} for status in ("running", "done")]
        cache = types.SimpleNamespace(get_value=lambda _key, **_: answers.pop(0))
        self.assertEqual(self._ask(self.module.sheet_import.state, "job1", cache=cache, alive=False)["status"], "done")

    def test_a_count_is_not_used_while_its_sheet_goes_in_nor_after_it_broke_off(self):
        def refuse(loading, deleting=False, **held):
            alive = held.pop("alive", True)
            with mock.patch.object(self.module.frappe, "db", types.SimpleNamespace(get_value=lambda *_args: loading)):
                try:
                    self._ask(lambda: self.module.refuse_while_importing("STC-1", deleting=deleting), cache=self._held(**held), alive=alive)
                except self.frappe.ValidationError as error:
                    return str(error)
            return ""

        self.assertEqual(refuse(1), self.module.IMPORTING)
        self.assertEqual(refuse(1, deleting=True), self.module.IMPORTING)
        self.assertEqual(refuse(1, alive=False), "Import failed")  # 进程半路没了：半张表不能当账本接着盘
        self.assertEqual(refuse(1, deleting=True, alive=False), "")
        self.assertEqual(refuse(0), "")

    def test_a_small_sheet_going_in_is_told_as_going_in(self):
        for since, said in ((self.module.time.time(), self.module.IMPORTING), (self.module.time.time() - 900, "Import failed"), (None, "Import failed")):
            cache = types.SimpleNamespace(get_value=lambda key, _since=since, **_: _since if key == self.module.sheet_import.key("STC-9:since") else None)
            with mock.patch.object(self.module.frappe, "db", types.SimpleNamespace(get_value=lambda *_args: 1)), \
                    self.assertRaisesRegex(self.frappe.ValidationError, said):
                self._ask(self.module.refuse_while_importing, "STC-9", cache=cache)


if __name__ == "__main__":
    unittest.main()
