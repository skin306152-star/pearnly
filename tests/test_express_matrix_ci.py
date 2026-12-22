"""CC 发版矩阵回归的分份与合并（``scripts/express-matrix-ci.py``）：不漏、不重、缺一条就不写结果，写出来的文件能被 express-matrix.py 认。

    python3 tests/test_express_matrix_ci.py
"""
import contextlib
import copy
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ci, matrix = load("express-matrix-ci"), load("express-matrix")
TYPES = ci.matrix_types()
MANIFEST = {"corpus": "c1", "books": [{"set": s, "book": b, "bytes": size} for s, b, size in (
    ("books", "b1", 5_000_000), ("books_real", "r1", 60_000_000), ("books62", "T1", 1_000_000), ("books62", "T2", 400_000_000),
    ("nl68", "ro", 600_000_000))]}


def shards(state="ok"):
    return [{"tree": "t1", "corpus": "c1", "shard": i, "units": [
        {"set": s, "type": t, "book": b, "sec": 2.0, "error": "", "row": {"state": state, "why": "", "docnum": "D1", "book": b, "type": t}}
        for s, t, b in part]} for i, part in enumerate(ci.split(MANIFEST, TYPES, 4))]


class SplitTest(unittest.TestCase):
    def test_every_unit_runs_exactly_once_and_the_big_books_are_spread(self):
        parts = ci.split(MANIFEST, TYPES, 4)
        flat = [u for part in parts for u in part]
        self.assertEqual(sorted(flat), sorted(ci.units(MANIFEST, TYPES)))
        big = [sum(u[2] in ("ro", "T2") for u in part) for part in parts]
        self.assertLessEqual(max(big) - min(big), 2)
        self.assertEqual(parts, ci.split(copy.deepcopy(MANIFEST), TYPES, 4))   # 各台各算一遍，结果相同

    def test_the_sets_cover_the_same_suites_the_matrix_records(self):
        self.assertEqual({n for names in ci.SUITE_SETS.values() for n in names}, set(ci.SETS))
        self.assertLessEqual(set(ci.SUITE_SETS), set(matrix.load()["type_suites"]))
        self.assertTrue(all((ci.PLUGINS / f"{t}.py").is_file() for t in TYPES))


class MergeTest(unittest.TestCase):
    def merged(self, parts):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name) / "res"
        return out, ci.merge(MANIFEST, parts, TYPES, out)

    def test_a_missing_repeated_or_crashed_unit_writes_nothing(self):
        lost, twice, crashed, mixed = shards(), shards(), shards(), shards()
        lost.pop()
        twice[0]["units"].append(twice[1]["units"][0])
        crashed[0]["units"][0].update(row=None, error="timed out")
        mixed[0]["tree"] = "t2"
        for parts, word in ((lost, "not run"), (twice, "twice"), (crashed, "no result"), (mixed, "different companion/src")):
            out, problems = self.merged(parts)
            self.assertTrue(any(word in p for p in problems), word)
            self.assertFalse(out.exists())

    def test_the_merged_files_are_what_the_matrix_records(self):
        out, problems = self.merged(shards())
        self.assertEqual(problems, [])
        reg = matrix.load()
        results = {"cells": {}}
        for suite in ci.SUITE_SETS:
            matrix.record_regression(reg, results, suite, "t1", [out / f"summary-{suite}.log"], {})
        matrix.record_books(reg, results, "multi_wh", "t1", sorted(map(str, out.glob("*-books62.jsonl"))), ["T2"])
        wanted = {c["id"] for c in matrix.cells(reg) if c["suite"] in {*ci.SUITE_SETS, "multi_wh"}}
        self.assertEqual({k for k, v in results["cells"].items() if v["pass"]}, wanted)

    def test_a_red_book_stays_red_after_the_merge(self):
        out, _ = self.merged(shards("fail"))
        results = {"cells": {}}
        matrix.record_regression(matrix.load(), results, "nlt68", "t1", [out / "summary-nlt68.log"], {})
        self.assertFalse(any(v["pass"] for v in results["cells"].values()))

    def test_compare_names_the_book_and_field_that_differ(self):
        left, _ = self.merged(shards())
        right, _ = self.merged(shards("fail"))
        self.assertEqual(ci.compare(left, left, TYPES), (len(ci.units(MANIFEST, TYPES)), []))
        same, problems = ci.compare(left, right, TYPES)
        self.assertEqual(same, 0)
        self.assertIn("state: ok | fail", problems[0])


class PublicLogTest(unittest.TestCase):
    def test_a_unit_never_hands_the_secrets_down(self):
        seen = {}

        def fake(cmd, **kw):
            seen.update(kw["env"])
            raise ci.subprocess.TimeoutExpired(cmd, 1)

        original, ci.subprocess.run = ci.subprocess.run, fake
        ci.os.environ.update({name: "x" for name in ci.SECRET_ENV})
        try:
            with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
                got = ci.run_unit(("books", TYPES[0], "b1"), Path(tmp), Path(tmp), "python")
        finally:
            ci.subprocess.run = original
            for name in ci.SECRET_ENV:
                ci.os.environ.pop(name, None)
        self.assertEqual(got["error"], "timed out")
        self.assertFalse(set(ci.SECRET_ENV) & set(seen))


if __name__ == "__main__":
    unittest.main()
