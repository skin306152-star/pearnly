"""按固定键记一项时别人同一刻先建了同一项（`pearnly_core.transaction.keyed`）：退回这一步之前、按已有的改；别的错照旧。不连库。"""
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "pearnly_core"))
frappe = types.ModuleType("frappe")
frappe.DuplicateEntryError, frappe.UniqueValidationError = type("DuplicateEntryError", (NameError,), {}), type("UniqueValidationError", (Exception,), {})
frappe.db, frappe.local = mock.MagicMock(), types.SimpleNamespace(message_log=["earlier"])
with mock.patch.dict(sys.modules, {"frappe": frappe}):
    import importlib.util

    spec = importlib.util.spec_from_file_location("keyed", Path(__file__).resolve().parents[1] / "apps/pearnly_core/pearnly_core/transaction/keyed.py")
    keyed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(keyed)


class Keyed(unittest.TestCase):
    def setUp(self):
        frappe.db.reset_mock()
        frappe.local.message_log = ["earlier"]

    def test_nothing_in_the_way(self):
        self.assertEqual(keyed.write(lambda taken: ("made", taken)), ("made", False))
        frappe.db.rollback.assert_not_called()

    def test_made_by_someone_else_first(self):
        for error in (frappe.DuplicateEntryError, frappe.UniqueValidationError):
            def change(taken):
                if not taken:
                    frappe.local.message_log.append("already exists")
                    raise error
                return "changed"

            self.assertEqual(keyed.write(change), "changed")
            frappe.db.rollback.assert_called_with(save_point=keyed.SAVEPOINT)  # 只退这一步
            self.assertEqual(frappe.local.message_log, ["earlier"])

    def test_other_errors_and_a_second_failure_are_raised(self):
        for first, second in ((ValueError, None), (frappe.DuplicateEntryError, KeyError)):
            def change(taken):
                raise second if taken else first

            with self.assertRaises(second or first):
                keyed.write(change)


if __name__ == "__main__":
    unittest.main()
