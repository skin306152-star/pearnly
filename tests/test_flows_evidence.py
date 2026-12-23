"""流程红格要留下报错原文（12-24）：真 Chrome 打开一个故意报错的页面，核对消息、来源行、页面、步骤、时刻、截图都在；
再核对只收红格、补跑不冲掉首轮、日志与 GitHub 摘要里看得到原文。没有 Chrome 时跳过真浏览器那几条。"""
import http.server
import importlib.util
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "flows"))
import run  # noqa: E402

spec = importlib.util.spec_from_file_location("flows_github", ROOT / "scripts/flows/github.py")
github = importlib.util.module_from_spec(spec)
spec.loader.exec_module(github)

CHROME = os.environ.get("SMOKE_CHROME") or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
PAGE = b"""<!doctype html><title>t</title><script src="/broken.js"></script><h1>page</h1><script>window.ready = true</script>"""
BROKEN = b"// line one\nsetTimeout(() => { throw new Error('INJECTED while loading') }, 0)\nfunction later() {\n  throw new TypeError('INJECTED in a step');\n}\n"


class Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body, kind = (BROKEN, "text/javascript") if self.path.startswith("/broken.js") else (PAGE, "text/html")
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args):
        pass


@unittest.skipUnless(Path(CHROME).exists(), "no Chrome")
class RealBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.shutdown)
        run._PORT.port = cls.server.server_address[1]
        cls.addClassCleanup(lambda: delattr(run._PORT, "port"))
        cls.folder = Path(tempfile.mkdtemp())
        report = json.dumps({"message": "INJECTED reported only", "source": "/assets/x.js", "line": 7, "column": 3, "route": "/desk/x"})
        cls.results = run.drive("flows.localhost", "sid", "/start?x=1", [
            {"name": "quiet", "js": "return {ok: 1};"},
            {"name": "throws", "js": "history.pushState({}, '', '/desk/other'); setTimeout(later, 0); await new Promise(r => setTimeout(r, 300)); return {ok: 2};"},
            {"name": "reports", "js": f"await fetch('/api/method/pearnly_core.desk.client_errors.report', {{method: 'POST', body: {json.dumps(report)}}}); return {{ok: 3}};"},
            {"name": "fails", "js": "return {error: 'INJECTED step verdict'};"},
        ], False, None, ready="window.ready", error_shots=cls.folder / "cell")
        cls.errors = [e for r in cls.results for e in r.get("errors") or []]

    def one(self, text):
        found = [e for e in self.errors if text in e["message"]]
        self.assertEqual(len(found), 1, (text, self.errors))
        self.assertRegex(found[0]["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d")
        return found[0]

    def test_an_exception_says_what_where_which_step_and_which_page(self):
        error = self.one("INJECTED in a step")
        self.assertEqual((error["kind"], error["step"], error["page"], error["line"]), ("exception", "throws", "/desk/other", 4))
        self.assertIn("/broken.js", error["source"])

    def test_an_error_before_the_first_step_is_kept_but_does_not_change_the_verdict(self):
        error = self.one("INJECTED while loading")
        self.assertEqual((error["step"], error["page"], error["line"]), ("page load", "/start?x=1", 2))
        self.assertEqual(self.results[0]["page_errors"], [])

    def test_an_error_the_page_only_reports_to_the_server_is_seen(self):
        error = self.one("INJECTED reported only")
        self.assertEqual((error["kind"], error["step"], error["source"], error["line"], error["route"]), ("reported", "reports", "/assets/x.js", 7, "/desk/x"))
        self.assertEqual(next(r for r in self.results if r["step"] == "reports")["page_errors"], [])

    def test_the_moment_is_photographed_at_most_three_times(self):
        self.assertEqual(self.one("INJECTED step verdict")["kind"], "step error")
        shots = sorted((self.folder / "cell").glob("*.png"))
        self.assertEqual(len(shots), 3)
        self.assertTrue(all(path.read_bytes()[:4] == b"\x89PNG" for path in shots))
        self.assertEqual({e["shot"] for e in self.errors if e.get("shot")}, {path.name for path in shots})


class FakeLab:
    def __init__(self):
        self.page, self.asked = [], []

    def page_errors(self):
        return self.page

    def error_log(self, site, since, browser=False):
        self.asked.append(browser)
        return [{"at": "2026-12-24 02:00:01", "title": "Browser error: INJECTED" if browser else "INJECTED on the server", "text": "Traceback\n  File x\nValueError: why"}]


class Kept(unittest.TestCase):
    ERROR = {"at": "2026-12-23T19:00:00Z", "step": "提交", "page": "/desk/x", "kind": "exception", "message": "TypeError: INJECTED", "source": "/assets/a.js", "line": 9}

    def gather(self, ok, steps=()):
        lab, folder = FakeLab(), Path(tempfile.mkdtemp()) / "evidence" / "f-new-mobile"
        folder.mkdir(parents=True)
        (folder / "1-exception.png").write_bytes(b"x")
        lab.page.append(self.ERROR)
        result = {"flow": "f", "dataset": "new", "viewport": "mobile", "ok": ok, "checks": [{"case": "client errors in Error Log", "seen": 1, "ok": ok}]}
        run.gather_evidence(lab, "s", "2026-12-24 02:00:00", result, folder, steps)
        self.assertEqual(lab.page, [])  # 不带给下一格
        return lab, folder, result

    def test_a_failed_run_keeps_the_words_and_the_pictures(self):
        _, folder, result = self.gather(False, steps=[{"step": "a", "errors": [dict(self.ERROR, message="from a timed out run")]}])
        text = "\n".join(run.evidence_lines(result))
        for wanted in ("TypeError: INJECTED（/assets/a.js:9）", "步骤「提交」", "/desk/x", "from a timed out run", "前端回传 Browser error: INJECTED",
                       "服务端 INJECTED on the server: Traceback File x ValueError: why", "截图 evidence/f-new-mobile/1-exception.png"):
            self.assertIn(wanted, text)
        self.assertTrue(folder.exists())

    def test_a_passed_run_leaves_nothing(self):
        lab, folder, result = self.gather(True)
        self.assertNotIn("evidence", result)
        self.assertFalse(folder.exists())
        self.assertEqual(lab.asked, [])

    def test_evidence_that_cannot_be_read_does_not_break_the_run(self):
        lab = FakeLab()
        lab.error_log = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("lab gone"))
        result = {"ok": False, "checks": []}
        run.gather_evidence(lab, "s", "x", result, None)
        self.assertEqual(run.evidence_lines(result), ["证据没取到：lab gone"])

    def test_the_summary_shows_the_words_and_a_rerun_keeps_the_first_run(self):
        failed = self.gather(False)[2]
        previous = {"results": [failed]}
        first = run.first_runs(previous)[run.key(failed)]
        self.assertEqual([c["case"] for c in first["checks"]], ["client errors in Error Log"])
        for results, label in (([failed], "`2026-12-23T19:00:00Z"), ([dict(failed, ok=True, checks=[], evidence={}, rerun=True, first_run=first)], "first run: `2026-12-23T19:00:00Z")):
            path = Path(tempfile.mkdtemp()) / "r.json"
            path.write_text(json.dumps({"ok": results[0]["ok"], "summary": "s", "results": results}))
            text = github.summary(path)
            self.assertIn(label, text)
            self.assertIn("TypeError: INJECTED", text)


if __name__ == "__main__":
    unittest.main()
