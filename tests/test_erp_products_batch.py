"""成批新建物料（`products.batch`，01-02「性能与量大」第 2 类）：拿不准的一律不成批建，交回逐件那条路；导入照表里的行号与先后报错。

落库的字段与逐件建逐字段相同、撞码的话与原来一样，由实验栈新旧两版对照核（docs/work/2027-01-02-sheet-imports.md）。
Run with Frappe installed. No Site, Redis or network: database reads and writes are replaced.
"""
import types
import unittest
from unittest import mock


class Batch(unittest.TestCase):
    def setUp(self):
        import frappe
        from pearnly_erp_portal.products import batch

        self.frappe, self.batch = frappe, batch
        self.taken, self.written, self.numbers = set(), [], ["P-000101", "P-000102", "P-000103", "P-000104"]
        self.free, self.released = True, 0

        class Lock:
            acquire = lambda _self: self.free  # noqa: E731

            def release(_self):
                self.released += 1

        database = types.SimpleNamespace(commit=lambda: None, savepoint=lambda _name: None, rollback=lambda **_kw: self.written.clear(),
                                         is_duplicate_entry=lambda error: "Duplicate" in str(error), is_unique_key_violation=lambda _error: False)

        def prepare(_doctype, values, name, express_sync, as_user):
            self.assertFalse(express_sync)
            self.as_user = as_user
            if values.get("unit") == "bad":
                raise frappe.ValidationError("Invalid value")
            return {**values, "name": name}

        for patch in (mock.patch.object(batch, "held", lambda values, owner=None: {batch.fold(v) for v in values if v} & self.taken),
                      mock.patch.object(batch, "_system_codes", lambda count: self.numbers[:count]),
                      mock.patch.object(batch.bulk, "reserve", lambda _doctype, count: [f"PRD-{i}" for i in range(count)]),
                      mock.patch.object(batch.bulk, "prepare", prepare), mock.patch.object(batch.bulk, "write", self.written.extend),
                      mock.patch.object(batch.frappe, "db", database), mock.patch.object(batch.frappe, "clear_messages", lambda: None),
                      mock.patch.object(batch.frappe, "local", types.SimpleNamespace(site="x")),
                      mock.patch.object(batch.frappe, "cache", types.SimpleNamespace(lock=lambda *_a, **_kw: Lock()))):
            patch.start()
            self.addCleanup(patch.stop)

    def made(self, *records, **options):
        return sorted(self.batch.create(list(records), **options))

    def test_plain_rows_are_written_together_with_their_own_code_or_the_next_free_one(self):
        out = self.batch.create([{"product_name": "a", "code": "K-1"}, {"product_name": "b"}, {"product_name": "c"}])
        self.assertEqual([out[i]["code"] for i in range(3)], ["K-1", "P-000101", "P-000102"])
        self.assertEqual(len(self.written), 3)

    def test_a_code_somebody_has_goes_back_to_the_one_by_one_way(self):
        self.taken = {"885"}
        self.assertEqual(self.made({"product_name": "a", "barcode": "885"}, {"product_name": "b", "barcode": "886"}), [1])

    def test_of_two_rows_with_one_code_only_the_first_is_written_here(self):
        rows = [{"product_name": "a", "barcode": "AB-1"}, {"product_name": "b", "internal_code": "ab-1"}, {"product_name": "c", "barcode": "ก็ข"},
                {"product_name": "d", "barcode": "กข"}]
        self.assertEqual(self.made(*rows), [0, 2])

    def test_a_row_that_cannot_go_in_still_holds_its_place_before_later_rows(self):
        self.assertEqual(self.made({"barcode": "885"}, {"product_name": "b", "barcode": "885"}, {"product_name": "c"}), [2])

    def test_a_picture_a_web_address_and_an_invalid_field_are_not_written_here(self):
        self.assertEqual(self.made({"product_name": "a", "image_url": "/files/a.jpg"}, {"product_name": "b", "barcode": "https://x.test/1"},
                                   {"product_name": "c", "unit": "bad"}, {"product_name": "d"}, {"product_name": "  "}, None), [3])

    def test_one_import_at_a_time_looks_up_and_writes_and_the_lock_is_always_given_back(self):
        self.assertEqual(self.made({"product_name": "a"}), [0])
        with mock.patch.object(self.batch.bulk, "write", side_effect=RuntimeError("gone away")), self.assertRaises(RuntimeError):
            self.made({"product_name": "a"})
        self.assertEqual(self.released, 2)
        self.free, self.written = False, []
        self.assertEqual((self.made({"product_name": "a"}), self.written), ([], []))

    def test_too_few_codes_leave_the_rest_to_the_one_by_one_way(self):
        self.numbers = ["P-000101"]
        self.assertEqual(self.made({"product_name": "a"}, {"product_name": "b"}), [0])

    def test_a_new_code_that_a_row_of_the_sheet_uses_is_not_given_out(self):
        out = self.batch.create([{"product_name": "a", "internal_code": "P-000101"}, {"product_name": "b"}])
        self.assertEqual([out[0]["code"], out[1]["code"] if 1 in out else None], ["P-000102", None])

    def test_somebody_else_taking_a_code_meanwhile_sends_the_whole_part_back(self):
        with mock.patch.object(self.batch.bulk, "write", side_effect=RuntimeError("Duplicate entry")):
            self.assertEqual(self.made({"product_name": "a"}, {"product_name": "b"}), [])
        with mock.patch.object(self.batch.bulk, "write", side_effect=RuntimeError("gone away")), self.assertRaises(RuntimeError):
            self.made({"product_name": "a"}, {"product_name": "b"})


class Import(unittest.TestCase):
    """`service.import_products`：哪些行成批、哪些逐件，先后与行号。"""

    def run_import(self, rows, held=(), attempt=lambda function, *args, **kw: function(*args, **kw)):
        import frappe
        from pearnly_core.transaction import conflicts
        from pearnly_erp_portal.products import batch, service

        log, sorts, steps = [], {"old": "CAT-1"}, []

        def create(records, owner=None, as_user=False):
            self.assertTrue(as_user)  # 照导入的人自己的权限写：参考成本等高级别字段不因成批就写得进
            log.append(("batch", len(records)))
            return {index: {} for index, record in enumerate(records) if record.get("product_name") not in held}

        def one(**row):
            log.append(("one", row["product_name"], row.get("category")))
            if row["product_name"] in held:
                raise frappe.ValidationError("This code is already used")

        def ensure(text):
            return sorts.setdefault(text, "CAT-new")

        database = types.SimpleNamespace(commit=lambda: None, rollback=lambda: None)
        with mock.patch.object(service.guard, "require"), mock.patch.object(service, "read_import", return_value=(rows, [{"row": 9, "error": "x"}])), \
                mock.patch.object(service.frappe, "clear_messages", lambda: None), mock.patch.object(service, "_batch_record", lambda row, _sorts: row), mock.patch.object(batch, "create", create), \
                mock.patch.object(batch, "CHUNK", 3), mock.patch.object(conflicts, "attempt", attempt), \
                mock.patch.object(service, "create_product", one), \
                mock.patch.object(service.categories, "find", sorts.get), mock.patch.object(service.categories, "ensure", ensure), \
                mock.patch.object(service.frappe, "db", database), mock.patch.object(service, "_", str):
            return service.import_products(b"", steps.append), log, steps

    def test_only_the_rows_left_over_go_one_by_one_and_errors_name_the_line_of_the_sheet(self):
        rows = [{"row": 2 + i, "product_name": name} for i, name in enumerate("abcde")]
        result, log, steps = self.run_import(rows, held=("b",))
        self.assertEqual(log, [("batch", 3), ("one", "b", None), ("batch", 2)])
        self.assertEqual(result, {"created": 4, "failed": 2, "errors": [{"row": 3, "error": "This code is already used"}, {"row": 9, "error": "x"}]})
        self.assertEqual(steps, [3])

    def test_a_part_that_keeps_running_into_others_goes_one_by_one_instead_of_stopping_the_sheet(self):
        import frappe

        def busy(*_args, **_kw):
            raise frappe.ValidationError("Please try again later")

        result, log, _steps = self.run_import([{"row": 2, "product_name": "a"}, {"row": 3, "product_name": "b"}], attempt=busy)
        self.assertEqual((log, result["created"]), ([("one", "a", None), ("one", "b", None)], 2))

    def test_a_row_sent_back_keeps_the_name_of_its_category(self):
        """逐件那条路按名称认分类：给它单号会新建一个名叫单号的分类。"""
        from pearnly_erp_portal.products import service

        _result, log, _steps = self.run_import([{"row": 2, "product_name": "a", "category": "old"}])
        self.assertEqual(log, [("one", "a", "CAT-1")])
        with mock.patch.object(service, "new_record", lambda **values: values):
            self.assertEqual(service._batch_record({"product_name": "a", "category": "old"}, {"old": "CAT-1"})["category"], "CAT-1")

    def test_a_category_seen_for_the_first_time_is_made_with_its_row_after_the_rows_before_it(self):
        rows = [{"row": 2, "product_name": "a", "category": "old"}, {"row": 3, "product_name": "b"}, {"row": 4, "product_name": "c", "category": "new"},
                {"row": 5, "product_name": "d", "category": "new"}, {"row": 6, "product_name": "e", "category": "new"}]
        result, log, _steps = self.run_import(rows)
        self.assertEqual(log, [("batch", 2), ("one", "c", "CAT-new"), ("batch", 2)])
        self.assertEqual(result["created"], 5)


if __name__ == "__main__":
    unittest.main()
