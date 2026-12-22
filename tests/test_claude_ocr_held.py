#!/usr/bin/env python3
"""甲骨文读得比站点等得久时，同一段只读一次、只付一次费（2026-12-22，限制整改 H14）。

在生产镜像里跑：真的 HTTP 服务（``server.Handler``，本机回环）、真的站点侧 ``client``；只有调 Claude 换成「睡一会儿再答」，
站点的等待上限调小。不联网、不调识别。
"""
import hashlib
import io
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import types
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))
for name in [n for n in sys.modules if n.split(".")[0] == "pearnly_core"]:
    del sys.modules[name]

import requests  # noqa: E402

from pearnly_core.claude_ocr import client, engine, server  # noqa: E402
from pearnly_core.claude_ocr.held import KEEP_MOST, KEEP_SECONDS, Held  # noqa: E402
from pearnly_core.execution.errors import Deferred  # noqa: E402

assert Path(client.__file__).is_relative_to(ROOT), client.__file__
OBJECT = f"acme.pearnly.com/originals/CWS-{'a' * 48}.jpg"
READ = {"doc_kind": "receipt", "entry": "enter", "copy_marking": "none", "documents": [{"page": 1, "invoice_number": "A1"}],
        "uncertain": []}


def jpeg():
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (40, 60), "white").save(out, "JPEG")
    return out.getvalue()


class Quiet(server.Handler):
    def log_message(self, *_args):
        pass


class Base(unittest.TestCase):
    """``takes``：每次读要多久；``answers``：依次的读法（用完重复最后一个；异常就抛）。"""

    def setUp(self):
        self.takes, self.answers, self.reads, self.local, self.charged, self.points = 0, [READ], [], [], [], {}
        self.flags = types.SimpleNamespace(pearnly_ocr_work="W1")
        self.handler = type("H", (Quiet,), {"held": Held(), "client": "oracle"})
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), self.handler)
        self.http.handle_error = lambda *_a: None  # 站点等不及断开后，那边写回去会断：正常
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        os.makedirs(os.path.join(self.root.name, os.path.dirname(OBJECT)))
        Path(self.root.name, OBJECT).write_bytes(jpeg())
        self.original = (OBJECT, hashlib.sha256(jpeg()).hexdigest())
        self.base = f"http://127.0.0.1:{self.http.server_port}"

        def session():
            made = requests.Session()
            made.trust_env = False
            made.headers["Authorization"] = "Bearer t"
            return made, self.base

        for patch in (mock.patch.dict(os.environ, {"CLAUDE_OCR_TOKEN": "t", "ORIGINALS_ROOT": self.root.name,
                                                   "PEARNLY_ANTHROPIC_API_KEY": "k"}),
                      mock.patch.object(client, "_session", session), mock.patch.object(client, "SEND_TIMEOUT", (2, 0.4)),
                      mock.patch.object(client.claude_engine, "run", self.engine),
                      mock.patch.object(client.ledger, "record", lambda *a, **k: self.charged.append(a)),
                      mock.patch.object(client.frappe, "flags", self.flags), mock.patch.object(client.frappe, "logger"),
                      mock.patch.object(client.frappe, "local", types.SimpleNamespace(site="acme.pearnly.com")),
                      mock.patch.object(client, "_direct", "site"),
                      mock.patch("pearnly_core.execution.work.checkpoint", self.checkpoint)):
            patch.start()
            self.addCleanup(patch.stop)

    def engine(self, api, kind, images, *_args, **_kwargs):
        (self.reads if api == "oracle" else self.local).append(kind)
        if api == "oracle":
            answer = self.answers[min(len(self.reads), len(self.answers)) - 1]
            time.sleep(self.takes)
        else:
            answer = READ
        if isinstance(answer, Exception):
            raise answer
        return {"read": answer, "stages": [{"model": "claude-haiku-5-5", "usd": 0.01, "seconds": 1}], "escalated": False,
                "why": [], "usd": 0.01, "seconds": 1}

    def checkpoint(self, key, state=None, body=None):
        if not self.flags.pearnly_ocr_work:
            return None
        if state:
            self.points[key] = {"state": state, "body": body}
        return self.points.get(key)

    def until_done(self, call, tries=20):
        """像队列那样：推迟了就稍后重跑。→ (结果, 各次推迟的原因)。"""
        reasons = []
        for _n in range(tries):
            try:
                return call(), reasons
            except Deferred as later:
                reasons.append(later.reason)
        raise AssertionError(reasons)

    def from_bytes(self):
        return client.read("voucher", [(jpeg(), "image/jpeg")])

    def from_original(self):
        return client.read_original("voucher", *self.original)


class NewSiteNewOracle(Base):
    def test_a_slow_reading_is_waited_for_and_paid_once(self):
        self.takes = 1.2
        for call, reason in ((self.from_bytes, "claude_reading"), (self.from_original, "oracle_unreachable")):
            self.reads.clear(), self.charged.clear()
            got, reasons = self.until_done(call)
            self.assertEqual(got["read"]["documents"][0]["invoice_number"], "A1")
            self.assertTrue(reasons and set(reasons) == {reason}, reasons)
            self.assertEqual((len(self.reads), self.local, len(self.charged)), (1, [], 1))

    def test_a_reading_finished_in_between_is_handed_over(self):
        self.takes = 0.7
        with self.assertRaises(Deferred):
            self.from_bytes()
        time.sleep(0.6)
        self.takes = 0
        self.assertTrue(self.from_bytes()["read"])
        self.assertEqual((len(self.reads), self.local), (1, []))

    def test_without_a_work_item_the_same_call_keeps_waiting(self):
        self.flags.pearnly_ocr_work, self.takes = None, 1.0
        for call in (self.from_bytes, self.from_original):
            self.reads.clear()
            self.assertTrue(call()["read"])
            self.assertEqual((len(self.reads), self.local), (1, []))
        self.reads.clear()
        self.takes = 5
        for call in (self.from_bytes, self.from_original):
            with self.assertRaises(Deferred):
                call()
        self.assertEqual((len(self.reads), self.local), (2, []))

    def test_an_unreadable_slow_document_is_still_read_only_twice(self):
        self.takes, self.answers = 0.7, [None]
        got, _reasons = self.until_done(self.from_original)
        self.assertIsNone(got["read"])
        self.assertEqual((len(self.reads), len(self.charged)), (2, 2))

    def test_each_upload_is_read_for_itself(self):
        self.from_bytes()
        self.points.clear()
        self.flags.pearnly_ocr_work = "W2"  # 同一份文件再传一次是另一张工作单：照常识别
        self.from_bytes()
        self.flags.pearnly_ocr_work = None
        self.from_bytes(), self.from_bytes()
        self.assertEqual(len(self.reads), 4)

    def test_a_failed_reading_is_not_kept(self):
        self.answers = [RuntimeError("overloaded"), READ]
        with self.assertRaises(Deferred) as down:
            self.from_bytes()
        self.assertEqual(down.exception.reason, "claude_unavailable")
        self.assertTrue(self.from_bytes()["read"])
        self.assertEqual((len(self.reads), self.local), (2, []))

    def test_only_an_oracle_that_cannot_be_reached_is_replaced_by_this_server(self):
        self.base = "http://127.0.0.1:9"  # 没人听的端口
        self.assertTrue(self.from_bytes()["read"])
        self.assertEqual((self.reads, len(self.local)), ([], 1))
        with self.assertRaises(Deferred):
            self.from_original()
        self.assertEqual(len(self.local), 1)

    def test_a_connection_cut_midway_is_asked_for_once_more(self):
        cut = requests.exceptions.ConnectionError("Connection aborted.")
        post, sent = requests.Session.post, []

        def flaky(session, *args, **kwargs):
            sent.append(kwargs["json"]["request"])
            if len(sent) == 1:
                post(session, *args, **kwargs)
                raise cut
            return post(session, *args, **kwargs)
        with mock.patch.object(requests.Session, "post", flaky):
            self.assertTrue(self.from_bytes()["read"])
        self.assertEqual((len(set(sent)), len(self.reads), self.local), (1, 1, []))
        with mock.patch.object(requests.Session, "post", side_effect=cut) as always:
            self.flags.pearnly_ocr_work, self.points = "W9", {}
            self.assertTrue(self.from_bytes()["read"])
        self.assertEqual((always.call_count, len(self.local)), (2, 1))


class MixedVersions(Base):
    def old_oracle(self):
        """12-22 前的服务：不认编号，``/healthz`` 只回 ``{"ok": true}``。"""
        def get(handler):
            handler._send(200, {"ok": True})

        def read(handler, body, raw=b""):
            handler._send(*handler.answer({k: v for k, v in body.items() if k != "request"}))
        self.handler.do_GET, self.handler.read = get, read

    def test_new_site_and_old_oracle_behave_as_before(self):
        self.old_oracle()
        self.assertTrue(self.from_bytes()["read"])
        self.points.clear()
        self.takes = 0.8
        self.assertTrue(self.from_bytes()["read"])  # 那边留不住结果：照旧在本机读，不会一直等
        self.assertEqual((len(self.reads), len(self.local)), (2, 1))
        with self.assertRaises(Deferred):
            self.from_original()
        self.flags.pearnly_ocr_work = None
        with self.assertRaises(Deferred):  # 没有工作单也不反复请它重读
            self.from_original()
        self.assertEqual(len(self.reads), 4)

    def test_old_site_and_new_oracle_read_every_request(self):
        original = {"object": self.original[0], "sha256": self.original[1]}
        for _n in range(2):
            answer = requests.post(self.base + "/v1/read", json={"kind": "voucher", "own_tax": None, "original": original},
                                   headers={"Authorization": "Bearer t"}, timeout=5)
            self.assertEqual((answer.status_code, answer.json()["page_total"], answer.json()["page_range"]), (200, 1, [1, 1]))
        self.assertEqual(len(self.reads), 2)


class Keeping(unittest.TestCase):
    def test_results_are_dropped_in_time_and_number(self):
        now, calls = [0.0], []
        held = Held(clock=lambda: now[0])

        def work():
            calls.append(1)
            return 200, {"n": len(calls)}
        self.assertEqual(held.run("a", work), held.run("a", work))
        now[0] = KEEP_SECONDS + 1
        self.assertEqual(held.run("a", work)[1], {"n": 2})
        for n in range(KEEP_MOST + 20):
            now[0] += 0.001
            held.run(n, work)
        self.assertLessEqual(len(held._entries), KEEP_MOST + 1)

    def test_an_error_reaches_everyone_waiting(self):
        held, started, go, got = Held(), threading.Event(), threading.Event(), []

        def broken():
            started.set()
            go.wait(5)
            raise SystemExit
        first = threading.Thread(target=lambda: self.assertRaises(SystemExit, held.run, "a", broken))
        first.start()
        started.wait(5)
        second = threading.Thread(target=lambda: got.append(held.run("a", lambda: (200, {}))))
        second.start()
        time.sleep(0.1)
        go.set()
        first.join(5), second.join(5)
        self.assertEqual(got[0][0], 502)
        self.assertEqual(held.run("a", lambda: (200, {"ok": 1})), (200, {"ok": 1}))


class Limit(unittest.TestCase):
    """一段的总时限：到点停下，读完的留着用，不开新的一次读。"""

    def run_engine(self, *calls):
        """``calls``：每次读要几秒（按虚拟时钟）。→ (结果, 真正开始了几次读)。"""
        import json

        now, begun = [0.0], []
        bad = json.dumps(READ | {"documents": [{"page": 1, "invoice_number": "A1", "seller_tax": "1", "lines": []}]})

        class Stream:
            def __init__(self, seconds):
                self.seconds = seconds

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

            def __iter__(self):
                for _n in range(10):
                    now[0] += self.seconds / 10
                    yield object()

            def get_final_message(self):
                usage = types.SimpleNamespace(input_tokens=1, output_tokens=1, cache_creation_input_tokens=0, cache_read_input_tokens=0)
                return types.SimpleNamespace(stop_reason="end_turn", usage=usage, content=[types.SimpleNamespace(type="text", text=bad)])

        def stream(**kwargs):
            begun.append(kwargs["model"])
            return Stream(calls[min(len(begun), len(calls)) - 1])
        api = types.SimpleNamespace(messages=types.SimpleNamespace(stream=stream))
        with mock.patch.object(engine.time, "monotonic", lambda: now[0]):
            return engine.run(api, "voucher", [("image/jpeg", b"x")], deadline=100), begun

    def test_a_reading_that_never_ends_is_stopped_and_not_escalated(self):
        out, begun = self.run_engine(1000)
        self.assertIsNone(out["read"])
        self.assertEqual((len(begun), out["stages"][0]["error"]), (1, "overtime"))

    def test_what_was_read_before_the_limit_is_kept(self):
        out, begun = self.run_engine(60, 500)
        self.assertEqual(out["read"]["documents"][0]["invoice_number"], "A1")
        self.assertEqual((begun, out["stages"][1]["error"]), ([engine.HAIKU, engine.OPUS], "overtime"))
        self.assertTrue(out["why_after"])  # 没能重读的问题交人复核


if __name__ == "__main__":
    unittest.main()
