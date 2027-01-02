#!/usr/bin/env python3
"""claude-ocr 服务按调用令牌分密钥（2027-01-02）：线上令牌花线上密钥，测试令牌花测试密钥；测试配置出错不影响线上。

真的 HTTP 服务（``serve.py`` 的 ``Handler``，本机回环），只有调 Claude 换成假的。不联网、不调识别。
"""
import base64
import contextlib
import hashlib
import http.client
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))
for name in [n for n in sys.modules if n.split(".")[0] == "pearnly_core"]:
    del sys.modules[name]

from pearnly_core.claude_ocr import server  # noqa: E402
from pearnly_core.claude_ocr.held import Held  # noqa: E402

assert Path(server.__file__).is_relative_to(ROOT), server.__file__
spec = importlib.util.spec_from_file_location("claude_ocr_serve", ROOT / "infrastructure/claude-ocr/serve.py")
serve = importlib.util.module_from_spec(spec)
spec.loader.exec_module(serve)

LIVE = {"CLAUDE_OCR_TOKEN": "live-token-value", "ANTHROPIC_API_KEY": "live-key-value"}
TEST = {"CLAUDE_OCR_TEST_TOKEN": "test-token-value", "ANTHROPIC_TEST_API_KEY": "test-key-value"}
SECRETS = [*LIVE.values(), *TEST.values()]
OBJECT = f"acme.pearnly.com/originals/CWS-{'a' * 48}.jpg"


class Base(unittest.TestCase):
    def start(self, env):
        """照 ``main`` 的次序起服务；客户端用密钥本身代替，``self.used`` 记每次识别用的是哪把。"""
        self.used, self.log = [], io.StringIO()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        handler = type("H", (serve.Handler,), {"held": Held(), "client": LIVE["ANTHROPIC_API_KEY"]})

        def run(api, *_args, **_kwargs):
            self.used.append(api)
            return {"read": {}, "by": len(self.used)}
        clean = {k: v for k, v in os.environ.items() if k not in {**LIVE, **TEST}}
        for patch in (mock.patch.dict(os.environ, {**clean, **LIVE, "ORIGINALS_ROOT": folder.name, **env}, clear=True),
                      mock.patch.object(server.engine, "run", run), contextlib.redirect_stderr(self.log)):
            patch.__enter__()
            self.addCleanup(patch.__exit__, None, None, None)
        server.open_test_lane(handler, lambda key: key)
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)

    def post(self, token, path="/v1/read", body=None):
        link = http.client.HTTPConnection("127.0.0.1", self.http.server_port, timeout=5)
        self.addCleanup(link.close)
        headers = {} if token is None else {"Authorization": f"Bearer {token}"}
        link.request("POST", path, json.dumps(body or {"kind": "voucher", "text": "x"}), headers)
        answer = link.getresponse()
        return answer.status, json.loads(answer.read())

    def assertLiveOnly(self):
        for token in ("test-token-value", "", None):
            self.assertEqual(self.post(token)[0], 403, token)
        self.assertEqual(self.post("live-token-value")[0], 200)
        self.assertEqual(self.used, ["live-key-value"])
        self.assertNoSecrets()

    def assertNoSecrets(self):
        for value in SECRETS:
            self.assertNotIn(value, self.log.getvalue())


class BothLanes(Base):
    def setUp(self):
        self.start(TEST)

    def test_each_token_spends_its_own_key_and_the_log_says_which(self):
        self.assertEqual(self.post("live-token-value")[0], 200)
        self.assertEqual(self.post("test-token-value")[0], 200)
        self.assertEqual(self.used, ["live-key-value", "test-key-value"])
        lanes = [line.rsplit("lane=", 1)[1] for line in self.log.getvalue().splitlines() if "lane=" in line]
        self.assertEqual(lanes, ["live", "test"])
        self.assertNotIn("warning", self.log.getvalue())
        self.assertNoSecrets()

    def test_one_connection_can_change_lanes(self):
        link = http.client.HTTPConnection("127.0.0.1", self.http.server_port, timeout=5)
        self.addCleanup(link.close)
        for token in ("test-token-value", "live-token-value", "test-token-value"):
            link.request("POST", "/v1/read", json.dumps({"kind": "voucher", "text": "x"}), {"Authorization": f"Bearer {token}"})
            link.getresponse().read()
        self.assertEqual(self.used, ["test-key-value", "live-key-value", "test-key-value"])

    def test_any_other_token_is_refused_everywhere(self):
        for token in ("wrong", "", None, "live-token-valu", "test-token-value1", "live-key-value", "test-key-value"):
            for path in ("/v1/read", "/v1/originals/fetch", "/v1/originals/delete", "/nowhere"):
                self.assertEqual(self.post(token, path), (403, {"error": "forbidden"}), (token, path))
        self.assertEqual(self.used, [])
        self.assertNoSecrets()

    def test_a_kept_reading_is_not_shared_between_lanes(self):
        """测试站点是线上站点的副本时，站点名与工作单会相同，编号也就相同。"""
        body = {"kind": "voucher", "text": "x", "request": "a" * 64}
        for token in ("live-token-value", "test-token-value", "live-token-value", "test-token-value"):
            self.assertEqual(self.post(token, body=body)[0], 200)
        self.assertEqual(self.used, ["live-key-value", "test-key-value"])

    def test_both_lanes_keep_and_fetch_originals_but_only_live_deletes(self):
        """测试站是线上站点的副本，对象名相同：测试令牌走哪个接口都删不掉已有的原件和预览。"""
        data, checks = b"original", serve.originals_server.checks
        root = Path(os.environ["ORIGINALS_ROOT"])
        target, preview = root / OBJECT, root / serve.originals_server.links.preview_prefix(OBJECT) / "p1"
        named = {"object": OBJECT, "filename": "a.jpg"}
        put = {**named, "data": base64.b64encode(data).decode()}
        gone = {"objects": [OBJECT]}

        def there():
            return target.exists(), preview.exists()
        for token, deletes in (("test-token-value", False), ("live-token-value", True)):
            with self.subTest(token), mock.patch.object(checks, "inspect", return_value={"kind": "image"}):
                self.assertEqual(self.post(token, "/v1/originals/put", put)[1]["status"], "ok")
                self.assertEqual(self.post(token, "/v1/originals/inspect", named)[1]["status"], "ok")
                self.assertEqual(self.post(token, "/v1/originals/fetch", {
                    "object": OBJECT, "sha256": hashlib.sha256(data).hexdigest()}), (200, {"data": put["data"]}))
            for path, body in (("delete", gone), ("inspect", named), ("put", put)):
                with self.subTest(token, path=path), mock.patch.object(checks, "inspect", side_effect=checks.Rejected("bad")):
                    for file in (target, preview):
                        file.parent.mkdir(parents=True, exist_ok=True)
                        file.write_bytes(data)
                    status, answer = self.post(token, f"/v1/originals/{path}", body)
                    self.assertEqual(there(), (not deletes, not deletes))
                    if path == "delete":
                        self.assertEqual((status, answer), (200, {"deleted": 1}) if deletes else (403, {"error": "delete_not_allowed"}))
                    else:
                        self.assertEqual((status, answer), (200, {"status": "rejected", "code": "bad"}))


class LaneOff(Base):
    def test_not_configured(self):
        self.start({})
        self.assertNotIn("warning", self.log.getvalue())
        self.assertLiveOnly()

    def test_half_configured(self):
        for name in TEST:
            for other in ({}, {n: " " for n in TEST if n != name}):
                with self.subTest(name, other=other):
                    self.start({name: TEST[name], **other})
                    self.assertEqual(self.log.getvalue().count("warning: test lane is off"), 1)
                    self.assertLiveOnly()

    def test_same_token_or_key_as_live(self):
        for same in ({"CLAUDE_OCR_TEST_TOKEN": LIVE["CLAUDE_OCR_TOKEN"]}, {"ANTHROPIC_TEST_API_KEY": LIVE["ANTHROPIC_API_KEY"]}):
            with self.subTest(*same):
                self.start({**TEST, **same})
                self.assertEqual(self.log.getvalue().count("warning: test lane is off"), 1)
                self.assertLiveOnly()


class EmptyLiveToken(Base):
    def test_every_request_is_refused(self):
        for empty in ("", "  "):
            for test in ({}, TEST, {**TEST, "CLAUDE_OCR_TEST_TOKEN": ""}):
                with self.subTest(repr(empty), test=test):
                    self.start({**test, "CLAUDE_OCR_TOKEN": empty})
                    for token in (None, "", "  ", "live-token-value", "test-token-value"):
                        for path in ("/v1/read", "/v1/originals/delete"):
                            self.assertEqual(self.post(token, path)[0], 403, (token, path))
                    self.assertEqual(self.used, [])
                    self.assertNoSecrets()


class Main(unittest.TestCase):
    def test_main_builds_one_client_per_key(self):
        handler = type("H", (server.Handler,), {})
        fake = types.SimpleNamespace(Anthropic=lambda api_key, **_kw: api_key)
        env = {**LIVE, **TEST, "CLAUDE_OCR_CERT": "c", "CLAUDE_OCR_KEY": "k"}
        with mock.patch.dict(sys.modules, {"anthropic": fake}), mock.patch.dict(os.environ, env), \
                mock.patch.object(server, "ThreadingHTTPServer"), mock.patch.object(server.ssl, "SSLContext"):
            server.main(handler)
        self.assertEqual((handler.client, handler.test_client, handler.test_token),
                         ("live-key-value", "test-key-value", "test-token-value"))


class Deploy(unittest.TestCase):
    """``deploy.sh --secrets`` 重写服务器上的 env 时，手工加的测试变量要留着：取脚本里那段远端命令，在临时目录真跑一遍。"""

    def rewrite(self, before):
        script = (ROOT / "scripts/claude-ocr/deploy.sh").read_text()
        start = script.index("umask 077\ntest_lane=")
        remote = script[start:script.index("\nREMOTE\n", start)]
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "anthropic.key").write_text("new-live-key")
            if before is not None:
                Path(folder, "env").write_text(before)
            remote = remote.replace("/opt/pearnly-claude-eval/", "")
            # 外层 heredoc 不加引号：照脚本原样让 bash 先展开一遍，再交给里面的 bash
            outer = f"set -euo pipefail\nport=8443\nbash -s <<REMOTE\nset -euo pipefail\n{remote}\nREMOTE\n"
            subprocess.run(["bash", "-c", outer], cwd=folder, check=True, capture_output=True)
            return Path(folder, "env").read_text().splitlines()

    def test_the_test_lane_survives_new_secrets(self):
        kept = [f"{name}={value}" for name, value in TEST.items()]
        lines = self.rewrite("\n".join(["CLAUDE_OCR_TOKEN=old", "ANTHROPIC_API_KEY=old", *kept]) + "\n")
        self.assertEqual(lines[-2:], kept)
        self.assertEqual((len(lines), lines[1]), (7, "ANTHROPIC_API_KEY=new-live-key"))
        self.assertNotIn("CLAUDE_OCR_TOKEN=old", lines)

    def test_a_first_deploy_writes_only_the_live_lines(self):
        for before in (None, "CLAUDE_OCR_TOKEN=old\n"):
            self.assertEqual(len(self.rewrite(before)), 5)


if __name__ == "__main__":
    unittest.main()
