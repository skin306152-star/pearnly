#!/usr/bin/env python3
"""分段导出（`pearnly_core.exports.stepped`）：时间到了就让出、排到队尾接着做；磁盘放不下、做的时候出错不留半截文件；同一个人
同样的条件不重复打包；下载从磁盘分段发、下载那一刻再查权限；过期连半截文件一起清。

在产品镜像里跑；数据库、队列、推送用 `tests/test_exports.py` 那套内存替身。
"""
import json
import os
import shutil
from types import SimpleNamespace
from pathlib import Path
import sys
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_exports as shared  # noqa: E402
import frappe  # noqa: E402

from pearnly_core.exports import service, stepped  # noqa: E402

RUN = "pearnly_core.exports.stepped.run"


class DB(shared.FakeDB):
    def get_value(self, doctype, name, fields, as_dict=False, **kwargs):
        if isinstance(name, dict):  # 找同一个人同样条件、还在做的那条
            for key, row in self.rows.items():
                if all(row.get(field) in wanted[1] if isinstance(wanted, list) and wanted[0] == "in"
                       else row.get(field) > wanted[1] if isinstance(wanted, list) else row.get(field) == wanted
                       for field, wanted in name.items()):
                    return key
            return None
        return super().get_value(doctype, name, fields, as_dict=as_dict, **kwargs)


class Stepped(shared.Harness):
    def setUp(self):
        super().setUp()
        self.db = DB()
        for target, name, value in ((service.frappe, "db", self.db), (stepped, "now_datetime", datetime.now)):
            p = patch.object(target, name, value, create=True)
            p.start()
            self.addCleanup(p.stop)
        self.clock = 0.0
        p = patch.object(stepped, "time", SimpleNamespace(monotonic=lambda: self.clock))
        p.start()
        self.addCleanup(p.stop)
        self.functions.update({"t.count": lambda **kwargs: 1, "t.denied": shared.denied, "t.step": self.step})
        self.pieces, self.cost, self.fail_at, self.users = [b"a", b"b", b"c", b"d", b"e"], 4, None, []

    def step(self, args, state, path, more):
        """每片花 ``cost`` 秒：第一次只定下要做什么。"""
        self.users.append(self.session.user)
        if not state:
            return {"at": 0, "bytes": 5, "filename": "all.zip"}, False
        with open(path, "ab") as handle:
            while state["at"] < len(self.pieces) and more():
                if state["at"] == self.fail_at:
                    raise self.error
                handle.write(self.pieces[state["at"]])
                self.clock += self.cost
                state["at"] += 1
        return state, state["at"] >= len(self.pieces)

    def order(self, **args):
        return stepped.enqueue(count="t.count", step="t.step", args={"params": args})

    def files(self):
        folder = os.path.join(self.folder, service.FOLDER)
        return sorted(os.listdir(folder)) if os.path.isdir(folder) else []

    def drain(self, job):
        rounds = 0
        while self.db.rows[job]["status"] in stepped.WORKING:
            self.session.user = "Administrator"
            stepped.run(job)
            rounds += 1
        self.session.user = shared.USER
        return rounds

    def test_it_gives_way_every_few_seconds_and_goes_on_where_it_stopped(self):
        job = self.order()
        self.assertEqual([method for method, _ in self.queued], [RUN])
        self.assertEqual(self.drain(job), 2)  # 每段 10 秒、每片 4 秒：三片一段
        self.assertEqual([(m, k["queue"], k["job"], k["enqueue_after_commit"]) for m, k in self.queued], [(RUN, "default", job, True)] * 2)
        self.assertEqual(set(self.users), {shared.USER})  # 每段都以发起人的身份
        self.assertEqual((self.db.rows[job]["status"], self.db.rows[job]["filename"], self.db.rows[job]["size"]), ("done", "all.zip", 5))
        self.assertEqual(self.files(), [job])  # 不留 .part / .json
        self.assertEqual(self.pushed, [("pearnly_export", {"job": job, "status": "done"}, shared.USER)])  # 做到一半不推

    def test_the_same_person_and_conditions_share_one_job_while_it_runs(self):
        job = self.order(day="1", who="x")
        self.assertEqual(self.order(who="x", day="1"), job)
        self.assertNotEqual(self.order(day="2", who="x"), job)
        self.session.user = shared.OTHER
        self.assertNotEqual(self.order(day="1", who="x"), job)
        self.session.user = shared.USER
        self.drain(job)
        self.assertNotEqual(self.order(day="1", who="x"), job)  # 做完了的不顶替：数据可能变了

    def test_a_job_whose_worker_is_gone_does_not_hold_the_same_conditions(self):
        job = self.order(day="1")
        self.db.rows[job]["status"] = "running"
        self.assertEqual(self.order(day="1"), job)
        self.db.rows[job]["expires_at"] -= timedelta(seconds=stepped.SILENT_SECONDS + 1)  # 几分钟没有新的一段
        self.assertNotEqual(self.order(day="1"), job)

    def test_a_full_disk_is_said_before_anything_is_fetched(self):
        with patch.object(stepped.shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(0, 0, stepped.KEEP_FREE + 4)):
            job = self.order()
            self.drain(job)
        self.assertEqual(self.db.rows[job]["status"], "failed")
        self.assertIn("storage", self.db.rows[job]["error"])
        self.assertEqual(self.files(), [])

    def test_an_error_midway_leaves_no_half_file(self):
        for error, said in ((frappe.ValidationError("RE1 unreadable"), "RE1 unreadable"), (KeyError("inner"), "The export could not be created.")):
            with self.subTest(said=said):
                self.fail_at, self.error, self.clock = 4, error, 0.0
                job = self.order(day=said)
                self.assertEqual(self.drain(job), 2)
                self.assertEqual((self.db.rows[job]["status"], self.db.rows[job]["error"]), ("failed", said))
                self.assertEqual(self.files(), [])
                self.assertEqual(self.pushed[-1][1], {"job": job, "status": "failed"})

    def test_the_download_streams_from_disk_and_checks_again(self):
        job = self.order()
        with self.assertRaises(frappe.PermissionError):
            service.download(job)  # 还没做完
        self.drain(job)
        frappe.local.request = SimpleNamespace(environ={})
        response = service.download(job)
        self.assertEqual((b"".join(response.response), response.headers["Content-Length"]), (b"abcde", "5"))
        self.assertIn("all.zip", response.headers["Content-Disposition"])
        self.assertTrue(frappe.local.pearnly_export_response)
        self.assertNotIn("filecontent", frappe.local.response)
        self.db.rows[job]["count_method"] = "t.denied"
        with self.assertRaises(frappe.PermissionError):
            service.download(job)

    def test_an_abandoned_one_is_swept_with_its_half_file(self):
        job = self.order()
        stepped.run(job)
        self.session.user = shared.USER
        self.assertEqual(self.files(), [job + ".json", job + ".part"])
        self.db.rows[job]["expires_at"] = datetime.now() - timedelta(seconds=1)
        service.sweep()
        self.assertEqual((self.files(), self.db.rows), ([], {}))

    def test_a_finished_job_is_not_run_again(self):
        job = self.order()
        self.drain(job)
        before = json.dumps(self.db.rows[job], default=str)
        stepped.run(job)
        self.assertEqual(json.dumps(self.db.rows[job], default=str), before)


if __name__ == "__main__":
    unittest.main()
