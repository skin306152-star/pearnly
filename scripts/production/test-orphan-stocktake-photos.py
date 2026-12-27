"""`orphan-stocktake-photos.py`：默认只数；清单里有一张又有主就一张不删；一趟有上限、逐张留记录（SQL 用真库跑过，见任务记录）。"""
import contextlib
import datetime
import importlib.util
import io
import json
import os
import tempfile
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), HERE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


module, files = load("orphan-stocktake-photos"), load("assistant-files")


class Row(dict):
    __getattr__ = dict.__getitem__


class Site:
    DoesNotExistError = KeyError

    def __init__(self, product="erp"):
        self.conf = {"pearnly_product": product}
        self.lost = [Row(name=n, file_size=1048576, creation="2026-11-0%d 10:00:00" % i, attached_to_name="e1") for i, n in enumerate("abc", 1)]
        self.others, self.deleted, self.commits = set(), [], 0
        self.utils = types.SimpleNamespace(now_datetime=lambda: datetime.datetime(2026, 12, 28),
                                           add_days=lambda when, days: when + datetime.timedelta(days=days))
        self.db = types.SimpleNamespace(sql=lambda query, values, as_dict: list(self.lost), commit=self.commit, rollback=lambda: None)

    def commit(self):
        self.commits += 1

    def get_all(self, _doctype, filters, pluck, limit_page_length):
        return [n for n in filters["name"][1] if n in {row.name for row in self.lost} | self.others]

    def delete_doc(self, _doctype, name, **_options):
        self.deleted.append(name)
        self.lost = [row for row in self.lost if row.name != name]


class Photos(unittest.TestCase):
    def setUp(self):
        self.site, self.out = Site(), os.path.join(tempfile.mkdtemp(), "list.tsv")

    def go(self, **options):
        args = types.SimpleNamespace(**{"site": "a.example", "out": None, "source": None, "expect": None, "limit": 2, "yes": False,
                                        "audit": None, **options})
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(out):
            return module.run(self.site, args, files.purge), out.getvalue()

    def test_counting_deletes_nothing(self):
        code, text = self.go(out=self.out)
        self.assertEqual((code, self.site.deleted), (0, []))
        self.assertIn("3 张\t3.0 MB\t1 条", text)
        self.assertEqual(len(Path(self.out).read_text().splitlines()), 3)
        self.site.conf = {"pearnly_product": "dms"}
        self.assertIn("没有盘点", self.go()[1])

    def test_a_real_run_needs_everything_and_goes_on_from_the_same_list(self):
        self.go(out=self.out)
        log = self.out + ".jsonl"
        self.assertEqual(self.go(source=self.out, expect=2, yes=True, audit=log)[0], 2)
        self.assertEqual(self.go(source=self.out, expect=3)[0], 0)
        self.assertEqual(self.go(source=self.out, expect=3, yes=True)[0], 2)
        self.assertEqual(self.site.deleted, [])
        self.assertEqual(self.go(source=self.out, expect=3, yes=True, audit=log)[0], 0)
        self.assertEqual((self.site.deleted, self.site.commits), (["a", "b"], 2))
        self.assertEqual(self.go(source=self.out, expect=3, yes=True, audit=log)[0], 0)
        self.assertEqual(self.site.deleted, ["a", "b", "c"])
        self.assertEqual([json.loads(line)["result"] for line in Path(log).read_text().splitlines()], ["deleting", "deleted"] * 3)

    def test_one_photo_that_has_an_owner_again_stops_everything(self):
        self.go(out=self.out)
        self.site.others.add("b")
        self.site.lost = [row for row in self.site.lost if row.name != "b"]
        self.assertEqual(self.go(source=self.out, expect=3, yes=True, audit=self.out + ".jsonl")[0], 2)
        self.assertEqual(self.site.deleted, [])


if __name__ == "__main__":
    unittest.main()
