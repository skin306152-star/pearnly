"""多页识别的限流（2026-09-27 压测）：后台任务里短的等待原地等、不整份让出；检查点每次运行只读一次。

离线跑：预算、HTTP、检查点库都用替身，不连站点、不连 Redis、不调 API。
"""
import json
import unittest
import unittest.mock
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import frappe

from pearnly_core.execution import provider, work
from pearnly_core.execution.errors import Deferred


def ok_response():
    response = MagicMock(status_code=200, headers={})
    response.iter_content.return_value = [json.dumps({"ok": True}).encode()]
    response.json.return_value = {"ok": True}
    return response


def fresh_flags(case):
    frappe.local.flags = frappe._dict()
    case.addCleanup(lambda: setattr(frappe.local, "flags", frappe._dict()))


class ProviderWait(unittest.TestCase):
    def setUp(self):
        fresh_flags(self)
        self.saved = {}
        patches = [
            patch.object(work, "checkpoint", side_effect=self.checkpoint),
            patch.object(provider.budget, "feedback"),
            patch.object(provider.time, "sleep"),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.sleep = provider.time.sleep
        frappe.flags.pearnly_ocr_work = "work-1"

    def checkpoint(self, key, state=None, body=None):
        if state is None:
            return self.saved.get(key)
        self.saved[key] = {"state": state, "body": body}
        return self.saved[key]

    def permits(self, *delays):
        """前几次拿额度被拒（给出的等待秒数），之后放行。"""
        refusals = list(delays)

        @contextmanager
        def permit(bucket, timeout):
            if refusals:
                raise Deferred("capacity", refusals.pop(0))
            yield
        return patch.object(provider.budget, "permit", side_effect=permit)

    def call(self):
        return provider.post("https://example.invalid", {}, {"x": 1}, 30, "m", "bucket")

    def test_short_waits_are_waited_out_inside_the_job(self):
        with self.permits(1, 2.5, 1), patch.object(provider, "_http_post", return_value=ok_response()) as http:
            self.call()
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [1, 2.5, 1])
        self.assertEqual(http.call_count, 1)

    def test_a_web_request_still_yields_at_once(self):
        frappe.flags.pearnly_ocr_work = None
        with self.permits(1), self.assertRaises(Deferred):
            self.call()
        self.sleep.assert_not_called()

    def test_long_or_accumulated_waits_yield(self):
        with self.permits(25), self.assertRaises(Deferred):
            self.call()
        with self.permits(*([10] * 7)), self.assertRaises(Deferred):
            self.call()
        self.assertEqual(sum(c.args[0] for c in self.sleep.call_args_list), 60)

    def test_a_429_is_retried_after_its_cooldown(self):
        busy = MagicMock(status_code=429, headers={"Retry-After": "3"})
        with self.permits(), patch.object(provider, "_http_post", side_effect=[busy, ok_response()]) as http, \
                patch.object(provider.random, "uniform", return_value=0):
            self.assertEqual(self.call().status_code, 200)
        self.assertEqual(http.call_count, 2)
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [5])

    def test_a_google_rejection_is_handed_back_at_once_when_asked_but_own_waits_stay(self):
        busy = MagicMock(status_code=429, headers={})
        with self.permits(), patch.object(provider, "_http_post", return_value=busy) as http, \
                self.assertRaises(Deferred) as caught:
            provider.post("https://example.invalid", {}, {"x": 1}, 30, "m", "bucket", hand_back=("provider_",),
                          shared_quota=True)
        self.assertEqual(caught.exception.reason, "provider_429")
        self.assertEqual(http.call_count, 1)
        self.sleep.assert_not_called()                 # 交回去转入口，不原地等
        provider.budget.feedback.assert_called_with("bucket", 429, unittest.mock.ANY, shared=True)
        with self.permits(1.5), patch.object(provider, "_http_post", return_value=ok_response()):
            provider.post("https://example.invalid", {}, {"x": 2}, 30, "m", "bucket", hand_back=("provider_",))
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [1.5])  # 自家额度的等待照旧原地等


class CheckpointCache(unittest.TestCase):
    def setUp(self):
        fresh_flags(self)

    def test_one_read_per_run_rows_override_the_old_blob_and_a_write_touches_one_row(self):
        rows = {"a": ("done", json.dumps(1))}
        db = frappe.local.db = MagicMock()
        self.addCleanup(lambda: setattr(frappe.local, "db", None))
        # 部署前的旧格式：整块 JSON 作底；按行存的覆盖它
        db.get_value.side_effect = lambda *a, **k: json.dumps({"a": {"state": "started"}, "old": {"state": "done", "body": 0}})
        selects, writes, renewals = [], [], []

        def sql(query, values=None, *args, **kwargs):
            if query.lstrip().startswith("SELECT"):
                selects.append(values)
                return [frappe._dict(checkpoint_key=key, state=state, body=body) for key, (state, body) in rows.items()]
            if query.lstrip().startswith("UPDATE"):  # 写检查点时顺手续租（12-14 识别第三车）
                renewals.append(values)
                return ()
            writes.append(values)
            rows[values[6]] = (values[7], values[8])
            return ()
        db.sql.side_effect = sql
        with patch.object(frappe, "session", frappe._dict(user="u@example.com")), \
                patch.object(frappe.utils, "now", return_value="2026-10-01 08:00:00"), work.context("work-1"):
            for _ in range(5):
                self.assertEqual(work.checkpoint("a")["body"], 1)
            self.assertEqual(work.checkpoint("old")["body"], 0)
            work.checkpoint("b", "done", 2)
            self.assertEqual(work.checkpoint("b")["body"], 2)
        self.assertEqual(len(selects), 1)
        self.assertEqual(len(writes), 1)               # 只写这一个调用的那一行，不重写整块
        self.assertEqual(writes[0][5:9], ("work-1", "b", "done", "2"))
        self.assertEqual([values[1] for values in renewals], ["work-1"])  # 写一次续一次租，只续这份
        self.assertEqual(writes[0][0], work._row_name("work-1", "b"))
        with work.context("work-1"):
            work.checkpoint("a")
        self.assertEqual(len(selects), 2)


if __name__ == "__main__":
    unittest.main()


class ReleaseWhileWaiting(unittest.TestCase):
    """识别进程开多线程（pool.py）时：等谷歌回复、原地等额度前放开数据库连接；网页请求里不放（事务到请求结束才提交）。"""

    def setUp(self):
        fresh_flags(self)
        self.saved = {}
        for item in (patch.object(work, "checkpoint", side_effect=self.checkpoint),
                     patch.object(provider.budget, "feedback"), patch.object(provider.time, "sleep")):
            item.start()
            self.addCleanup(item.stop)
        frappe.flags.pearnly_ocr_work = "work-1"

    def checkpoint(self, key, state=None, body=None):
        if state is None:
            return self.saved.get(key)
        self.saved[key] = {"state": state, "body": body}
        return self.saved[key]

    @contextmanager
    def permit(self, bucket, timeout, **kwargs):
        yield

    def test_a_thread_releases_the_connection_before_the_provider_call(self):
        order = []
        with patch.object(provider.budget, "permit", side_effect=self.permit), \
                patch.object(provider.pool, "in_thread", return_value=True), \
                patch.object(provider.pool, "release_db", side_effect=lambda: order.append("release")), \
                patch.object(provider, "_http_post", side_effect=lambda *a, **k: (order.append("send"), ok_response())[1]):
            provider.post("https://x", {}, {"a": 1}, 30, "m", "bucket")
        self.assertEqual(order, ["release", "send"])

    def test_a_web_request_keeps_its_transaction(self):
        with patch.object(provider.budget, "permit", side_effect=self.permit), \
                patch.object(provider.pool, "in_thread", return_value=False), \
                patch.object(provider.pool, "release_db") as release, \
                patch.object(provider, "_http_post", return_value=ok_response()):
            provider.post("https://x", {}, {"a": 2}, 30, "m", "bucket")
        release.assert_not_called()
