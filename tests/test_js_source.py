"""JS 源码切段（`scripts/js_source.py`）：闸门只看代码那部分，切错就会漏查。12-24：正则里一个单引号让吞错闸门漏看 5 个文件后半段的 39 处 catch。

装了 typescript（`frontend/assistant` 装过依赖）时另拿全仓前端文件与它的语法树逐段对；CI 里必须对（``JS_TRUTH=1``），本机没装就跳过。
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import js_source  # noqa: E402

spec = importlib.util.spec_from_file_location("check_swallowed_errors", ROOT / "scripts" / "check-swallowed-errors.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)
ASSISTANT = ROOT / "frontend" / "assistant"
AFTER = "\ntry { go(); } catch (error) { }\n"


class NothingAfterItIsLost(unittest.TestCase):
    """每种写法后面跟一个吞错：都要看得见，且只看见这一个。"""

    SOURCES = {
        "a single quote in a regex": "const clean = text.replace(/'/g, '');",
        "a double quote in a regex": 'const clean = text.replace(/"/g, "");',
        "a backtick in a regex": "const parts = text.split(/`/);",
        "quotes in a regex class with a slash": "const bad = /[/'\"`]/.test(name);",
        "an escaped slash and a quote": r"const url = /https?:\/\/[^']+/.exec(text);",
        "a regex after return": "const f = (x) => { return /'/.test(x); };",
        "a regex after a condition": "if (ready) /'/.test(name) && go();",
        "a division, not a regex": "const half = total / 2, rest = (a + b) / count, third = list[0] / 3; // it's half",
        "quotes inside a template": "const html = `<a title=\"it's\">${name}</a>`;",
        "a template inside a template": "const html = `<ul>${rows.map((r) => `<li class='x'>${r['a']} }</li>`).join('')}</ul>`;",
        "a brace in a string inside a template": "const t = `${x ? '}' : \"{\"} don't`;",
        "quotes in comments": "// it's a comment\n/* \"another' ` one */",
        "a url in a string": "const home = 'https://example.test'; const any = \"image/*\";",
        "an escaped quote": r"const s = 'it\'s';",
        "a comment that looks like a catch": "// p.catch(() => null)\nconst s = 'try {} catch (e) {}';",
    }

    def test_each_form(self):
        for name, source in self.SOURCES.items():
            with self.subTest(name):
                found = list(gate.catches(source + AFTER, "a.js"))
                self.assertEqual(len(found), 1, found)
                self.assertEqual(found[0][0], source.count("\n") + 2)
                self.assertEqual(gate.classify(found[0][2], found[0][4]), "empty")

    def test_catches_inside_a_template_are_code(self):
        found = list(gate.catches("const a = `${load().catch(() => null)}`;", "a.js"))
        self.assertEqual([gate.classify(row[2], row[4]) for row in found], ["empty"])

    def test_a_throw_only_in_a_comment_or_a_string_does_not_count(self):
        for body in ("/* throw */", "say('throw it');", "// pearnlyCaught(error)\n"):
            row = next(gate.catches("try { go(); } catch (error) { %s }" % body, "a.js"))
            self.assertNotIn(gate.classify(row[2], row[4]), ("rethrow", "report"), body)

    def test_jsx_text_and_types(self):
        source = "const T = <T,>(x: T) => x;\nconst V = () => <p title=\"it's\">Don't {list.map((r) => <b key={r}>{r}'s</b>)} <br /></p>;\nconst less = a < b;"
        self.assertEqual(len(list(gate.catches(source + AFTER, "a.tsx"))), 1)

    def test_only_the_script_of_a_vue_file_is_code(self):
        source = "<template><p>Don't catch (e) { }</p></template>\n<script setup lang=\"ts\">\nconst a = /'/;" + AFTER + "</script>\n<style>a { content: '\"' }</style>"
        self.assertEqual(len(list(gate.catches(source, "a.vue"))), 1)

    def test_length_and_lines_stay(self):
        for source in self.SOURCES.values():
            masked = js_source.mask(source, "a.js")
            self.assertEqual((len(masked), masked.count("\n")), (len(source), source.count("\n")))


class NeverSkippedInSilence(unittest.TestCase):
    def test_source_that_cannot_be_read_is_an_error(self):
        for source in ("const a = `never closed;", "/* never closed", "const a = 'never closed;\nconst b = 1;", "const a = `${ {b: 1 `;"):
            with self.subTest(source), self.assertRaises(js_source.Unreadable):
                js_source.mask(source, "a.js")

    def test_the_gate_fails_on_it(self):
        real = gate.files
        gate.files = lambda: iter([("apps/x/x/public/a.js", "const a = 'never closed;\n")])
        try:
            self.assertEqual(gate.main([]), 1)
        finally:
            gate.files = real


class SameAsTypeScript(unittest.TestCase):
    def test_every_frontend_file(self):
        if not (ASSISTANT / "node_modules" / "typescript").is_dir() or not shutil.which("node"):
            if os.environ.get("JS_TRUTH"):
                self.fail("typescript is not installed in frontend/assistant")
            self.skipTest("typescript is not installed in frontend/assistant")
        texts = dict(gate.files())
        truth = json.loads(subprocess.run(["node", str(ROOT / "scripts/js-truth.cjs"), str(ASSISTANT)], input=json.dumps(list(texts)), cwd=ROOT,
                                          capture_output=True, text=True, check=True).stdout)
        self.assertGreater(len(texts), 300)
        for name, text in texts.items():
            with self.subTest(name):
                raw = text.encode("utf-16-le")
                at = (lambda index: index) if len(raw) == 2 * len(text) else (lambda index: len(raw[:2 * index].decode("utf-16-le")))
                self.assertEqual(truth[name]["errors"], 0)
                mine = {(start, end) for kind, start, end in js_source.spans(text, name)
                        if kind != js_source.COMMENT and end > start and not (name.endswith(".vue") and kind == js_source.TEXT)}
                self.assertEqual(mine, {(at(start), at(end)) for start, end in truth[name]["spans"]})
                masked = js_source.mask(text, name)
                found = {m.start("word") for m in re.finditer(r"\.\s*(?P<word>catch)\s*\(", masked)} | {
                    m.start() for m in re.finditer(r"\bcatch\b\s*(\([^)]*\))?\s*\{", masked)}
                self.assertEqual(found, {at(index) for index in truth[name]["catches"]})


if __name__ == "__main__":
    unittest.main()
