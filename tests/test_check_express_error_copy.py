# -*- coding: utf-8 -*-
"""CC 桌面版错误码四语词条闸门（scripts/check-express-error-copy.py）：认得出两种写法的码，缺 ERP / Cowork 任一边就拦。"""
import importlib.util
import pathlib
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("check_express_error_copy", ROOT / "scripts" / "check-express-error-copy.py")
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)

HEAD = "en\tzh\tth\tja\tkey\n"


class ExpressErrorCopyGateTest(unittest.TestCase):
    def _tree(self, source, erp, cowork, pending="CODES = {\"PERIOD_LOCKED\": \"express.reason.periodLocked\"}\n"):
        root = pathlib.Path(tempfile.mkdtemp())
        files = {"companion/src/companion/worker.py": source, gate.ERP_TSV: HEAD + erp, gate.COWORK_TSV: HEAD + cowork,
                 gate.ERP_PENDING: pending}
        for path, text in files.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text, encoding="utf-8")
        return str(root)

    def test_codes_from_constants_and_ack_calls(self):
        root = self._tree('ERR_X = "ALPHA"\nqc.ack_failure(t, "m", error_code="beta_code")\n', "", "")
        self.assertEqual(set(gate.codes(root)), {"ALPHA", "beta_code"})

    def test_missing_either_side_fails(self):
        root = self._tree('ERR_X = "ALPHA"\n', "a\tb\tc\td\texpress.error.ALPHA\n", "")
        self.assertEqual([where.split(": ")[1] for _code, _src, where in gate.missing(root)], ["intake.error.ALPHA"])

    def test_lowercase_cowork_key_and_erp_alias_pass(self):
        root = self._tree('ERR_X = "PERIOD_LOCKED"\nERR_Y = "ENTRY_NOT_BALANCED"\n',
                          "a\tb\tc\td\texpress.error.ENTRY_NOT_BALANCED\n",
                          "a\tb\tc\td\tintake.error.period_locked\na\tb\tc\td\tintake.error.entry_not_balanced\n")
        self.assertEqual(gate.missing(root), [])

    def test_incomplete_translation_fails(self):
        root = self._tree('ERR_X = "ALPHA"\n', "a\tb\t\td\texpress.error.ALPHA\n", "a\tb\tc\td\tintake.error.ALPHA\n")
        self.assertEqual(len(gate.missing(root)), 1)

    def test_repository_passes(self):
        self.assertEqual(gate.missing(), [])


if __name__ == "__main__":
    unittest.main()
