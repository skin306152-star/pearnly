"""`measure-ocr-work.py`：只读、有时限、不带内容；容器读不成要说出来（SQL 本身在 `scripts/test-growth-cleanup-native.py` 用真库跑）。"""
import contextlib
import importlib.util
import io
import types
import unittest
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location("measure_ocr_work", Path(__file__).resolve().parent / "measure-ocr-work.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class Measure(unittest.TestCase):
    def test_it_only_reads_and_every_query_has_a_time_limit(self):
        self.assertIn("SET SESSION TRANSACTION READ ONLY", module.READER)
        self.assertIn("max_statement_time = 60", module.READER)
        for query in module.QUERIES.values():
            self.assertTrue(query.startswith("SELECT"))
            self.assertNotRegex(query, r"(?i)\b(update|insert|delete|alter|optimize)\b")
        self.assertNotIn("reference", " ".join(module.QUERIES.values()))

    def test_a_container_that_cannot_be_read_is_reported(self):
        answers = [types.SimpleNamespace(returncode=0, stdout="noise\n__WORK s succeeded 7d 3 1.0 0.0\n"),
                   types.SimpleNamespace(returncode=1, stdout="")]
        with mock.patch.object(module.subprocess, "run", side_effect=answers), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(module.main(["a", "b"]), 1)
        self.assertEqual(out.getvalue().splitlines(), ["__WORK s succeeded 7d 3 1.0 0.0", "__TABLE b 出错 没读到"])


if __name__ == "__main__":
    unittest.main()
