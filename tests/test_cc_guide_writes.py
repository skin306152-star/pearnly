"""引导点「确定」时写业务数据的那一次（`pearnly_core.assistant.guide.writes`，12-24）：撞冲突整笔重来；一直撞留在确定那一步。

- 撞一次自动办成，只办成一次；一直撞抛现成的「请稍后重试」，接业务拒绝的地方认得出、原样往外抛（引擎留在确定那一步、答案不清）；
- 产品自己的拒绝照旧接住、退回那一步；
- 各产品引导里写业务数据的调用都经它，接拒绝的地方都先过 ``writes.busy``；物料导入逐行提交、认不出重复，不许包。

    python3 tests/test_cc_guide_writes.py
"""
import re
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))
frappe = types.ModuleType("frappe")
frappe._ = lambda text, *a, **k: text
frappe.ValidationError = type("ValidationError", (Exception,), {})
frappe.QueryDeadlockError = type("QueryDeadlockError", (Exception,), {})
frappe.QueryTimeoutError = type("QueryTimeoutError", (Exception,), {})
frappe.local, frappe.flags = types.SimpleNamespace(message_log=[]), {}
ROLLED = []
frappe.db = types.SimpleNamespace(rollback=lambda: ROLLED.append(1), sql=lambda *a, **k: [(50,)])


def _throw(message, exc=None):
    raise (exc or frappe.ValidationError)(message)


frappe.throw = _throw
sys.modules["frappe"] = frappe
from pearnly_core.assistant.guide import writes  # noqa: E402

ERP, COWORK = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal", ROOT / "apps/pearnly_cowork/pearnly_cowork/assistant/guided"


class Write(unittest.TestCase):
    def _run(self, *errors):
        left, done = list(errors), []

        def save(name, qty=0):
            if left:
                raise left.pop(0)
            done.append((name, qty))
            return "ok"

        with mock.patch("time.sleep"):
            return writes.write(save, "A", qty=2), done

    def test_one_conflict_is_tried_again_and_written_once(self):
        ROLLED.clear()
        self.assertEqual(self._run(frappe.QueryDeadlockError()), ("ok", [("A", 2)]))
        self.assertEqual(len(ROLLED), 1)

    def test_a_conflict_that_never_ends_is_passed_on_as_busy(self):
        for error in (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
            with self.assertRaises(frappe.ValidationError) as caught:
                self._run(*[error()] * 9)
            with self.assertRaises(frappe.ValidationError):
                writes.busy(caught.exception)

    def test_a_refusal_of_the_product_is_left_to_the_guide(self):
        with self.assertRaises(frappe.ValidationError) as caught:
            self._run(frappe.ValidationError("Name is required"))
        self.assertIsNone(writes.busy(caught.exception))


class Declared(unittest.TestCase):
    def test_every_guide_that_writes_lets_busy_through(self):
        for path in (*[ERP / name for name in ("products/guide.py", "masters/guide.py", "masters/guide_company.py", "masters/guide_party.py",
                                               "inventory/guide.py", "inventory/stock_guide.py", "express/guide_pending.py")],
                     *[COWORK / name for name in ("pos.py", "recon.py", "readback.py", "vat.py")]):
            code = path.read_text(encoding="utf-8")
            self.assertIn("writes.write(", code, path.name)
            self.assertIn("writes.busy(error)", code, path.name)

    def test_importing_products_row_by_row_is_never_run_again_as_a_whole(self):
        code = (ERP / "products/guide.py").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"writes\.write\([^\n]*import_products", code))
        self.assertIn(".import_products(content)", code)


if __name__ == "__main__":
    unittest.main()
