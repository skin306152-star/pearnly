"""保存时记录已被别人改过：换成现成的四语句子，保存与重来的行为不变（`pearnly_core.desk.save_conflict`，12-24）。

    python3 tests/test_save_conflict_words.py
"""
import csv
import importlib
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))
ENGLISH = "Error: PRD-1 (ERP Product) has been modified after you have opened it (a, b). Please refresh to get the latest document."

frappe = types.ModuleType("frappe")
frappe.ValidationError = type("ValidationError", (Exception,), {})
frappe.TimestampMismatchError = type("TimestampMismatchError", (frappe.ValidationError,), {})
frappe.QueryDeadlockError = type("QueryDeadlockError", (Exception,), {})
frappe._ = lambda text, *a, **k: "记录已被修改，请重新加载后再保存。" if text.startswith("The record changed") else text
frappe._dict = dict
frappe.local, frappe.flags = types.SimpleNamespace(message_log=[]), {}


class Flags(dict):
    __setattr__ = dict.__setitem__


frappe.flags = Flags()


class Document:
    clash, calls = False, 0

    def check_if_latest(self):
        Document.calls += 1
        if self.clash:
            error = frappe.TimestampMismatchError(ENGLISH)
            setattr(error, "__frappe_exc_id", "E1")
            frappe.local.message_log.append({"message": "<b>x</b>" + ENGLISH, "raise_exception": 1, "__frappe_exc_id": "E1"})
            frappe.flags.error_message = ENGLISH
            raise error
        return "checked"


# 真框架里这个方法在 frappe/model/document.py：整笔重来按调用栈认它
Document.check_if_latest.__code__ = Document.check_if_latest.__code__.replace(co_filename="/x/frappe/model/document.py")
model, module = types.ModuleType("frappe.model"), types.ModuleType("frappe.model.document")
module.Document = Document
sys.modules.update({"frappe": frappe, "frappe.model": model, "frappe.model.document": module})
words = importlib.import_module("pearnly_core.desk.save_conflict")
from pearnly_core.transaction import conflicts  # noqa: E402


class Words(unittest.TestCase):
    def setUp(self):
        words.plain_words()
        words.plain_words()  # 每个请求都调：只包一次
        frappe.local.message_log = [{"message": "earlier"}]
        Document.calls = 0

    def test_a_save_that_does_not_clash_is_untouched(self):
        self.assertEqual((Document().check_if_latest(), Document.calls), ("checked", 1))
        self.assertEqual(frappe.local.message_log, [{"message": "earlier"}])

    def test_a_clash_keeps_its_kind_and_says_the_words_we_have(self):
        doc = Document()
        doc.clash = True
        try:   # 不用 assertRaises：它会清掉调用栈，而整笔重来要按调用栈认
            doc.check_if_latest()
            self.fail("no clash")
        except frappe.TimestampMismatchError as error:
            clash, again = error, conflicts.is_conflict(error)
        said = "记录已被修改，请重新加载后再保存。"
        self.assertEqual((str(clash), frappe.local.message_log[-1]["message"], frappe.flags.get("error_message")), (said, said, said))
        self.assertEqual((len(frappe.local.message_log), frappe.local.message_log[0]), (2, {"message": "earlier"}))
        self.assertTrue(again)   # 整笔重来照样认得出

    def test_a_product_that_says_it_in_its_own_words_is_not_reworded(self):
        own = frappe.TimestampMismatchError("The push record has changed. Reload and try again.")
        self.assertFalse(conflicts.is_conflict(own))
        self.assertEqual(str(own), "The push record has changed. Reload and try again.")

    def test_every_request_and_job_has_it_and_all_four_languages_exist_on_every_site(self):
        hooks = (ROOT / "apps/pearnly_core/pearnly_core/hooks.py").read_text(encoding="utf-8")
        self.assertEqual(hooks.count('"pearnly_core.desk.save_conflict.plain_words"'), 2)
        for lang in ("zh", "th", "ja"):
            with (ROOT / f"apps/pearnly_core/pearnly_core/translations/{lang}.csv").open(encoding="utf-8") as found:
                rows = {row[0]: row[1] for row in csv.reader(found) if len(row) > 1}
            self.assertTrue(rows.get(words.CHANGED) and rows[words.CHANGED] != words.CHANGED, lang)


if __name__ == "__main__":
    unittest.main()
