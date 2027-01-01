"""页面 JS 报错回传（pearnly_core.desk.client_errors）：去个人信息、同一条一小时只记一次、按人 / 按站限频；访客只收 LINE 单页、按 IP 限频。"""
import importlib
import json
import pathlib
import re
import sys
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "apps" / "pearnly_core"))


class Cache:
    def __init__(self):
        self.values = {}

    def get_value(self, key):
        return self.values.get(key)

    def set_value(self, key, value, expires_in_sec=None):
        self.values[key] = value


def fake_frappe():
    frappe = types.ModuleType("frappe")
    frappe.cache = Cache()
    frappe.session = types.SimpleNamespace(user="staff@x")
    frappe.logged = []
    frappe.log_error = lambda title, message: frappe.logged.append((title, json.loads(message)))
    frappe.whitelist = lambda **kw: (lambda fn: fn)
    frappe.local = types.SimpleNamespace(request_ip="203.0.113.7")
    return frappe


class ClientErrors(unittest.TestCase):
    def setUp(self):
        self.frappe = fake_frappe()
        sys.modules["frappe"] = self.frappe
        sys.modules.pop("pearnly_core.desk.client_errors", None)
        self.module = importlib.import_module("pearnly_core.desk.client_errors")
        self.addCleanup(sys.modules.pop, "frappe", None)

    def test_personal_data_and_query_strings_are_removed(self):
        self.module.report(message="Cannot read x of undefined for somchai@mail.co.th 0812345678",
                           source="https://erp.example/assets/a.js?v=1#x", line=12, column=3,
                           stack="at f (https://erp.example/desk/pearnly-sales/SD-0105545112901?q=นาย)",
                           route="/desk/pearnly-sales/view")
        title, entry = self.frappe.logged[0]
        self.assertTrue(title.startswith("Browser error: "))
        text = json.dumps(entry, ensure_ascii=False)
        for secret in ("somchai@", "0812345678", "0105545112901", "?v=1", "?q=", "นาย"):
            self.assertNotIn(secret, text)
        self.assertEqual((entry["line"], entry["column"], entry["route"]), (12, 3, "/desk/pearnly-sales/view"))

    def test_the_same_error_is_logged_once_and_each_user_is_capped(self):
        for _ in range(3):
            self.module.report(message="boom", source="/assets/x.js", line=1, route="/desk/pearnly-home")
        self.assertEqual(len(self.frappe.logged), 1)
        for n in range(40):
            self.module.report(message=f"boom {n}", source="/assets/x.js", line=n + 2, route="/desk/pearnly-home")
        self.assertEqual(len(self.frappe.logged), self.module.PER_USER)

    def test_empty_reports_and_guests_outside_the_line_pages_are_ignored(self):
        self.assertEqual(self.module.report(message="", stack=""), {"ok": False})
        self.frappe.session.user = "Guest"
        self.assertEqual(self.module.report(message="boom", route="/desk/pearnly-home"), {"ok": False})
        self.assertEqual(self.module.report(message="boom", route="/assistant"), {"ok": False})
        self.assertEqual(self.frappe.logged, [])

    def test_guests_on_the_ticket_editor_are_heard_at_the_address_it_really_opens(self):
        """LINE 编辑页换到票据后开的是前端包的静态页，人在那里没有登录：地址照交接页里写的那个核，不另抄（D-179）。"""
        handoff = (ROOT / "apps/pearnly_dms/pearnly_dms/www/liff/dms-booking.html").read_text()
        opened = re.search(r'var APP_URL = "([^"]+)"', handoff).group(1)
        self.frappe.session.user = "Guest"
        self.frappe.local.request_ip = "203.0.113.9"
        self.assertEqual(self.module.report(message="render failed", route=opened)["ok"], True)
        self.assertEqual(self.module.report(message="x", route="/assets/frappe/other.html")["ok"], False)
        self.assertEqual(len(self.frappe.logged), 1)

    def test_the_query_goes_but_the_line_numbers_of_the_stack_stay(self):
        stack = "at f (https://x.test/a.js?v=ab12cd:526:14)\nat https://x.test/liff/p?ticket=S#k:3:1\nat https://x.test/b?t=S"
        self.assertEqual(self.module.clean(stack, 500), "at f (https://x.test/a.js:526:14)\nat https://x.test/liff/p:3:1\nat https://x.test/b")

    def test_website_pages_of_the_product_sites_load_the_reporter(self):
        hooks = (ROOT / "apps/pearnly_core/pearnly_core/hooks.py").read_text()
        line = next(row for row in hooks.splitlines() if row.startswith("web_include_js ="))
        self.assertLess(line.index("desk/errors.js"), line.index("desk/keyboard.js"))

    def test_guests_on_the_line_pages_are_capped_per_address_and_together(self):
        self.frappe.session.user = "Guest"
        for n in range(15):
            self.module.report(message=f"boom {n}", source="/assets/a.js", line=n, route="/pearnly-app/dms/editor")
        self.assertEqual(len(self.frappe.logged), self.module.PER_GUEST_IP)
        self.module.report(message="other", route="/liff/dms-booking")
        self.assertEqual(len(self.frappe.logged), self.module.PER_GUEST_IP)
        for n in range(200):
            self.frappe.local.request_ip = f"198.51.100.{n}"
            self.module.report(message=f"ip {n}", source="/assets/a.js", line=n, route="/liff/dms-booking")
        self.assertEqual(len(self.frappe.logged), self.module.PER_GUEST_SITE)
        self.frappe.session.user = "staff@x"
        self.module.report(message="staff still counted", route="/desk/pearnly-home")
        self.assertEqual(len(self.frappe.logged), self.module.PER_GUEST_SITE + 1)
        self.frappe.local.request_ip = ""
        self.frappe.session.user = "Guest"
        self.assertEqual(self.module.report(message="no address", route="/liff/dms-booking")["ok"], False)

    def test_the_line_pages_and_the_cc_page_load_the_reporter(self):
        for page in ("apps/pearnly_core/pearnly_core/www/pearnly-app.html", "apps/pearnly_core/pearnly_core/www/assistant.html",
                     "apps/pearnly_dms/pearnly_dms/www/liff/dms-booking.html"):
            html = (ROOT / page).read_text()
            tag = "versioned_asset('pearnly_core', 'desk/errors.js')"
            self.assertIn(tag, html, page)
            self.assertLess(html.index(tag), html.index("<script", html.index("<head")) + 200, page)
        # LINE 编辑页直接开的是前端包自己的 index.html（静态文件，不过 Jinja、挂不了 `versioned_asset`）：由包自己带，且最先跑（D-179）
        entry = (ROOT / "frontend/src/main.ts").read_text()
        self.assertEqual(re.findall(r'^import .*"([^"]+)";', entry, re.M)[0], "../../apps/pearnly_core/pearnly_core/public/desk/errors.js")
        self.assertIn("pearnlyReportError", entry)
        self.assertIn("pearnlyReportError", (ROOT / "frontend/assistant/src/components/error-boundary.tsx").read_text())


class AssistantPage(unittest.TestCase):
    def test_a_page_that_fails_to_open_leaves_its_reason_in_the_log(self):
        """Frappe 渲染网页出错直接出错误页、哪里都不记（12-28 偶发一次 500 查不到原因，D-238）：对话页先记一条再照原样抛；跳转、没权限不记。"""
        source = (ROOT / "apps/pearnly_core/pearnly_core/www/assistant.py").read_text(encoding="utf-8")
        body = source[source.index("def get_context("):source.index("def _fill(")]
        frappe, logged = types.SimpleNamespace(Redirect=type("Redirect", (Exception,), {}), PermissionError=PermissionError), []
        frappe.log_error = lambda title: logged.append(title)
        for error, count in ((ValueError("x"), 1), (frappe.Redirect(), 0), (PermissionError(), 0)):
            logged.clear()

            def fill(context, error=error):
                raise error
            scope = {"frappe": frappe, "_fill": fill}
            exec(body, scope)
            with self.assertRaises(type(error)):
                scope["get_context"]({})
            self.assertEqual(len(logged), count)

    def test_a_visitor_page_rendered_outside_a_web_request_still_redirects(self):
        """每次迁移后 Frappe 在后台重建网页搜索索引，用访客身份把对话页渲染一遍：那里的请求是造出来的，没有 `cookie_manager`
        （12-31 部署每站一条 Error Log）。照样跳转、不记错；真请求照旧留两分钟的记号。"""
        source = (ROOT / "apps/pearnly_core/pearnly_core/www/assistant.py").read_text(encoding="utf-8")
        body = source[source.index("def get_context("):]
        for cookies in (None, []):
            local, logged = types.SimpleNamespace(site="a.example", flags=types.SimpleNamespace()), []
            if cookies is not None:
                local.cookie_manager = types.SimpleNamespace(set_cookie=lambda name, *a, **kw: cookies.append(name))
            frappe = types.SimpleNamespace(
                Redirect=type("Redirect", (Exception,), {}), PermissionError=PermissionError, local=local,
                session=types.SimpleNamespace(user="Guest"), request=types.SimpleNamespace(cookies={}),
                log_error=lambda title: logged.append(title))
            gate = types.SimpleNamespace(assistant_gate=lambda *a: ("https://entry.example/", True),
                                         set_entry_mark=lambda set_cookie: set_cookie("mark", "1"))
            scope = {"frappe": frappe, "login_redirect": gate, "assistant_entry_url": lambda: "https://entry.example"}
            exec(body, scope)
            with self.assertRaises(frappe.Redirect):
                scope["get_context"]({})
            self.assertEqual((local.flags.redirect_location, logged), ("https://entry.example/", []))
            self.assertEqual(cookies, None if cookies is None else ["mark"])


if __name__ == "__main__":
    unittest.main()
