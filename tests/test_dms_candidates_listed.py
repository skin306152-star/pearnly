"""DMS LINE 上相似 / 同名客户列几位（限制整改 M37，12-22）：原来只列 4 位且不说还有，第 5 位起认领不了。

列到 LINE 按钮能放下的 12 位，每位一个按钮，加固定按钮不超过 13 个；再多时末行说明只列了前几位。不连站点、不连 DMS。
"""
import importlib
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "apps/pearnly_dms"), str(ROOT / "apps/pearnly_core")]


class Listed(unittest.TestCase):
    def setUp(self):
        guard = patch.dict(sys.modules)
        guard.start()
        self.addCleanup(guard.stop)
        for name in list(sys.modules):
            if name == "frappe" or name.startswith(("frappe.", "pearnly_core", "pearnly_dms")):
                del sys.modules[name]
        frappe = types.ModuleType("frappe")
        frappe._ = lambda text: text
        sys.modules["frappe"] = frappe
        sys.modules["pearnly_dms.editor.edit_link"] = types.SimpleNamespace(url=lambda *_a, **_k: "")
        texts = types.ModuleType("pearnly_dms.i18n")
        texts.line_lang = lambda: "th"
        texts.t = lambda key, lang=None, **kw: f"{key} {kw['count']}" if "count" in kw else key.rsplit(".", 1)[-1]
        sys.modules["pearnly_dms.i18n"] = texts
        self.cards = importlib.import_module("pearnly_dms.line.cards")
        self.limit = self.cards.CANDIDATES_MAX

    def people(self, count):
        return [{"customer_id": str(n), "cuscode": f"C{n}", "name": "สมชาย", "people_id": "1234567890123"}
                for n in range(1, count + 1)]

    def test_the_same_limit_as_every_other_line_choice(self):
        self.assertEqual(self.limit, importlib.import_module("pearnly_core.line_ui.pick").LIMIT)
        source = (ROOT / "apps/pearnly_dms/pearnly_dms/client/client_intake.py").read_text(encoding="utf-8")
        self.assertIn(f"_NAME_HOLDERS = {self.limit + 1}\n", source)  # 多读一位，卡上才知道没列全

    def test_everyone_up_to_the_limit_can_be_claimed(self):
        for build in (lambda rows: self.cards.candidates_message(rows, "n"),
                      lambda rows: self.cards.name_taken_message(rows, "n", "taken")):
            message = build(self.people(12))
            self.assertEqual(len(message["quickReply"]["items"]), 13)
            self.assertIn("12. C12", message["text"])
            self.assertNotIn("TXT_CANDIDATES_FIRST", message["text"])

    def test_more_than_the_limit_says_so(self):
        message = self.cards.candidates_message(self.people(13), "n")
        self.assertEqual(len(message["quickReply"]["items"]), 13)
        self.assertTrue(message["text"].endswith("TXT_CANDIDATES_FIRST 12"))
        self.assertNotIn("13. C13", message["text"])


if __name__ == "__main__":
    unittest.main()
