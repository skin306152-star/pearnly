"""浏览器端的报错回传脚本 `public/desk/errors.js` 该回传什么、不该回传什么：在 node 里给它一个假的 window 真跑一遍。

D-163（2026-12-27）：浏览器在「一帧里尺寸变化的通知没送完、顺延到下一帧」时自己往 window 发一个 error 事件
（`ResizeObserver loop completed with undelivered notifications.`，旧版 Chrome 写作 `ResizeObserver loop limit exceeded`）。它不是页面脚本
抛的错、页面行为不受影响，却被记成了「Browser error」：线上慢设备留下假记录，流程里代录对话的手机格随机变红。真的页面报错照常回传。"""
import json
import pathlib
import shutil
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "apps/pearnly_core/pearnly_core/public/desk/errors.js"
HARNESS = r"""
const fs = require("fs");
const handlers = {};
const posted = [];
globalThis.window = globalThis;
window.addEventListener = (type, fn) => { (handlers[type] = handlers[type] || []).push(fn); };
globalThis.document = { scripts: [], readyState: "complete", addEventListener() {} };
globalThis.location = { pathname: "/assistant" };
globalThis.fetch = (_url, options) => { posted.push(JSON.parse(options.body)); return Promise.resolve({ status: 200 }); };
window.csrf_token = "t";
(0, eval)(fs.readFileSync(process.argv[1], "utf8"));
for (const event of JSON.parse(process.argv[2])) for (const fn of handlers.error || []) fn(event);
console.log(JSON.stringify(posted.map((body) => body.message)));
"""


@unittest.skipUnless(shutil.which("node"), "needs node")
class Reporter(unittest.TestCase):
    def sent(self, events):
        out = subprocess.run(["node", "-e", HARNESS, str(SCRIPT), json.dumps(events)], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout.strip().splitlines()[-1])

    def test_the_browsers_own_resize_observer_notice_is_not_reported(self):
        notices = [{"message": "ResizeObserver loop completed with undelivered notifications.", "filename": "https://x.test/assistant",
                    "lineno": 0, "colno": 0},
                   {"message": "ResizeObserver loop limit exceeded", "filename": "https://x.test/assistant", "lineno": 0, "colno": 0},
                   {"message": "Uncaught ResizeObserver loop completed with undelivered notifications.", "filename": "", "lineno": 0}]
        self.assertEqual(self.sent(notices), [])

    def test_a_real_page_error_is_still_reported_next_to_it(self):
        events = [{"message": "ResizeObserver loop completed with undelivered notifications.", "filename": "", "lineno": 0},
                  {"message": "TypeError: x is not a function", "filename": "https://x.test/assets/a.js", "lineno": 9, "colno": 2},
                  # 页面自己的代码里提到这个词、带着堆栈的真报错：照常回传
                  {"message": "ResizeObserver is not defined", "filename": "https://x.test/assets/b.js", "lineno": 3,
                   "error": {"message": "ResizeObserver is not defined", "stack": "ReferenceError: ResizeObserver is not defined\n at b.js:3"}}]
        self.assertEqual(self.sent(events), ["TypeError: x is not a function", "ResizeObserver is not defined"])


if __name__ == "__main__":
    unittest.main()
