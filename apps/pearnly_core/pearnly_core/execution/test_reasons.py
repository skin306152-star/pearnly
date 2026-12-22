"""识别没成的原因：码不给人看，记下的一句话原样说（`execution.reasons`）。离线。"""
import unittest
from unittest import mock

from pearnly_core.execution import reasons

WORDS = {"intake.error.workflow_error": "failed, try again", "intake.error.insufficient_balance": "top up",
         "ocr.invalid_pdf": "bad pdf"}


class Reasons(unittest.TestCase):
    def test_codes_become_sentences_and_sentences_stay(self):
        with mock.patch.object(reasons, "_", lambda text: WORDS.get(text, text)):
            self.assertEqual(reasons.text("workflow_error"), "failed, try again")
            self.assertEqual(reasons.text("insufficient_balance"), "top up")
            self.assertEqual(reasons.text("ocr.invalid_pdf"), "bad pdf")
            self.assertEqual(reasons.text("some_new_code"), "failed, try again")
            self.assertEqual(reasons.text("该文件不是采购或销售单据"), "该文件不是采购或销售单据")
            self.assertEqual(reasons.text("This is a credit note."), "This is a credit note.")
            self.assertEqual((reasons.text(""), reasons.text(None), reasons.known("some_new_code")), ("", "", ""))


if __name__ == "__main__":
    unittest.main()
