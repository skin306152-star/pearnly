"""回执到时上一趟收尾正在跑，新排的不能被当重复丢掉（D-93，12-24）。

实验栈实测：13:13:11.7–15.8 一趟 ``feed.refresh`` 在跑（读的是回执之前的状态），13:13:15.08 回执要排的那趟被
``deduplicate`` 当重复丢掉，任务一直显示「排队 / 等电脑空闲」。这里用真的 ``transaction/queue.py``，队列替身按锁定版本的
``frappe.enqueue(deduplicate=True)`` 走（同名在排 / 在跑就不排），「提交」与「后台轮到」由测试控制先后。

    python3 tests/test_enqueue_latest.py
"""
import importlib.util
import pathlib
import sys
import threading
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
QUEUED, STARTED, FINISHED = "queued", "started", "finished"


class InvalidJobOperation(Exception):
    pass


class Bench:
    """一个站点的队列与一张「库里的状态」。任务开跑时读一次状态（快照），跑完写回它读到的。"""

    def __init__(self):
        self.jobs, self.waiting, self.after_commit = {}, [], []
        self.pending, self.saved, self.seen, self.ran = None, "queued", None, 0
        self.users = []
        self.frappe = types.ModuleType("frappe")
        self.frappe.session = types.SimpleNamespace(user="owner")
        self.frappe.db = types.SimpleNamespace(after_commit=types.SimpleNamespace(add=self.after_commit.append))
        self.frappe.enqueue = self.enqueue
        jobs = types.ModuleType("frappe.utils.background_jobs")
        jobs.get_job = lambda job_id: types.SimpleNamespace(get_status=lambda refresh=True: self.jobs[job_id]) if job_id in self.jobs else None
        rq = types.ModuleType("rq.exceptions")
        rq.InvalidJobOperation = InvalidJobOperation
        self.modules = {"frappe": self.frappe, "frappe.utils": types.ModuleType("frappe.utils"),
                        "frappe.utils.background_jobs": jobs, "rq": types.ModuleType("rq"), "rq.exceptions": rq}

    def enqueue(self, method, *, job_id, deduplicate=False, enqueue_after_commit=False, **kwargs):
        if deduplicate and self.jobs.get(job_id) in (QUEUED, STARTED):
            return None
        user = self.frappe.session.user

        def push():
            self.jobs[job_id] = QUEUED
            self.waiting.append(job_id)
            self.users.append(user)
            return job_id
        if enqueue_after_commit:
            self.after_commit.append(push)
            return None
        return push()

    def change(self, state):
        self.pending = state

    def commit(self):
        if self.pending is not None:
            self.saved, self.pending = self.pending, None
        while self.after_commit:
            self.after_commit.pop(0)()

    def rollback(self):
        self.pending = None
        self.after_commit.clear()

    def start(self):
        job = self.waiting.pop(0)
        self.jobs[job] = STARTED
        return job, self.saved

    def finish(self, started):
        job, snapshot = started
        self.jobs[job], self.seen, self.ran = FINISHED, snapshot, self.ran + 1

    def drain(self):
        while self.waiting:
            self.finish(self.start())


class Latest(unittest.TestCase):
    def setUp(self):
        self.bench = Bench()
        patched = mock.patch.dict(sys.modules, self.bench.modules)
        patched.start()
        self.addCleanup(patched.stop)
        spec = importlib.util.spec_from_file_location("shared_queue", ROOT / "apps/pearnly_core/pearnly_core/transaction/queue.py")
        self.queue = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.queue)

    def ask(self, after_commit=True, how="enqueue_latest"):
        return getattr(self.queue, how)("feed.refresh", job_id="feed:T1", queue="short", enqueue_after_commit=after_commit, task="T1")

    def test_a_change_that_lands_while_the_job_is_running_is_picked_up_by_one_more_run(self):
        self.ask(); self.bench.commit()
        running = self.bench.start()            # 上一趟在跑，读的是「queued」
        self.bench.change("saved"); self.ask(); self.bench.commit()
        self.bench.finish(running); self.bench.drain()
        self.assertEqual((self.bench.seen, self.bench.ran), ("saved", 2))

    def test_the_plain_deduplicated_call_loses_it(self):
        """旧写法照原样会丢（这就是 D-93）：留着说明两种排法的差别。"""
        self.ask(how="enqueue_once"); self.bench.commit()
        running = self.bench.start()
        self.bench.change("saved"); self.ask(how="enqueue_once"); self.bench.commit()
        self.bench.finish(running); self.bench.drain()
        self.assertEqual((self.bench.seen, self.bench.ran), ("queued", 1))

    def test_a_job_that_starts_between_the_call_and_the_commit_does_not_hide_the_change(self):
        self.ask(); self.bench.commit()
        self.bench.change("saved"); self.ask()  # 叫的时候上一件还排着
        running = self.bench.start()            # 提交之前它开跑了：读到的是旧状态
        self.bench.commit()
        self.bench.finish(running); self.bench.drain()
        self.assertEqual(self.bench.seen, "saved")

    def test_a_job_still_waiting_is_not_queued_twice(self):
        for state in ("a", "b", "saved"):
            self.bench.change(state); self.ask(); self.bench.commit()
        self.bench.drain()
        self.assertEqual((self.bench.seen, self.bench.ran), ("saved", 1))

    def test_many_changes_during_one_run_add_only_one_more_run(self):
        self.ask(); self.bench.commit()
        running = self.bench.start()
        for state in ("a", "b", "saved"):
            self.bench.change(state); self.ask(); self.bench.commit()
        self.assertEqual(len(self.bench.waiting), 1)
        self.bench.finish(running); self.bench.drain()
        self.assertEqual((self.bench.seen, self.bench.ran), ("saved", 2))

    def test_a_change_during_the_extra_run_is_not_lost_either(self):
        self.ask(); self.bench.commit()
        first = self.bench.start()
        self.ask(); self.bench.commit()
        second = self.bench.start()             # 几个后台进程时两趟同时在跑
        self.bench.change("saved"); self.ask(); self.bench.commit()
        self.bench.finish(first); self.bench.finish(second); self.bench.drain()
        self.assertEqual(self.bench.seen, "saved")

    def test_nothing_is_queued_when_the_change_is_rolled_back(self):
        self.ask(); self.bench.rollback(); self.bench.commit()
        self.assertEqual(self.bench.waiting, [])

    def test_the_job_runs_as_the_user_who_asked(self):
        self.ask()
        self.bench.frappe.session.user = "someone else"   # 提交前换了身份（后台任务里 set_user）
        self.bench.commit()
        self.assertEqual((self.bench.users, self.bench.frappe.session.user), (["owner"], "someone else"))

    def test_without_after_commit_it_is_queued_at_once(self):
        self.ask(after_commit=False)
        running = self.bench.start()
        self.bench.saved = "saved"
        self.ask(after_commit=False)
        self.bench.finish(running); self.bench.drain()
        self.assertEqual((self.bench.seen, self.bench.ran), ("saved", 2))


class UsageRunsDoNotOverlap(unittest.TestCase):
    """对话用量按累计数覆盖写：两趟同时在跑时，先读到旧数的那趟不能后写、盖掉新数。"""

    def test_an_older_reading_is_never_written_over_a_newer_one(self):
        total, written, lock, reading, go = [1], [], threading.Lock(), threading.Event(), threading.Event()

        def read(_remote):
            seen = total[0]
            if seen == 1:
                reading.set()
                go.wait(5)      # 第一趟读完停住：另一趟在这时来
            return {"total": seen}
        frappe = types.ModuleType("frappe")
        frappe.local = types.SimpleNamespace(site="t1")
        frappe.cache = types.SimpleNamespace(lock=lambda *_a, **_k: lock)
        ledger = types.ModuleType("pearnly_core.ai_usage.ledger")
        ledger.write_session = lambda _c, _r, _u, session: written.append(session["total"])
        engine = types.ModuleType("pearnly_core.assistant.engine")
        engine.adapter = lambda: types.SimpleNamespace(session_usage=read)
        usage_pkg, assistant_pkg = types.ModuleType("pearnly_core.ai_usage"), types.ModuleType("pearnly_core.assistant")
        usage_pkg.ledger, assistant_pkg.engine = ledger, engine
        with mock.patch.dict(sys.modules, {"frappe": frappe, "pearnly_core": types.ModuleType("pearnly_core"),
                                           "pearnly_core.ai_usage": usage_pkg, "pearnly_core.ai_usage.ledger": ledger,
                                           "pearnly_core.assistant": assistant_pkg, "pearnly_core.assistant.engine": engine}):
            spec = importlib.util.spec_from_file_location("chat_usage", ROOT / "apps/pearnly_core/pearnly_core/assistant/usage.py")
            usage = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(usage)
        first = threading.Thread(target=usage.sync, args=("c", "r", "u"))
        first.start()
        self.assertTrue(reading.wait(5))
        total[0] = 2
        second = threading.Thread(target=usage.sync, args=("c", "r", "u"))
        second.start()
        second.join(0.2)
        go.set()
        first.join(5), second.join(5)
        self.assertEqual(written, [1, 2])


class CallersUseIt(unittest.TestCase):
    """在跑时又来一次变动就会丢、又没有近的兜底的几处。"""
    SITES = {
        "apps/pearnly_core/pearnly_core/express_operator/feed.py": 'job_id=f"pearnly-operator-feed:{name}"',
        "apps/pearnly_core/pearnly_core/express_operator/tasks.py": 'job_id=f"pearnly-operator-feed:{name}"',
        "apps/pearnly_core/pearnly_core/assistant/usage.py": 'job_id=f"assistant-usage-{remote}"',
        "apps/pearnly_erp_portal/pearnly_erp_portal/express/live.py": 'job_id=masters._job_id("store", book_key)',
        "apps/pearnly_erp_portal/pearnly_erp_portal/express/companies.py": 'job_id=f"erp-express-companies:{frappe.local.site}"',
    }

    def test_they_go_through_enqueue_latest(self):
        for path, job in self.SITES.items():
            source = (ROOT / path).read_text(encoding="utf-8")
            with self.subTest(path=path):
                self.assertIn("enqueue_latest(", source[source.index(job) - 300:source.index(job)])


if __name__ == "__main__":
    unittest.main()
