"""独立页登记检查（scripts/check-standalone-pages.py）的离线单测：新增没登记的页要被拦，各种来源都认得出，登记不全、登记了却不在的也拦。"""
import importlib.util
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("standalone_pages", ROOT / "scripts" / "check-standalone-pages.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)
APP = "apps/pearnly_x/pearnly_x/"
WHOLE = "<!DOCTYPE html><html></html>"
GOOD = {"how": "Frappe UI", "agreed": "ADR-005"}


class Repo(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = pathlib.Path(self.folder.name)
        subprocess.run(["git", "-c", "core.quotepath=off", "init", "-q"], cwd=self.root, check=True)

    def add(self, name, text=""):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        subprocess.run(["git", "-c", "core.quotepath=off", "add", "-f", name], cwd=self.root, check=True)

    def registry(self, *rows):
        self.add(gate.REGISTRY, "".join("[[page]]\n" + "".join(f'{key} = "{value}"\n' for key, value in row.items()) for row in rows))

    def test_a_new_page_that_is_not_registered_is_refused_whatever_way_it_is_made(self):
        for name, text in ((APP + "www/count.html", "<div></div>"),                        # 网址页，不写 doctype 也算
                           (APP + "www/line/ใหม่.html", ""),                                # 子目录、非英文名
                           (APP + "www/note.md", "# x"),
                           (APP + "inventory/page.py", f"PAGE = '''{WHOLE}'''"),
                           (APP + "inventory/send.py", "Response(body, mimetype='text/html')"),
                           (APP + "inventory/head.py", 'headers = {"Content-Type": "text/html; charset=utf-8"}'),
                           (APP + "templates/box.html", WHOLE),
                           ("frontend/second/index.html", "")):
            with self.subTest(name=name):
                self.registry()
                self.add(name, text)
                self.assertEqual(gate.main(self.root), 1)
                self.assertEqual([line.split("（")[0] for line in gate.problems(gate.discover(self.root), [])], [name])
                self.registry({"page": name, **GOOD})
                self.assertEqual(gate.main(self.root), 0)
                subprocess.run(["git", "-c", "core.quotepath=off", "rm", "-qf", name], cwd=self.root, check=True)

    def test_a_new_route_in_the_line_single_page_is_a_page_of_its_own(self):
        self.add(gate.ROUTER, 'routes: [{ path: "/dms/editor" }, { path: "/erp/count" }]')
        self.registry({"page": gate.ROUTER + "#/dms/editor", **GOOD})
        self.assertEqual(gate.main(self.root), 1)
        self.assertEqual(len(gate.problems(gate.discover(self.root), [{"page": gate.ROUTER + "#/dms/editor", **GOOD}])), 1)

    def test_a_row_needs_the_way_it_is_made_and_who_agreed_when(self):
        found = {"a.html": "网址页"}
        self.assertEqual(gate.problems(found, [{"page": "a.html", "how": "自有样式", "agreed": "用户 2026-12-28 同意"}]), [])
        for row in ({"page": "a.html", "how": "", "agreed": "ADR-005"}, {"page": "a.html", "how": "x", "agreed": "用户同意了"}, {"page": "a.html", "how": "x"}):
            self.assertEqual(len(gate.problems(found, [row])), 1, row)

    def test_a_row_for_a_page_that_is_gone_or_listed_twice_is_refused(self):
        row = {"page": "a.html", **GOOD}
        self.assertEqual(len(gate.problems({}, [row])), 1)
        self.assertEqual(len(gate.problems({"a.html": "网址页"}, [row, row])), 1)

    def test_parts_of_pages_and_tests_are_not_pages(self):
        for name, text in ((APP + "printing/templates/part.html", "<div></div>"), (APP + "test_page.py", WHOLE), ("frontend/tests/a.html", ""),
                           (APP + "www/page.py", "def get_context(context): pass"), (APP + "mail.py", "part = 'text/html'")):
            self.add(name, text)
        self.assertEqual(gate.discover(self.root), {})


class RealRepo(unittest.TestCase):
    def test_every_page_of_this_repository_is_registered(self):
        self.assertEqual(gate.main(), 0)


if __name__ == "__main__":
    unittest.main()
