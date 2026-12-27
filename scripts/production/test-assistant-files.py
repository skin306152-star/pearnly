"""`assistant-files.py`：默认只列；只有没会话在用的才进清单；删之前重新核一遍，对不上一份不删。引擎是替身，不连外部。"""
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

spec = importlib.util.spec_from_file_location("assistant_files", Path(__file__).resolve().parent / "assistant-files.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
OLD = datetime.datetime(2026, 6, 1, tzinfo=datetime.timezone.utc)


def item(name, filename, created=OLD, downloadable=False):
    return types.SimpleNamespace(id=name, filename=filename, created_at=created, downloadable=downloadable, size_bytes=1048576)


class Missing(Exception):
    pass


class Client:
    def __init__(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        self.items = [item("file_gone", "a.pdf"), item("file_id", "b.pdf"), item("file_name", "c.pdf"), item("file_new", "d.pdf", now),
                      item("file_out", "e.xlsx", downloadable=True), item("file_gone2", "f.pdf")]
        self.resources = [types.SimpleNamespace(type="file", file_id="file_id", mount_path="/x/renamed.pdf"),
                          types.SimpleNamespace(type="file", file_id="file_copy", mount_path="/x/upl_1/c.pdf"),
                          types.SimpleNamespace(type="github_repository")]
        self.deleted, self.asked = [], None
        self.files = types.SimpleNamespace(list=lambda limit: iter(self.items), delete=self.delete)
        self.beta = types.SimpleNamespace(sessions=types.SimpleNamespace(list=self.sessions))

    def sessions(self, **kwargs):
        self.asked = kwargs
        return iter([types.SimpleNamespace(resources=self.resources), types.SimpleNamespace(resources=None)])

    def delete(self, name):
        if name == "file_gone2":
            raise Missing()
        self.deleted.append(name)


class AssistantFiles(unittest.TestCase):
    def setUp(self):
        self.client = Client()
        self.out = os.path.join(tempfile.mkdtemp(), "list.tsv")

    def run_(self, function, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(out):
            return function(*args), out.getvalue()

    def test_listing_deletes_nothing_and_writes_only_unused_ids(self):
        code, text = self.run_(module.listing, self.client, 30, self.out)
        self.assertEqual((code, self.client.deleted), (0, []))
        self.assertTrue(self.client.asked["include_archived"])  # 归档的对话还能打开，挂着的不算没人用
        written = Path(self.out).read_text(encoding="utf-8")
        self.assertEqual([line.split("\t")[0] for line in written.splitlines()], ["file_gone", "file_gone2"])
        self.assertNotIn(".pdf", written + text)
        self.assertIn("in-use\t2 份", text)

    def test_deletion_needs_the_count_and_checks_again(self):
        self.run_(module.listing, self.client, 30, self.out)
        self.assertEqual(self.run_(module.delete, self.client, self.out, 3, 30, Missing)[0], 2)
        self.client.resources.append(types.SimpleNamespace(type="file", file_id="file_gone", mount_path="/x/a.pdf"))
        self.assertEqual(self.run_(module.delete, self.client, self.out, 2, 30, Missing)[0], 2)
        self.assertEqual(self.client.deleted, [])
        self.client.resources.pop()
        code, text = self.run_(module.delete, self.client, self.out, 2, 30, Missing)
        self.assertEqual((code, self.client.deleted), (0, []))  # 默认演练
        self.assertIn("一份没删", text)
        self.assertEqual(self.run_(module.delete, self.client, self.out, 2, 30, Missing, 200, True)[0], 2)  # 没给记录文件
        self.assertEqual(self.client.deleted, [])

    def test_a_real_run_is_capped_logged_and_resumable(self):
        self.run_(module.listing, self.client, 30, self.out)
        log = self.out + ".jsonl"
        go = lambda: self.run_(module.delete, self.client, self.out, 2, 30, Missing, 1, True, log)  # noqa: E731
        self.assertEqual(go()[0], 0)
        self.assertEqual(self.client.deleted, ["file_gone"])
        self.client.items = [one for one in self.client.items if one.id != "file_gone"]
        self.assertEqual(go()[0], 0)  # 同一份清单接着跑；这一份引擎说已经没有
        self.assertEqual(self.client.deleted, ["file_gone"])
        rows = [json.loads(line) for line in Path(log).read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(r["id"], r["result"]) for r in rows], [("file_gone", "deleting"), ("file_gone", "deleted"),
                                                                 ("file_gone2", "deleting"), ("file_gone2", "already-gone")])
        self.assertNotIn(".pdf", Path(log).read_text(encoding="utf-8"))

    def test_it_stops_when_the_service_keeps_refusing(self):
        tried = []

        def refuse(name):
            tried.append(name)
            raise RuntimeError("down")

        code, _text = self.run_(module.purge, list("abcdef"), refuse, Missing, self.out, lambda name: {})
        self.assertEqual((code, tried), (1, ["a", "b", "c"]))

    def test_sessions_without_a_single_mounted_file_are_not_trusted(self):
        self.client.resources.clear()
        with self.assertRaises(module.Unreliable):
            module.listing(self.client, 30, self.out)
        self.assertFalse(os.path.exists(self.out))

    def test_no_command_means_list(self):
        source = Path(module.__file__).read_text(encoding="utf-8")
        self.assertIn('parse_args(argv or ["list"])', source)


if __name__ == "__main__":
    unittest.main()
