#!/usr/bin/env python3
"""分段导出（`pearnly_core.exports.stepped`）：时间到了就让出、排到队尾接着做；磁盘放不下、做的时候出错不留半截文件；同一个人
同样的条件不重复打包；后台进程中途没了接着做、断得多了明说没做成；下载只给发起的人，从磁盘分段发、下载那一刻再查权限；过期连半截文件一起清。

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
                    return shared.Row(name=key, expires_at=row["expires_at"])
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
        self.held = {}  # 进度那份缓存
        for name, value in (("read", self.held.get), ("put", self.held.__setitem__)):
            p = patch.object(stepped.sheet_import, name, value)
            p.start()
            self.addCleanup(p.stop)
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
            method, options = self.queued.pop(0)
            self.assertEqual((method, options["queue"], options["enqueue_after_commit"]), (RUN, "default", True))
            stepped.run(options["job"], options["turn"])
            rounds += 1
        self.session.user = shared.USER
        return rounds

    def test_it_gives_way_every_few_seconds_and_goes_on_where_it_stopped(self):
        job = self.order()
        self.assertEqual([(method, options["turn"]) for method, options in self.queued], [(RUN, 0)])
        self.assertEqual(self.drain(job), 2)  # 每段 10 秒、每片 4 秒：三片一段
        self.assertEqual(self.queued, [])
        self.assertEqual(set(self.users), {shared.USER})  # 每段都以发起人的身份
        self.assertEqual((self.db.rows[job]["status"], self.db.rows[job]["filename"], self.db.rows[job]["size"]), ("done", "all.zip", 5))
        self.assertEqual(self.files(), [job])  # 不留 .part / .json
        self.assertEqual(self.pushed, [("pearnly_export", {"job": job, "status": "done"}, shared.USER)])  # 做到一半不推

    def test_the_page_sees_how_many_are_really_done(self):
        def counted(args, state, path, more):
            if not state:
                return {"at": 0, "total": 5, "bytes": 5}, False
            with open(path, "ab") as handle:
                while state["at"] < 5 and more(state["at"]):
                    handle.write(b"x")
                    self.clock += 4
                    state["at"] += 1
            return state, state["at"] >= 5

        self.functions["t.step"] = counted
        job = self.order()
        self.assertEqual(service.status(job), {"job": job, "status": "queued", "error": "", "done": 0, "total": 0})
        stepped.run(job, self.queued.pop(0)[1]["turn"])
        self.session.user = shared.USER
        self.assertEqual(service.status(job), {"job": job, "status": "running", "error": "", "done": 3, "total": 5})
        self.session.user = shared.OTHER
        with self.assertRaises(frappe.PermissionError):
            service.status(job)
        self.session.user = shared.USER
        self.drain(job)
        self.assertEqual(service.status(job), {"job": job, "status": "done", "error": ""})
        # 进度写不进缓存：照样做完
        job = self.order()
        with patch.object(stepped.sheet_import, "put", side_effect=OSError("cache")):
            self.drain(job)
        self.assertEqual(self.db.rows[job]["status"], "done")

    def test_a_step_that_reports_nothing_still_works(self):
        job = self.order()
        stepped.run(job, self.queued.pop(0)[1]["turn"])
        self.session.user = shared.USER
        self.assertEqual((service.status(job)["done"], service.status(job)["total"], self.held), (0, 0, {}))

    def test_the_same_person_and_conditions_share_one_job_while_it_runs(self):
        job = self.order(day="1", who="x")
        self.assertEqual(self.order(who="x", day="1"), job)
        self.assertNotEqual(self.order(day="2", who="x"), job)
        self.session.user = shared.OTHER
        self.assertNotEqual(self.order(day="1", who="x"), job)
        self.session.user = shared.USER
        self.drain(job)
        self.assertNotEqual(self.order(day="1", who="x"), job)  # 做完了的不顶替：数据可能变了

    def test_someone_who_sees_less_gets_a_new_archive_not_the_one_under_way(self):
        job = self.order(day="1")
        self.roles.discard("All Records")
        again = self.order(day="1")
        self.assertNotEqual(again, job)  # 不接着用按原来范围打的那包
        self.drain(job), self.drain(again)
        with self.assertRaises(frappe.PermissionError):
            service.download(job)

    def silence(self, job):
        """几分钟没有新的一段。"""
        self.db.rows[job]["expires_at"] -= timedelta(seconds=stepped.SILENT_SECONDS + 1)

    def died(self, job):
        """有进程动手做这一段，没做完就没了。"""
        with stepped._alone(service.path_of(job)) as lock:
            stepped._save(lock, {**stepped._load(lock), "began": True})

    def test_only_waiting_in_the_queue_is_not_counted_as_dying(self):
        job = self.order()
        for _ in range(stepped.MAX_REVIVALS + 3):
            self.silence(job)
            self.assertEqual(self.order(), job)
        self.queued = self.queued[-1:]  # 前面那些段号都旧了
        self.drain(job)
        self.assertEqual(self.db.rows[job]["status"], "done")

    def begun(self, **args):
        """做完第一段、第二段的任务随进程一起没了。"""
        job = self.order(**args)
        _method, options = self.queued.pop(0)
        stepped.run(job, options["turn"])
        self.session.user = shared.USER
        return job, self.queued.pop(0)[1]

    def test_asking_again_goes_on_where_a_lost_worker_stopped(self):
        job, lost = self.begun(day="1")
        self.silence(job)
        self.assertEqual(self.order(day="1"), job)
        self.assertEqual([options["turn"] for _m, options in self.queued], [lost["turn"] + 1])
        # 原来那一段其实还排在队里：轮到它时段号不对，不做，不会两份一起写
        before = list(self.users)
        stepped.run(job, lost["turn"])
        self.assertEqual(self.users, before)
        self.drain(job)
        self.assertEqual(self.db.rows[job]["status"], "done")
        with open(service.path_of(job), "rb") as handle:
            self.assertEqual(handle.read(), b"abcde")

    def test_the_timer_goes_on_without_anyone_asking(self):
        job, _lost = self.begun()
        self.silence(job)
        with patch.object(stepped.frappe, "get_all", lambda doctype, filters=None, **kwargs: [
                shared.Row(name=name, **{k: row.get(k) for k in ("user", "file_key", "expires_at")}) for name, row in self.db.rows.items()
                if "status" in filters]):
            stepped.revive_silent()
        self.assertEqual(len(self.queued), 1)
        self.drain(job)
        self.assertEqual(self.db.rows[job]["status"], "done")

    def test_the_next_turn_is_queued_only_after_the_lock_is_let_go(self):
        held = []

        def enqueue(method, **options):
            if options["turn"]:
                with stepped._alone(service.path_of(options["job"])) as lock:
                    held.append(lock is None)
            self.queued.append((method, options))
        with patch.object(service.frappe, "enqueue", enqueue):
            self.drain(self.order())
        self.assertEqual(held, [False])

    def test_one_still_being_made_is_left_alone(self):
        job, _lost = self.begun()
        self.silence(job)
        with stepped._alone(service.path_of(job)) as lock:
            self.assertIsNotNone(lock)
            self.assertEqual(self.order(), job)
            stepped.run(job, 1)  # 另一个进程也不插手
        self.assertEqual(self.queued, [])

    def test_a_step_that_keeps_dying_is_reported_as_not_made(self):
        job, _lost = self.begun()
        self.died(job)
        for _ in range(stepped.MAX_REVIVALS):
            self.silence(job)
            self.assertEqual(self.order(), job)
            self.queued.clear()
            self.died(job)
        self.silence(job)
        self.assertNotEqual(self.order(), job)
        self.assertEqual((self.db.rows[job]["status"], self.db.rows[job]["error"]), ("failed", "The export could not be created."))
        self.assertEqual(self.pushed[-1][1], {"job": job, "status": "failed"})
        self.assertEqual(self.files(), [])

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

    def test_only_the_person_who_asked_gets_it(self):
        job = self.order()
        self.drain(job)
        frappe.local.request = SimpleNamespace(environ={})
        for user in (shared.OTHER, "Guest"):  # 同公司另一个有权限的人、没登录的，拿着同一个任务号
            self.session.user = user
            for call in (service.status, service.download):
                with self.assertRaises(frappe.PermissionError):
                    call(job)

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
        job, _lost = self.begun()
        self.assertEqual(self.files(), [job + ".json", job + ".part"])
        self.db.rows[job]["expires_at"] = datetime.now() - timedelta(seconds=1)
        service.sweep()
        self.assertEqual((self.files(), self.db.rows), ([], {}))

    def test_a_finished_job_is_not_run_again(self):
        job = self.order()
        self.drain(job)
        before = json.dumps(self.db.rows[job], default=str)
        stepped.run(job, 2)
        self.assertEqual(json.dumps(self.db.rows[job], default=str), before)


if __name__ == "__main__":
    unittest.main()
