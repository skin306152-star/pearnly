"""`old-key-sessions.py`：只认旧密钥；名单没读全、太旧就停；只删对话已经不在的；默认演练。引擎是替身，不连外部。"""
import contextlib
import datetime
import hashlib
import importlib.util
import io
import json
import os
import tempfile
import types
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("old_key_sessions", Path(__file__).resolve().parent / "old-key-sessions.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
NOW = datetime.datetime.now(datetime.timezone.utc)
tag = lambda key: hashlib.sha256(key.encode()).hexdigest()[:16]  # noqa: E731


def row(site="a.example", ids=("s_live",), hours=0, **more):
    return {"site": site, "at": (NOW - datetime.timedelta(hours=hours)).isoformat(), "current": tag("new"), "previous": [tag("old")],
            "ids": list(ids), **more}


def session(name, site="a.example", status="idle"):
    return types.SimpleNamespace(id=name, metadata={"pearnly_site": site}, status=status, created_at=NOW)


class Missing(Exception):
    pass


class Client:
    def __init__(self):
        self.items = [session("s_live"), session("s_gone"), session("s_gone2"), session("s_lab", "lab.example"), session("s_testpc", "testa.example"),
                      session("s_busy", status="running"), types.SimpleNamespace(id="s_plain", metadata=None, status="idle", created_at=NOW)]
        self.deleted, self.asked = [], None
        self.beta = types.SimpleNamespace(sessions=types.SimpleNamespace(list=self.list, delete=self.deleted.append))

    def list(self, **kwargs):
        self.asked = kwargs
        return iter(self.items)


class OldKeySessions(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.client, self.out = Client(), os.path.join(self.folder, "list.tsv")

    def run_(self, function, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(out):
            return function(*args), out.getvalue()

    def known(self, *rows):
        path = Path(self.folder) / "known.jsonl"
        path.write_text("".join(json.dumps(one) + "\n" for one in rows), encoding="utf-8")
        return module.sites(path)

    def test_an_incomplete_or_old_list_of_conversations_is_refused(self):
        self.assertEqual(set(self.known(row(), row("b.example"))), {"a.example", "b.example"})
        for rows in ([], [row(), {"site": "b.example", "error": "OperationalError"}], [row(hours=7)]):
            with self.assertRaises(module.Refused):
                self.known(*rows)

    def test_only_a_previous_key_is_accepted(self):
        found = self.known(row(), row("b.example", current=tag("other")))
        module.check_key("old", found)
        for key in ("new", "other", "stranger", "", None):
            with self.assertRaises(module.Refused):
                module.check_key(key, found)
        with self.assertRaises(module.Refused):  # 有一个站还在用它
            module.check_key("old", self.known(row(), row("b.example", current=tag("old"))))

    def test_only_deleted_conversations_of_known_sites_are_listed_and_deleted(self):
        found = self.known(row(), row("testa.example", ids=()))
        self.assertEqual(self.run_(module.listing, self.client, found, self.out)[0], 0)
        self.assertTrue(self.client.asked["include_archived"])
        self.assertEqual([line.split("\t")[0] for line in Path(self.out).read_text().splitlines()], ["s_gone", "s_gone2"])
        go = lambda found, expect, *more: self.run_(module.delete, self.client, found, self.out, expect, Missing, 1, *more)[0]  # noqa: E731
        log = self.out + ".jsonl"
        self.assertEqual((go(found, 3, True, log), go(found, 2), go(found, 2, True)), (2, 0, 2))
        self.assertEqual(go(self.known(row(ids=["s_live", "s_gone2"])), 2, True, log), 2)  # 其间又有主了
        self.assertEqual(self.client.deleted, [])
        self.assertEqual(go(found, 2, True, log), 0)
        self.assertEqual(self.client.deleted, ["s_gone"])  # 一趟最多一段
        self.assertEqual([json.loads(line)["result"] for line in Path(log).read_text().splitlines()], ["deleting", "deleted"])

    def test_a_container_that_cannot_be_read_is_reported(self):
        done = types.SimpleNamespace(returncode=1, stdout="")
        code, text = self.run_(module.known, ["x-web"], lambda *a, **k: done)
        self.assertEqual((code, json.loads(text)["error"]), (1, "container not read"))

    def test_retiring_is_a_step_of_its_own_and_all_or_nothing(self):
        def runner(rows):
            modes = []

            def run(command, **_options):
                modes.append(command[-1])
                found = [dict(one, result="retired") if command[-1] == "yes" and one["result"] == "would-retire" else one for one in rows]
                return types.SimpleNamespace(returncode=0, stdout="".join("__RETIRE " + json.dumps(one) + "\n" for one in found))
            return run, modes

        ready, other = {"site": "a", "result": "would-retire"}, {"site": "b", "result": "not-listed"}
        run, modes = runner([ready, other])
        self.assertEqual((self.run_(module.retire, ["x"], "t", False, run)[0], modes), (0, ["no"]))
        self.assertEqual((self.run_(module.retire, ["x"], "t", True, run)[0], modes), (0, ["no", "no", "yes"]))
        for bad in ("failed", "in-use"):
            run, modes = runner([ready, {"site": "c", "result": bad}])
            self.assertEqual((self.run_(module.retire, ["x"], "t", True, run)[0], modes), (1, ["no"]))
        compile(module.RETIRER, "retirer", "exec")

    def test_the_reader_writes_nothing_and_prints_no_key(self):
        compile(module.READER, "reader", "exec")
        self.assertIn("SET SESSION TRANSACTION READ ONLY", module.READER)
        for word in ("commit", "set_value", "title", "INSERT", "UPDATE", "DELETE"):
            self.assertNotIn(word, module.READER.replace("out.update", "").replace("ids.update", ""))


if __name__ == "__main__":
    unittest.main()
