"""智能体入口 fatcc.com（ADR-019）的离线检查：纯约定、计费查询、入口站点封口、Keycloak 登录配置、生成的登录页。

不连库、不连 Keycloak：Frappe 用最小替身。
"""
import importlib.util
import json
import pathlib
import re
import shutil
import subprocess
import sys
import types
import unittest
from unittest import mock
from urllib.parse import parse_qs, quote, urlsplit

ROOT = pathlib.Path(__file__).resolve().parents[1]
CONTROL = ROOT / "apps/pearnly_control/pearnly_control"
ISSUER = "https://auth.pearnly.com/realms/pearnly-business"
COWORK = "https://auth.pearnly.com/realms/pearnly-cowork"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


contracts = _load("entry_contracts", CONTROL / "assistant_entry/contracts.py")


class ContractTests(unittest.TestCase):
    def test_login_site_issuer(self):
        self.assertEqual(contracts.login("  Somchai@Example.COM "), "somchai@example.com")
        for bad in ("", "a b", "x" * 300):
            with self.assertRaises(contracts.ContractError):
                contracts.login(bad)
        self.assertEqual(contracts.site("AcMe-Cowork.pearnly.com"), "acme-cowork.pearnly.com")
        for bad in ("evil.com/x", "-a.pearnly.com", "localhost", "a.pearnly.com:8000"):
            with self.assertRaises(contracts.ContractError):
                contracts.site(bad)
        self.assertEqual(contracts.issuer(ISSUER + "/"), ISSUER)
        with self.assertRaises(contracts.ContractError):
            contracts.issuer("https://evil.com/not-a-realm")

    def test_language_defaults_to_thai(self):
        self.assertEqual(contracts.lang("zh-CN,zh;q=0.9,en;q=0.8"), "zh")
        self.assertEqual(contracts.lang("en-US"), "en")
        self.assertEqual(contracts.lang("ja-JP,fr"), "ja")
        self.assertEqual(contracts.lang("ko-KR,fr"), "th")
        self.assertEqual(contracts.lang(""), "th")

    def test_entry_token_is_derived_not_the_root(self):
        token = contracts.entry_token("root-secret")
        self.assertEqual(token, contracts.entry_token("root-secret"))
        self.assertNotEqual(token, contracts.entry_token("other"))
        self.assertNotIn("root-secret", token)
        with self.assertRaises(contracts.ContractError):
            contracts.entry_token("")

    def test_issuer_order_puts_last_used_first(self):
        self.assertEqual(contracts.ordered_issuers([ISSUER, COWORK, ISSUER], COWORK), [COWORK, ISSUER])
        self.assertEqual(contracts.ordered_issuers([], COWORK), [])

    def test_authorize_url(self):
        url = contracts.authorize_url(COWORK, redirect_uri="https://fatcc.com/cb", state="s", nonce="n",
                                      challenge="c", login_hint="somchai", locale="zh", silent=True)
        parts = urlsplit(url)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        self.assertEqual(parts.path, "/realms/pearnly-cowork/protocol/openid-connect/auth")
        self.assertEqual(query["client_id"], "pearnly-ai")
        self.assertEqual(query["code_challenge_method"], "S256")
        self.assertEqual(query["ui_locales"], "zh-CN")
        # 日文（11-08）：入口登录主题 pearnly-ai 补了日文
        ja = contracts.authorize_url(COWORK, redirect_uri="https://fatcc.com/cb", state="s", nonce="n",
                                     challenge="c", login_hint="somchai", locale="ja")
        self.assertEqual(parse_qs(urlsplit(ja).query)["ui_locales"], ["ja"])
        self.assertEqual(query["prompt"], "none")
        self.assertEqual(query["login_hint"], "somchai")
        self.assertEqual(contracts.site_entry_url("acme-cowork.pearnly.com"),
                         "https://acme-cowork.pearnly.com/api/method/pearnly_core.identity.begin_login?redirect_to=/assistant")
        # 入口页这次显示的语言带给站点（按系统语言自动显示的也带），点选的另注明；不认识的不带
        self.assertEqual(contracts.site_entry_url("acme-cowork.pearnly.com", "en"),
                         "https://acme-cowork.pearnly.com/api/method/pearnly_core.identity.begin_login"
                         "?redirect_to=/assistant&locale=en")
        self.assertEqual(contracts.site_entry_url("acme-cowork.pearnly.com", "zh", picked=True),
                         "https://acme-cowork.pearnly.com/api/method/pearnly_core.identity.begin_login"
                         "?redirect_to=/assistant&locale=zh&picked=1")
        self.assertTrue(contracts.site_entry_url("acme-cowork.pearnly.com", "ja").endswith("&locale=ja"))
        self.assertNotIn("locale", contracts.site_entry_url("acme-cowork.pearnly.com", "fr&x=1", picked=True))



class GoTests(unittest.TestCase):
    """交给公司站点登录时带上入口页这次显示的语言（用户 2026-10-13：泰文系统的新电脑，登录页是泰文，
    进去却是账号里存的中文）。点选过的只算这一次登录。"""

    def setUp(self):
        self.cookies, self.deleted = {}, []
        native = types.ModuleType("frappe")
        native._ = lambda text: text
        native.conf = {}
        native.local = types.SimpleNamespace(
            request=types.SimpleNamespace(cookies=self.cookies, headers={"Accept-Language": "th-TH,th;q=0.9,en;q=0.8"}),
            response={}, cookie_manager=types.SimpleNamespace(set_cookie=lambda *a, **kw: None,
                                                              delete_cookie=self.deleted.append))
        package = types.ModuleType("pearnly_control.assistant_entry")
        package.contracts = contracts
        account = types.ModuleType("pearnly_core.account")
        account.oidc_http = types.ModuleType("pearnly_core.account.oidc_http")
        modules = {"frappe": native, "requests": types.ModuleType("requests"),
                   "pearnly_control": types.ModuleType("pearnly_control"), "pearnly_control.assistant_entry": package,
                   "pearnly_control.assistant_entry.contracts": contracts,
                   "pearnly_core": types.ModuleType("pearnly_core"), "pearnly_core.account": account,
                   "pearnly_core.account.oidc_http": account.oidc_http}
        patcher = mock.patch.dict(sys.modules, modules)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.native = native
        self.entry = _load("entry_go", CONTROL / "assistant_entry/entry.py")

    def go(self):
        self.entry.go({"site": "acme-cowork.pearnly.com", "product": "cowork"}, {"typed": "somchai"}, [])
        location = urlsplit(self.native.local.response["location"])
        self.assertEqual(location.path, "/api/method/pearnly_core.identity.begin_login")
        return {k: v[0] for k, v in parse_qs(location.query).items()}

    def test_the_language_shown_by_the_system_goes_along(self):
        self.assertEqual(self.go(), {"redirect_to": "/assistant", "locale": "th"})
        self.assertEqual(self.deleted, [])

    def test_a_click_counts_for_this_sign_in_only(self):
        self.cookies.update({"pearnly_locale": "zh", "pearnly_locale_picked": "1"})
        self.assertEqual(self.go(), {"redirect_to": "/assistant", "locale": "zh", "picked": "1"})
        self.assertEqual(self.deleted, ["pearnly_locale_picked"])



class RememberedIssuerTests(unittest.TestCase):
    """记住上次的账号池（2026-11-03）：Frappe 16.33.0 写 Cookie 时 URL 编码（frappe/auth.py flush_cookies 的
    quote(value.encode("utf-8"))），读回要先 unquote 才过得了 contracts.issuer；以前直接读原值，fatcc.com 的
    「先静默确认登录」从 10-10 起没生效过。"""

    setUp = GoTests.setUp

    def test_a_cookie_written_the_frappe_way_reads_back_and_passes_the_issuer_check(self):
        written = quote(ISSUER.encode("utf-8"))          # 与 Frappe CookieManager.flush_cookies 同一写法
        self.assertEqual(written, "https%3A//auth.pearnly.com/realms/pearnly-business")
        with self.assertRaises(contracts.ContractError):
            contracts.issuer(written)                    # 原值本身过不了校验（缺陷的样子）
        self.cookies[self.entry.ISSUER_COOKIE] = written
        self.assertEqual(self.entry._remembered(self.entry.ISSUER_COOKIE), ISSUER)
        self.assertTrue(contracts.issuer(self.entry._remembered(self.entry.ISSUER_COOKIE)) == ISSUER)
        calls = []
        self.entry._authorize = lambda issuer, **kw: calls.append((issuer, kw)) or "https://auth/silent"
        self.assertEqual(self.entry.resume_url(), "https://auth/silent")
        self.assertEqual(calls, [(ISSUER, {"silent": True, "site": ""})])

    def test_an_unencoded_value_and_no_cookie_still_behave(self):
        self.entry._authorize = lambda issuer, **kw: "https://auth/silent"
        self.cookies[self.entry.ISSUER_COOKIE] = ISSUER   # 未编码的值解码后不变
        self.assertEqual(self.entry.resume_url(), "https://auth/silent")
        self.cookies.clear()
        self.assertEqual(self.entry.resume_url(), "")     # 不记得：显示登录页
        self.cookies[self.entry.ISSUER_COOKIE] = quote("https://evil.com/x".encode("utf-8"))
        self.assertEqual(self.entry.resume_url(), "")

class SiteSwitchTests(unittest.TestCase):
    """CC 里切换站点（2026-11-04）：A 站的 ERP 账号登着，打开 B 站对话页 → B 送来入口并带 ``?site=B`` → 静默确认通过
    （记住的是 A 的账号池）。以前回调按身份 `go(A)`，用户看起来点了没反应，120 秒内再点就落到 B 自己的 Keycloak 登录页；
    现在身份进不了 B 就回入口登录页换账号，进得了直接进 B。不带 site 的行为不变。"""

    setUp = GoTests.setUp

    def run_callback(self, saved, sites, last=""):
        self.cookies.pop(self.entry.SITE_COOKIE, None)
        if last:
            self.cookies[self.entry.SITE_COOKIE] = last
        self.entry._take = lambda key: dict(saved)
        self.entry._verify = lambda code, state: ({"sub": "u1", "preferred_username": "somchai"}, "id-token")
        self.entry._billing = lambda action, **kw: {"sites": [{"site": name, "product": "erp"} for name in sites]}
        self.entry._remember = lambda *a: None
        self.entry._store = lambda: types.SimpleNamespace(set_value=lambda *a, **kw: None)
        self.native.conf["pearnly_assistant_entry"] = 1
        self.native.conf["pearnly_assistant_entry_url"] = "https://fatcc.com"
        self.entry.callback(code="c", state="s")
        return self.native.local.response["location"]

    def silent(self, site=""):
        return {"issuer": ISSUER, "verifier": "v", "nonce": "n", "silent": True, "site": site}

    def test_the_wanted_site_is_entered_when_the_identity_may(self):
        location = self.run_callback(self.silent("b.pearnly.com"), ["a.pearnly.com", "b.pearnly.com"], last="a.pearnly.com")
        self.assertTrue(location.startswith("https://b.pearnly.com/api/method/pearnly_core.identity.begin_login"), location)

    def test_a_site_the_identity_cannot_enter_goes_back_to_the_entry_sign_in(self):
        # 旧代码在这里是 go(a.pearnly.com)：送回原站
        self.assertEqual(self.run_callback(self.silent("b.pearnly.com"), ["a.pearnly.com"]),
                         "https://fatcc.com/?fresh=1&site=b.pearnly.com")
        self.assertEqual(self.run_callback(self.silent("b.pearnly.com"), []), "https://fatcc.com/?fresh=1&site=b.pearnly.com")

    def test_without_a_site_nothing_changes(self):
        self.assertTrue(self.run_callback(self.silent(), ["a.pearnly.com"]).startswith("https://a.pearnly.com/"))
        self.assertTrue(self.run_callback(self.silent(), ["a.pearnly.com", "b.pearnly.com"], last="b.pearnly.com")
                        .startswith("https://b.pearnly.com/"))
        self.assertTrue(self.run_callback(self.silent(), ["a.pearnly.com", "b.pearnly.com"]).startswith("https://fatcc.com/?pick="))
        self.assertEqual(self.run_callback(self.silent(), []), "https://fatcc.com/?none=1")

    def test_the_site_is_checked_before_it_is_kept(self):
        calls = []
        self.entry._authorize = lambda issuer, **kw: calls.append(kw) or "https://auth/silent"
        self.cookies[self.entry.ISSUER_COOKIE] = ISSUER
        self.entry.resume_url("B.pearnly.com")
        self.entry.resume_url("evil.com/x?y")
        self.entry.resume_url()
        self.assertEqual(calls, [{"silent": True, "site": "b.pearnly.com"}, {"silent": True, "site": ""},
                                 {"silent": True, "site": ""}])

    def test_the_entry_page_passes_the_site_along(self):
        page = (CONTROL / "www/ai.py").read_text(encoding="utf-8")
        self.assertIn('entry.resume_url(args.get("site") or "")', page)
        self.assertIn("get('site')", (CONTROL / "www/ai.html").read_text(encoding="utf-8"))


class TypedAccountTests(unittest.TestCase):
    """输谁就是谁（2026-12-20 两台测试机：输 A 登进 B，错密码也进）：填了账号的登录先静默确认，账号池里有人登着就
    先结束那次登录，绝不拿旧身份进站。真 Keycloak、真浏览器的回归在 scripts/entry-login-lab.sh。"""

    def setUp(self):
        GoTests.setUp(self)
        self.native.conf.update({"pearnly_assistant_entry": 1, "pearnly_assistant_entry_url": "https://fatcc.com"})
        self.kept, self.calls = {}, []
        store = types.SimpleNamespace(set_value=lambda key, value, **kw: self.kept.__setitem__(key, value))
        self.entry._store = lambda: store
        self.entry._take = lambda key: self.kept.pop(key, None) or {}
        self.entry._authorize = lambda issuer, **kw: self.calls.append((issuer, kw)) or "https://auth/next"
        self.entry._discovery = lambda issuer: {"end_session_endpoint": issuer + "/logout"}
        self.entry._verify = lambda code, saved: ({"sub": "someone-else"}, "old-id-token")
        self.pools, self.asked = [{"issuer": COWORK, "products": ["cowork"], "here": False}], []
        self.native.local.cookie_manager.set_cookie = lambda name, value, **kw: self.cookies.__setitem__(name, quote(value))
        self.native.local.cookie_manager.delete_cookie = lambda name: self.cookies.pop(name, None)
        self.entry._billing = lambda action, **kw: (self.asked.append(kw) or {"pools": self.pools} if action == "issuers"
                                                    else self.fail("旧身份不能拿去查站点"))
        self.entry._remember = lambda *a: self.fail("旧身份不能记成上次的账号池")

    BOTH = ({"issuer": ISSUER, "products": ["erp", "dms"], "here": False}, {"issuer": COWORK, "products": ["cowork"], "here": False})

    def been(self, *rows):
        """这台设备登录过的地方。"""
        self.cookies[self.entry.PLACES_COOKIE] = quote(json.dumps(rows))

    def pool_of(self, *args):
        """start 去了哪个池；问产品时回产品清单。"""
        reply = self.entry.start(*args)
        return reply.get("choices") or self.calls.pop()[0]

    def back(self, ended=False, login="somying", typed="", **answer):
        self.kept["pearnly_ai_state:s"] = {"issuer": COWORK, "verifier": "v", "nonce": "n", "silent": True, "site": "",
                                           "login": login, "ended": ended, "typed": typed}
        self.entry.callback(state="s", **answer)
        return self.native.local.response["location"]

    def test_the_typed_account_is_checked_silently_first(self):
        self.assertEqual(self.entry.start("SomYing"), {"url": "https://auth/next"})
        self.assertEqual(self.calls, [(COWORK, {"silent": True, "login": "somying", "came": ""})])

    def test_a_name_in_both_pools_asks_once_then_remembers(self):
        # 用户 12-24 定：两边都有的名字，新设备第一次点一下 ERP / Cowork，登进去就记住
        self.pools = list(self.BOTH)
        self.cookies[self.entry.ISSUER_COOKIE] = quote(COWORK)   # 上次用过的池可能是别人登的，不拿来猜
        self.assertEqual(self.pool_of("somying"), [["erp", "dms"], ["cowork"]])
        self.assertNotIn(self.entry.TRIED_COOKIE, self.cookies)
        self.assertEqual(self.pool_of("somying", "", "cowork"), COWORK)
        self.assertEqual(self.pool_of("somying", "", "dms"), ISSUER)
        self.assertEqual(self.pool_of("somying", "", "other"), [["erp", "dms"], ["cowork"]])   # 编出来的产品不算选过
        self.cookies.pop(self.entry.TRIED_COOKIE)
        self.been(["acme-erp.pearnly.com", "erp", "somying"], ["b.pearnly.com", "cowork", "someone"])
        self.assertEqual(self.pool_of("SomYing"), ISSUER)
        self.cookies.pop(self.entry.TRIED_COOKIE)
        self.assertEqual(self.pool_of("other"), [["erp", "dms"], ["cowork"]])   # 别的账号登过不算

    def test_a_failed_sign_in_asks_again_even_from_a_company_page(self):
        # 点错产品，或同一台设备上换成另一个同名的人：密码不对回来再填，不能一直送去同一边
        self.pools = [{**self.BOTH[0], "here": True}, self.BOTH[1]]
        self.been(["acme-erp.pearnly.com", "erp", "somying"])
        self.assertEqual(self.pool_of("somying", "acme-erp.pearnly.com"), ISSUER)
        self.assertEqual(self.pool_of("somying", "acme-erp.pearnly.com"), [["erp", "dms"], ["cowork"]])
        self.assertEqual(self.pool_of("somying"), [["erp", "dms"], ["cowork"]])
        self.pools = [self.BOTH[1]]
        self.assertEqual(self.pool_of("somying"), COWORK)   # 只在一个池的从不问

    def test_a_name_in_both_pools_follows_the_company_the_visitor_came_from(self):
        self.pools = [{**self.BOTH[0], "here": True}, self.BOTH[1]]
        self.been(["b.pearnly.com", "cowork", "somying"])
        self.assertEqual(self.pool_of("somying", "Acme-ERP.pearnly.com"), ISSUER)
        self.assertEqual(self.asked.pop(), {"login": "somying", "site": "acme-erp.pearnly.com"})
        self.cookies.pop(self.entry.TRIED_COOKIE)
        self.pools = list(self.BOTH)   # 那家不在这个账号的池里（或没登记）：按上次登进的
        for site in ("", "evil.com/x?y", "nowhere.pearnly.com"):
            self.assertEqual(self.pool_of("somying", site), COWORK)
            self.cookies.pop(self.entry.TRIED_COOKIE)

    def test_only_a_sign_in_that_was_cut_short_is_not_a_failure(self):
        self.cookies[self.entry.TRIED_COOKIE] = "somying"
        self.back(error="temporarily_unavailable", login="", typed="")   # 打开入口时的静默确认没过：不碰
        self.assertIn(self.entry.TRIED_COOKIE, self.cookies)
        self.back(error="temporarily_unavailable", login="", typed="somying")
        self.assertNotIn(self.entry.TRIED_COOKIE, self.cookies)

    def test_the_company_is_kept_until_the_sign_in_is_done(self):
        # 密码页停太久、旧登录没结束成而回到登录页时，还得知道从哪家来的：不然同名的人再填就去了另一个产品的池
        site, state = "acme-erp.pearnly.com", {"issuer": ISSUER, "verifier": "v", "nonce": "n", "silent": True, "site": ""}
        self.pools = [{**self.BOTH[0], "here": True}, self.BOTH[1]]
        self.entry.start("somying", site)
        self.assertEqual(self.calls.pop()[1]["came"], site)

        def back(answer, **saved):
            self.kept["pearnly_ai_state:s"] = {**state, "came": site, **saved}
            self.entry.callback(state="s", **answer)
            return self.native.local.response["location"]
        back({"error": "login_required"}, login="somying")
        self.assertEqual(self.calls.pop()[1]["came"], site)
        query = {k: v[0] for k, v in parse_qs(urlsplit(back({"code": "c"}, login="somying")).query).items()}
        self.entry.after_sign_out(query["state"])
        self.assertEqual(self.calls.pop()[1]["came"], site)
        page = "https://fatcc.com/?fresh=1&site=" + site
        self.assertEqual(back({"code": "c"}, login="somying", ended=True), page)
        self.assertEqual(back({"error": "temporarily_unavailable"}, login="", silent=False), page)

    def test_nobody_signed_in_goes_on_to_the_password_page(self):
        self.assertEqual(self.back(error="login_required"), "https://auth/next")
        self.assertEqual(self.calls, [(COWORK, {"login_hint": "somying", "came": "", "typed": "somying"})])

    def test_somebody_signed_in_is_signed_out_before_the_typed_account_signs_in(self):
        location = urlsplit(self.back(code="c"))
        query = {k: v[0] for k, v in parse_qs(location.query).items()}
        self.assertEqual(location.path, "/realms/pearnly-cowork/logout")
        self.assertEqual((query["id_token_hint"], query["post_logout_redirect_uri"], query["client_id"]),
                         ("old-id-token", "https://fatcc.com/", "pearnly-ai"))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.entry.after_sign_out(query["state"]), "https://auth/next")
        self.assertEqual(self.calls, [(COWORK, {"silent": True, "login": "somying", "ended": True, "came": ""})])
        self.assertEqual(self.entry.after_sign_out(query["state"]), "")      # 只用一次
        self.assertEqual(self.entry.after_sign_out("forged"), "")

    def test_a_sign_in_that_needs_an_action_is_ended_without_a_hint(self):
        location = self.back(error="interaction_required")
        self.assertIn("/realms/pearnly-cowork/logout?", location)
        self.assertNotIn("id_token_hint", location)

    def test_a_kept_sign_in_that_cannot_be_read_never_stops_on_an_error_page(self):
        # 停在本站报错页，地址栏里就是刚输的密码
        self.native.logger = lambda name: mock.Mock()
        self.entry._verify = mock.Mock(side_effect=RuntimeError("token endpoint is down"))
        location = self.back(code="c")
        self.assertIn("/realms/pearnly-cowork/logout?", location)
        self.assertNotIn("id_token_hint", location)

    def test_a_forgotten_state_confirms_the_pool_that_just_signed_in_not_the_remembered_one(self):
        self.native.conf["pearnly_assistant_entry_default_issuer"] = ISSUER
        self.cookies[self.entry.ISSUER_COOKIE] = quote(COWORK)
        self.entry.callback(code="c", state="gone", iss=ISSUER)
        self.assertEqual(self.calls, [(ISSUER, {"silent": True})])
        for answer in ({"code": "c"}, {"code": "c", "iss": "https://evil.test/realms/pearnly-business"},
                       {"error": "access_denied", "iss": ISSUER}):
            self.entry.callback(state="gone", **answer)
            self.assertEqual(self.native.local.response["location"], "https://fatcc.com/?fresh=1", answer)
        self.assertEqual(len(self.calls), 1)

    def test_a_sign_in_that_survives_the_sign_out_never_gets_in_and_never_loops(self):
        self.assertEqual(self.back(ended=True, code="c"), "https://fatcc.com/?fresh=1")
        self.assertEqual((self.calls, self.kept), ([], {}))

    def test_the_callback_allowance_covers_three_returns_per_sign_in(self):
        api = (CONTROL / "assistant_entry/api.py").read_text(encoding="utf-8")
        limits = dict((name, int(limit)) for limit, name in re.findall(r"@rate_limit\(limit=(\d+), seconds=60\)\ndef (\w+)", api))
        self.assertGreaterEqual(limits["callback"], 3 * limits["start"])


class PlacesTests(unittest.TestCase):
    """「切换账号」：这台设备登录过的地方（入口站点的 Cookie，不是登录凭据），用户 12-24 定。"""

    def setUp(self):
        GoTests.setUp(self)
        self.native.conf.update({"pearnly_assistant_entry": 1, "pearnly_assistant_entry_url": "https://fatcc.com"})
        manager = self.native.local.cookie_manager
        manager.set_cookie = lambda name, value, **kw: self.cookies.__setitem__(name, quote(value))
        manager.delete_cookie = lambda name: self.cookies.pop(name, None)
        self.entry._billing = lambda *a, **kw: self.fail("列出切换名单不能去问计费服务：Cookie 能自己改，那样谁都能不限次数地查账号")

    def enter(self, site, product="erp", also=(), **login):
        rows = [{"site": s, "product": p} for s, p in ((site, product), *also)]
        self.entry.go(rows[0], login, rows)
        return [(p["site"], p["product"], p["login"]) for p in self.entry.places()]

    def test_the_latest_place_comes_first_and_a_site_is_listed_once(self):
        self.enter("a.pearnly.com", typed="somchai")
        self.enter("b.pearnly.com", "cowork", typed="somchai")
        self.assertEqual(self.enter("a.pearnly.com", typed="boss"),
                         [("a.pearnly.com", "erp", "boss"), ("b.pearnly.com", "cowork", "somchai")])

    def test_every_company_of_one_identity_is_listed(self):
        self.assertEqual(self.enter("b.pearnly.com", also=(("a.pearnly.com", "erp"), ("d.pearnly.com", "dms")), typed="boss"),
                         [("b.pearnly.com", "erp", "boss"), ("a.pearnly.com", "erp", "boss"), ("d.pearnly.com", "dms", "boss")])

    def test_a_silent_entry_keeps_the_name_that_was_typed(self):
        # 用邮箱登的，之后静默进来（身份里只有用户名）：仍记邮箱，下次填邮箱才认得
        self.enter("a.pearnly.com", typed="s@acme.co")
        self.assertEqual(self.enter("a.pearnly.com", username="somchai"), [("a.pearnly.com", "erp", "s@acme.co")])
        self.assertEqual(self.enter("n.pearnly.com", username="somchai")[0], ("n.pearnly.com", "erp", "somchai"))

    def test_entering_ends_the_try(self):
        self.cookies[self.entry.TRIED_COOKIE] = "somchai"
        self.enter("a.pearnly.com", typed="somchai")
        self.assertNotIn(self.entry.TRIED_COOKIE, self.cookies)

    def test_the_list_is_bounded_and_a_broken_cookie_is_ignored(self):
        for n in range(12):
            self.enter(f"c{n}.pearnly.com", typed="somchai")
        self.assertEqual([p["site"] for p in self.entry.places()], [f"c{n}.pearnly.com" for n in range(11, 3, -1)])
        for value in ("not json", "{}", '[["a.pearnly.com","erp"]]', '[["evil.com/x","erp","a"]]', "5", '[["a.pearnly.com","hr","a"]]'):
            self.cookies[self.entry.PLACES_COOKIE] = quote(value)
            self.assertEqual(self.entry.places(), [], value)

    def test_the_other_product_of_the_same_name_is_offered_until_it_was_entered(self):
        self.enter("x.pearnly.com", typed="boss")
        self.assertEqual(self.enter("a.pearnly.com", typed="both", others=[["cowork"]]),
                         [("a.pearnly.com", "erp", "both"), ("x.pearnly.com", "erp", "boss"), ("", "cowork", "both")])
        # 别的账号登录不影响这一行；这个账号名后来只剩一边了就去掉
        self.assertIn(("", "cowork", "both"), self.enter("x.pearnly.com", typed="boss"))
        self.assertEqual(self.enter("b.pearnly.com", "cowork", typed="both", others=[["erp", "dms"]]),
                         [("b.pearnly.com", "cowork", "both"), ("x.pearnly.com", "erp", "boss"), ("a.pearnly.com", "erp", "both")])
        self.enter("n.pearnly.com", typed="gone", others=[["cowork"]])
        self.assertNotIn(("", "cowork", "gone"), self.enter("n.pearnly.com", typed="gone"))

    def test_a_place_never_entered_does_not_answer_which_product(self):
        self.enter("a.pearnly.com", typed="both", others=[["cowork"]])
        pools = [{"issuer": ISSUER, "products": ["erp"]}, {"issuer": COWORK, "products": ["cowork"]}]
        self.assertEqual(self.entry._choose_pool(pools, "both", "", "")["issuer"], ISSUER)
        self.cookies[self.entry.PLACES_COOKIE] = quote('[["","cowork","both"]]')
        self.assertIsNone(self.entry._choose_pool(pools, "both", "", ""))

    def test_a_failed_request_shows_the_sign_in_box_with_the_reason(self):
        page = (CONTROL / "www/ai.html").read_text(encoding="utf-8")
        self.assertIn("function fail(text){if(sw)sw.hidden=true;form.hidden=false;err.textContent=text", page)

    def test_every_cc_page_opens_the_same_switch(self):
        # 网页版、手机主屏幕图标、电脑版窗口都是同一页 /assistant、同一个用户菜单
        app = (ROOT / "frontend/assistant/src/assistant.tsx").read_text(encoding="utf-8")
        self.assertIn("`${window.pearnly_entry}/?switch=1`", app)
        self.assertIn("window.pearnly_entry", (ROOT / "apps/pearnly_core/pearnly_core/www/assistant.html").read_text(encoding="utf-8"))
        page = (CONTROL / "www/ai.py").read_text(encoding="utf-8")
        self.assertIn('args.get("switch")', page)


class _Frappe(types.ModuleType):
    class ValidationError(Exception):
        pass

    class PermissionError(Exception):
        pass

    def __init__(self, rows, members, tenants):
        super().__init__("frappe")
        self.rows, self.members, self.tenants = rows, members, tenants
        self.db = types.SimpleNamespace(get_value=self._get_value, exists=lambda *a: False)

    @staticmethod
    def _match(row, filters):
        return all(bool(row.get(k)) if v == ("is", "set") else row.get(k) == v for k, v in filters.items())

    def get_all(self, doctype, filters=None, fields=None, pluck=None, as_list=False):
        if doctype == "Pearnly Tenant":
            names = filters["name"][1]
            return [(n, self.tenants[n]) for n in names if n in self.tenants]
        source = self.rows if doctype == "Pearnly Tenant Site" else self.members
        found = [r for r in source if self._match(r, filters or {})]
        if pluck:
            return [r[pluck] for r in found]
        return [types.SimpleNamespace(**{k: r.get(k) for k in fields}) for r in found]

    def _get_value(self, doctype, filters, fields, as_dict=False):
        if doctype == "Pearnly Tenant Site":
            return next((row[fields] for row in self.rows if row["site"] == filters), None)
        found = [r for r in self.members if self._match(r, filters)]
        return types.SimpleNamespace(**found[0]) if found else None


class RegistryTests(unittest.TestCase):
    def setUp(self):
        rows = [
            {"site": "acme-erp.pearnly.com", "tenant": "T-1", "product": "erp", "issuer": ISSUER,
             "owner_username": "somchai", "owner_email": "s@acme.co", "owner_subject": "sub-b"},
            {"site": "acme-cowork.pearnly.com", "tenant": "T-1", "product": "cowork", "issuer": COWORK,
             "owner_username": "somchai", "owner_email": "s@acme.co", "owner_subject": "sub-c"},
            {"site": "other-erp.pearnly.com", "tenant": "T-2", "product": "erp", "issuer": ISSUER,
             "owner_username": "boss", "owner_email": "b@other.co", "owner_subject": "sub-x"},
        ]
        members = [{"tenant": "T-2", "product": "erp", "username": "clerk", "email": "c@other.co", "subject": "sub-m"},
                   {"tenant": "T-1", "product": "cowork", "username": "clerk", "email": "half@x.co", "subject": None},
                   {"tenant": "T-2", "product": "erp", "username": "twin", "email": "twin@x.co", "subject": "sub-t2"},
                   {"tenant": "T-1", "product": "cowork", "username": "twin", "email": "twin@x.co", "subject": "sub-t1"}]
        sys.modules["frappe"] = _Frappe(rows, members, {"T-1": "Acme Co.", "T-2": "Other Co."})
        sys.modules.setdefault("pearnly_control", types.ModuleType("pearnly_control"))
        sys.modules.setdefault("pearnly_control.assistant_entry", types.ModuleType("pearnly_control.assistant_entry"))
        sys.modules["pearnly_control.assistant_entry"].contracts = contracts
        sys.modules["pearnly_control.assistant_entry.contracts"] = contracts
        self.registry = _load("entry_registry", CONTROL / "assistant_entry/registry.py")

    def test_before_password_only_the_account_pool_is_revealed(self):
        pools = lambda *args: [(p["issuer"], p["products"]) for p in self.registry.pools_for(*args)]  # noqa: E731
        self.assertEqual(pools("Somchai"), [(ISSUER, ["erp"]), (COWORK, ["cowork"])])
        self.assertEqual(pools("c@other.co"), [(ISSUER, ["erp"])])
        self.assertEqual(pools("nobody"), [])
        self.assertEqual(pools("clerk"), [(ISSUER, ["erp"])])  # 另一个池里没建成的登记不算，不多问一次
        # 两家不同产品的同名员工：两个池都给，只给产品不给公司；从哪家来的哪家排第一；那家的池里没有这个账号时照旧
        for login in ("twin", "twin@x.co"):
            self.assertEqual(pools(login), [(ISSUER, ["erp"]), (COWORK, ["cowork"])])
            self.assertEqual([p[0] for p in pools(login, "acme-cowork.pearnly.com")], [COWORK, ISSUER])
        self.assertEqual([p["here"] for p in self.registry.pools_for("twin", "acme-cowork.pearnly.com")], [True, False])
        for site in ("acme-cowork.pearnly.com", "nowhere.pearnly.com", ""):
            self.assertEqual([p["here"] for p in self.registry.pools_for("boss", site)], [False])
        self.assertEqual(set(self.registry.pools_for("twin")[0]), {"issuer", "products", "here"})
        self.assertEqual(self.registry.other_products(ISSUER, "twin"), [["cowork"]])
        self.assertEqual([self.registry.other_products(ISSUER, name) for name in ("boss", "nobody", "")], [[], [], []])

    def test_after_password_sites_follow_the_verified_identity_and_pool(self):
        self.assertEqual(self.registry.sites_for(ISSUER, "sub-b"),
                         [{"site": "acme-erp.pearnly.com", "product": "erp", "company": "Acme Co."}])
        self.assertEqual([s["site"] for s in self.registry.sites_for(COWORK, "sub-c")], ["acme-cowork.pearnly.com"])
        self.assertEqual(self.registry.sites_for(COWORK, "sub-b"), [])  # 另一个账号池的身份不算
        self.assertEqual([s["site"] for s in self.registry.sites_for(ISSUER, "sub-m")], ["other-erp.pearnly.com"])
        self.assertEqual(self.registry.sites_for(ISSUER, "sub-unknown", "somchai"), [])  # 有身份登记时不按账号名
        # 同名的两个人各自只看得到自己那家
        self.assertEqual([s["site"] for s in self.registry.sites_for(ISSUER, "sub-t2", "twin")], ["other-erp.pearnly.com"])
        self.assertEqual([s["site"] for s in self.registry.sites_for(COWORK, "sub-t1", "twin")], ["acme-cowork.pearnly.com"])
        self.assertEqual(self.registry.sites_for(COWORK, "sub-t2", "twin"), [])


class RouteTests(unittest.TestCase):
    """生产引擎回调只登记入口 fatcc.com：租户站点登记会话归属，入口按它转发（ADR-019）。"""

    def setUp(self):
        sites = {"acme-cowork.pearnly.com": "T-1", "other-erp.pearnly.com": "T-2"}
        self.routes = {}
        outer = self

        class Doc:
            def __init__(self, values):
                self.values = values

            def insert(self, ignore_permissions=False):
                outer.routes[self.values["session_id"]] = dict(self.values)

        def get_value(doctype, name, field):
            if doctype == "Pearnly Tenant Site":
                return sites.get(name)
            return (outer.routes.get(name) or {}).get(field)

        fake = types.ModuleType("frappe")
        fake.db = types.SimpleNamespace(get_value=get_value, exists=lambda doctype, name: name in outer.routes,
                                        set_value=lambda doctype, name, values: outer.routes[name].update(values))
        fake.get_doc = Doc
        sys.modules["frappe"] = fake
        sys.modules.setdefault("pearnly_control", types.ModuleType("pearnly_control"))
        sys.modules.setdefault("pearnly_control.assistant_entry", types.ModuleType("pearnly_control.assistant_entry"))
        sys.modules["pearnly_control.assistant_entry"].contracts = contracts
        sys.modules["pearnly_control.assistant_entry.contracts"] = contracts
        self.module = _load("entry_routes", CONTROL / "assistant_entry/routes.py")

    def test_a_tenant_can_only_route_its_own_registered_sites(self):
        self.module.record("T-1", "acme-cowork.pearnly.com", "sesn_abcd1234")
        self.assertEqual(self.module.site_for("sesn_abcd1234"), "acme-cowork.pearnly.com")
        for tenant, site in (("T-1", "other-erp.pearnly.com"), ("T-1", "unknown.pearnly.com")):
            with self.assertRaises(contracts.ContractError):
                self.module.record(tenant, site, "sesn_wxyz9876")
        self.assertEqual(self.module.site_for("sesn_never"), "")

    def test_sites_register_sessions_and_the_entry_forwards_callbacks(self):
        sessions = (ROOT / "apps/pearnly_core/pearnly_core/assistant/sessions.py").read_text(encoding="utf-8")
        for name in ("def create(", "def segment_for_turn("):
            self.assertIn("_route(", sessions.split(name, 1)[1].split("\ndef ", 1)[0], name)
        guard = (CONTROL / "billing_control.py").read_text(encoding="utf-8")
        self.assertIn('"service_assistant_route"', guard.split("SERVICE_METHODS", 1)[1].split("})", 1)[0])
        entry = (CONTROL / "assistant_entry/entry.py").read_text(encoding="utf-8")
        self.assertIn('"/api/method/pearnly_control.assistant_entry.webhook.receive"', entry.split("ALLOWED_PATHS", 1)[1])
        hook = (CONTROL / "assistant_entry/webhook.py").read_text(encoding="utf-8")
        for needle in ("verify_webhook(", "engines.wake(", 'entry._billing("route"', "allow_redirects=False",
                       '"X-Pearnly-Forwarded": "1"'):
            self.assertIn(needle, hook)
        plan = (CONTROL / "provisioning.py").read_text(encoding="utf-8")
        self.assertIn('secret = (frappe.conf.get("pearnly_assistant_webhook_secret") or "") if settings["engine"] else ""', plan)


class WiringTests(unittest.TestCase):
    def test_billing_stays_private_except_the_entry_lookup(self):
        guard = (CONTROL / "billing_control.py").read_text(encoding="utf-8")
        self.assertIn('"/api/method/pearnly_control.assistant_entry.billing.resolve"', guard)
        billing = (CONTROL / "assistant_entry/billing.py").read_text(encoding="utf-8")
        self.assertIn('methods=["POST"]', billing)
        self.assertIn("compare_digest", billing)

    def test_entry_site_only_opens_its_page_and_sign_in_endpoints(self):
        entry = (CONTROL / "assistant_entry/entry.py").read_text(encoding="utf-8")
        allowed = entry.split("ALLOWED_PATHS = ", 1)[1].split("\n\n", 1)[0]
        for name in ("start", "callback", "choose"):
            self.assertIn(name, allowed)
        self.assertIn("pearnly_control.assistant_entry.entry.guard_entry_site", (CONTROL / "hooks.py").read_text())
        api = (CONTROL / "assistant_entry/api.py").read_text(encoding="utf-8")
        self.assertIn("rate_limit", api)
        # 入口页的样式、脚本、插图都内联，不放行任何静态目录（睡觉的猫视频 2026-10-10 晚已删）
        self.assertNotIn("/assets/", entry)

    def test_registration_carries_site_and_pool(self):
        plan = (CONTROL / "provisioning.py").read_text(encoding="utf-8")
        # 账号池按本单实际建号的池，不按产品推算（2026-10-11 testcowork：拆池前开的户账号在业务池）
        self.assertIn("pool = identity_pools.site_pool(issue, dep.product)", plan)
        self.assertIn("site=dep.site_name, issuer=_issuer_url(issue.target, pool)", plan)
        self.assertIn("registry.record(", (CONTROL / "billing_control.py").read_text(encoding="utf-8"))

    def test_existing_tenants_are_registered_the_same_way_as_onboarding(self):
        # 入口上线前开通的云端部署：补登记用开户计划同一个调用（可重复），只补登记不重跑开户
        backfill = (CONTROL / "assistant_entry/backfill.py").read_text(encoding="utf-8")
        self.assertIn("billing_remote.provision_scope(", backfill)
        self.assertIn("pool = identity_pools.site_pool(issue, dep.product)", backfill)
        self.assertIn("site=dep.site_name, issuer=provisioning._issuer_url(issue.target, pool)", backfill)
        self.assertIn("owner_subject=identity_pools.subject_of(issue, pool)", backfill)
        self.assertIn("infra.is_cloud(issue.target)", backfill)
        # 生产入口站点只建 fatcc.com，令牌不打印
        entry = (ROOT / "infrastructure/production/bootstrap-ai-entry.py").read_text(encoding="utf-8")
        self.assertIn('if SITE != "fatcc.com":', entry)
        self.assertIn("contracts.entry_token(root)", entry)
        self.assertNotIn("print(root", entry)

    def test_ai_prefixes_are_reserved(self):
        agent = (ROOT / "infrastructure/production/provision-agent.py").read_text(encoding="utf-8")
        issue = (CONTROL / "pearnly_control/doctype/pearnly_issue/pearnly_issue.py").read_text(encoding="utf-8")
        for name in ('"ai"', '"testai"'):
            self.assertIn(name, agent.split("RESERVED =", 1)[1].split("\n", 1)[0])
            self.assertIn(name, issue.split("RESERVED_PREFIXES", 1)[1].split("}", 1)[0])


class KeycloakTests(unittest.TestCase):
    def test_ai_client_is_public_pkce_with_fixed_callbacks(self):
        sys.path.insert(0, str(ROOT / "infrastructure/production"))
        module = _load("configure_ai_entry", ROOT / "infrastructure/production/configure-ai-entry.py")
        rep = module.representation(["https://fatcc.com", "https://testai.pearnly.com"])
        self.assertTrue(rep["publicClient"])
        self.assertFalse(rep["directAccessGrantsEnabled"] or rep["implicitFlowEnabled"] or rep["serviceAccountsEnabled"])
        self.assertEqual(rep["redirectUris"], [
            "https://fatcc.com/api/method/pearnly_control.assistant_entry.api.callback",
            "https://testai.pearnly.com/api/method/pearnly_control.assistant_entry.api.callback"])
        self.assertEqual(rep["attributes"]["pkce.code.challenge.method"], "S256")
        self.assertEqual(rep["attributes"]["login_theme"], "pearnly-ai")
        compose = (ROOT / "infrastructure/production/compose.yml").read_text(encoding="utf-8")
        self.assertIn("../keycloak/themes/pearnly-ai:/opt/keycloak/themes/pearnly-ai:ro", compose)


class LogoutBackTests(unittest.TestCase):
    """从对话页退出回到智能体入口（ADR-019）：只追加不删，只动开户建的站点客户端。"""

    def setUp(self):
        sys.path.insert(0, str(ROOT / "infrastructure/production"))
        self.module = _load("configure_ai_entry_logout", ROOT / "infrastructure/production/configure-ai-entry.py")

    def test_existing_tenant_clients_only_gain_the_entry(self):
        rows = {
            "1": {"id": "1", "clientId": "acme-erp.pearnly.com", "attributes": {
                "backchannel.logout.url": "x", "post.logout.redirect.uris": "https://acme-erp.pearnly.com/"}},
            "2": {"id": "2", "clientId": "testcowork.pearnly.com", "attributes": {"backchannel.logout.url": "x"}},
            "3": {"id": "3", "clientId": "pearnly-control", "attributes": {}},
            "4": {"id": "4", "clientId": "done.pearnly.com", "attributes": {
                "backchannel.logout.url": "x", "post.logout.redirect.uris": "https://done.pearnly.com/##https://fatcc.com/*"}},
        }

        class Api:
            realm = "pearnly-business"

            def request(self, path, method="GET", data=None):
                if method == "PUT":
                    rows[path.rsplit("/", 1)[1]] = data
                    return None
                if path.endswith("?max=1000"):
                    return list(rows.values())
                return rows[path.rsplit("/", 1)[1]]

        self.assertEqual(self.module.allow_logout_back(Api()), 2)
        self.assertEqual(rows["1"]["attributes"]["post.logout.redirect.uris"],
                         "https://acme-erp.pearnly.com/##https://fatcc.com/*")
        self.assertEqual(rows["2"]["attributes"]["post.logout.redirect.uris"],
                         "https://fatcc.com/*##https://testai.pearnly.com/*")
        self.assertNotIn("post.logout.redirect.uris", rows["3"]["attributes"])

    def test_chat_sign_out_and_new_tenants_go_back_to_the_entry(self):
        identity = (ROOT / "apps/pearnly_core/pearnly_core/identity.py").read_text(encoding="utf-8")
        self.assertIn('if to == "assistant":', identity)
        self.assertIn('ASSISTANT_ENTRY = "https://fatcc.com"', identity)
        page = (ROOT / "frontend/assistant/src/assistant.tsx").read_text(encoding="utf-8")
        self.assertIn("pearnly_core.identity.sign_out?to=assistant", page)
        plan = (CONTROL / "provisioning.py").read_text(encoding="utf-8")
        self.assertIn('"post.logout.redirect.uris": base + "/##https://fatcc.com/*"', plan)


class PageTests(unittest.TestCase):
    def test_generated_files_match_the_generator(self):
        result = subprocess.run([sys.executable, str(ROOT / "scripts/build-ai-entry.py"), "--check"],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_the_dots_background_keeps_at_most_one_draw_loop(self):
        # 10-18：点阵原来每次从看不见变回看得见、每次改窗口大小都多排一条 requestAnimationFrame 循环（看不见时排着的那一帧
        # 回来照样续上），CC 桌面版登录窗口最小化 / 还原几次就越画越费。浏览器看不见时不跑 rAF 回调但留着；这里照此模拟。
        script = next((ROOT / "infrastructure/keycloak/themes/pearnly-ai/login/resources/js").glob("ai.*.js"))
        page = (CONTROL / "www/ai.html").read_text(encoding="utf-8")
        dots = script.read_text(encoding="utf-8").split("var scene=", 1)[0]
        self.assertIn(dots, page)   # 入口第一页用的是同一段
        runner = r"""
const vm = require("vm"), fs = require("fs");
const queue = new Map(); let id = 0, hidden = false, intervals = 0, drawn = 0;
const on = {}, listen = (t, f) => (on[t] = on[t] || []).push(f), fire = (t) => (on[t] || []).forEach((f) => f({}));
const ctx = new Proxy({}, { get: (t, k) => (k in t ? t[k] : () => { if (k === "clearRect") drawn++; }), set: (t, k, v) => ((t[k] = v), true) });
const list = { forEach() {} };
const document = { get hidden() { return hidden; }, addEventListener: listen, querySelectorAll: () => list, getElementById: () => null,
  querySelector: (s) => (s === "canvas.dots" ? { getContext: () => ctx, style: {} } : null),
  body: { classList: { contains: () => false, add() {}, remove() {} } }, documentElement: { classList: { remove() {} } } };
const g = { document, matchMedia: () => ({ matches: false }), performance: { now: () => 0 }, innerWidth: 120, innerHeight: 80,
  devicePixelRatio: 1, addEventListener: listen, setTimeout: () => 0, setInterval: () => ++intervals,
  requestAnimationFrame: (cb) => (queue.set(++id, cb), id), cancelAnimationFrame: (n) => queue.delete(n),
  location: { hash: "", pathname: "/", search: "" }, history: { replaceState() {} } };
g.window = g;
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), g);
const frame = () => { if (hidden) return; const due = [...queue.values()]; queue.clear(); due.forEach((cb) => cb(16)); };
const out = { start: queue.size, hidden: [], visible: [] };
for (let i = 0; i < 3; i++) frame();
for (let i = 0; i < 20; i++) {
  hidden = true; fire("visibilitychange"); frame(); out.hidden.push(queue.size);
  hidden = false; fire("visibilitychange"); frame(); frame(); out.visible.push(queue.size);
}
for (let i = 0; i < 5; i++) { fire("resize"); frame(); }
out.end = queue.size; out.intervals = intervals;
const before = drawn; for (let i = 0; i < 10; i++) frame(); out.drawsPerFrame = (drawn - before) / 10;
console.log(JSON.stringify(out));
"""
        result = subprocess.run(["node", "-e", runner, str(script)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual(out["start"], 1)
        self.assertEqual(out["hidden"], [0] * 20)    # 看不见时停画：没有排着的帧
        self.assertEqual(out["visible"], [1] * 20)   # 变回看得见：只有一条
        self.assertEqual(out["end"], 1)              # 改窗口大小只重画，不另起
        self.assertEqual(out["drawsPerFrame"], 1)
        self.assertEqual(out["intervals"], 1)        # 小人的随机动作只有一个定时器

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_everything_that_moves_on_its_own_plays_one_round(self):
        # 用户 10-18 晚：「登录页的小猫和装饰动画改为就循环一次」（录制机实测开着登录页窗口 + 网页内核约 1.2 个核，
        # 23 个无限动画 + 点阵一直在画）。点阵波浪走一个周期（约 9 秒）就停画，鼠标动了才画、跟完再停；随机动作每个小人轮一次；
        # 样式里不再有 infinite。
        script = next((ROOT / "infrastructure/keycloak/themes/pearnly-ai/login/resources/js").glob("ai.*.js"))
        css = next((ROOT / "infrastructure/keycloak/themes/pearnly-ai/login/resources/css").glob("ai.*.css"))
        page = (CONTROL / "www/ai.html").read_text(encoding="utf-8")
        for text in (css.read_text(encoding="utf-8"), page):
            self.assertNotIn("infinite", text)
        runner = r"""
const vm = require("vm"), fs = require("fs");
const queue = new Map(); let id = 0, now = 0, ticks = new Map(), tid = 0, played = 0;
const on = {}, listen = (t, f) => (on[t] = on[t] || []).push(f), fire = (t, e) => (on[t] || []).forEach((f) => f(e || {}));
const ctx = new Proxy({}, { get: (t, k) => (k in t ? t[k] : () => {}), set: (t, k, v) => ((t[k] = v), true) });
const mascot = () => ({ getAttribute: () => "hm hm-x", style: {}, addEventListener() {}, getBoundingClientRect: () => ({ width: 10 }),
  classList: { remove() {}, add: () => played++ } });
const mascots = [mascot(), mascot(), mascot()];
const document = { hidden: false, addEventListener: listen, getElementById: () => null,
  querySelectorAll: (s) => (s === ".hm" ? mascots : []),
  querySelector: (s) => (s === "canvas.dots" ? { getContext: () => ctx, style: {} } : null),
  body: { classList: { contains: () => false, add() {}, remove() {} } }, documentElement: { classList: { remove() {} } } };
const g = { document, matchMedia: () => ({ matches: false }), performance: { now: () => now }, innerWidth: 120, innerHeight: 80,
  devicePixelRatio: 1, addEventListener: listen, setTimeout: () => 0,
  setInterval: (f) => (ticks.set(++tid, f), tid), clearInterval: (n) => ticks.delete(n),
  requestAnimationFrame: (cb) => (queue.set(++id, cb), id), cancelAnimationFrame: (n) => queue.delete(n),
  location: { hash: "", pathname: "/", search: "" }, history: { replaceState() {} } };
g.window = g;
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), g);
const frame = () => { now += 16; const due = [...queue.values()]; queue.clear(); due.forEach((cb) => cb(now)); };
const out = {};
frame(); out.early = queue.size;
while (now < 9100) frame();
out.afterRound = queue.size;
fire("pointermove", { clientX: 50, clientY: 40 }); out.onMove = queue.size;
let n = 0; while (queue.size && n < 400) { frame(); n++; }
out.settled = queue.size; out.settleFrames = n;
out.intervals = ticks.size; for (let i = 0; i < 10; i++) [...ticks.values()].forEach((f) => f());
out.intervalsAfter = ticks.size;
console.log(JSON.stringify(out));
"""
        result = subprocess.run(["node", "-e", runner, str(script)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual(out["early"], 1)        # 第一个周期里照常画
        self.assertEqual(out["afterRound"], 0)   # 走完一个周期就停画
        self.assertEqual(out["onMove"], 2)       # 鼠标动了：点阵接着画 + 眼睛跟鼠标那一次（一次性，不循环）
        self.assertEqual(out["settled"], 0)      # 跟完就停
        self.assertLess(out["settleFrames"], 400)
        self.assertEqual(out["intervals"], 1)    # 随机动作一个定时器
        self.assertEqual(out["intervalsAfter"], 0)  # 每个小人轮一次就清掉

    def test_page_strings_have_translations(self):
        page = (CONTROL / "www/ai.html").read_text(encoding="utf-8")
        source = page + (CONTROL / "www/ai.py").read_text(encoding="utf-8")
        used = set(re.findall(r'_\("((?:[^"\\]|\\.)+)"\)', source))
        terms = {line.split("\t", 1)[0] for line in (CONTROL / "i18n/messages.tsv").read_text(encoding="utf-8").splitlines()}
        self.assertTrue(used)
        self.assertEqual(sorted(used - terms), [])
        self.assertIn("| safe", page)
        self.assertIn("{{ s.company | e }}", page)

    def test_password_forms_name_the_account_for_password_managers(self):
        # 问题清单第 11 条（10-20）：fatcc.com 登录后 Chrome「保存密码」里用户名是空的。密码最后在 auth.pearnly.com 那一页提交，
        # 浏览器只认同一表单里 autocomplete="username" 的文本框，type="hidden" 的账号会被忽略。
        def inputs(path):
            return re.findall(r"<input\b[^>]*>", path.read_text(encoding="utf-8"))

        def account_fields(path):
            return [tag for tag in inputs(path) if 'name="username"' in tag or 'id="login"' in tag]

        ai_theme = ROOT / "infrastructure/keycloak/themes/pearnly-ai/login"
        base_theme = ROOT / "infrastructure/keycloak/themes/pearnly/login"
        for path in (CONTROL / "www/ai.html", ai_theme / "login.ftl", base_theme / "login.ftl",
                     base_theme / "login-reset-password.ftl", base_theme / "login-update-password.ftl"):
            fields = account_fields(path)
            self.assertTrue(fields, path.name)
            for tag in fields:
                self.assertIn('autocomplete="username"', tag, path.name)
                self.assertNotIn('type="hidden"', tag, path.name)
        for path in (CONTROL / "www/ai.html", ai_theme / "login.ftl", base_theme / "login.ftl"):
            self.assertTrue([t for t in inputs(path) if 'type="password"' in t and 'autocomplete="current-password"' in t], path.name)
        new = [t for t in inputs(base_theme / "login-update-password.ftl") if 'type="password"' in t]
        self.assertEqual(len(new), 2)
        self.assertTrue(all('autocomplete="new-password"' in t for t in new))
        # 第二步与重新验证页的账号框不显示、只读，布局不变（登录页冻结），浏览器也不会改掉入口带过来的账号
        hidden_account = [t for t in account_fields(ai_theme / "login.ftl") if 'readonly style="display:none"' in t]
        self.assertEqual(len(hidden_account), 1)
        self.assertIn("<#elseif (auth.attemptedUsername)?has_content>", (base_theme / "login.ftl").read_text(encoding="utf-8"))

    def test_logout_confirmation_submits_itself_without_a_card(self):
        # 用户 10-20：任何产品退出都不出现身份服务的「您确定要注销吗？」页。退出地址没带 id_token_hint 时身份服务仍会出这一页，
        # 两套主题都把它换成不显示内容、加载即提交确认表单的空白页（禁用脚本时留原生按钮）。
        for theme in ("pearnly", "pearnly-ai"):
            page = (ROOT / f"infrastructure/keycloak/themes/{theme}/login/logout-confirm.ftl").read_text(encoding="utf-8")
            self.assertIn('action="${url.logoutConfirmAction}" method="POST"', page, theme)
            self.assertIn('<input type="hidden" name="session_code" value="${logoutConfirm.code}" />', page, theme)
            self.assertIn('document.getElementById("kc-logout-confirm").submit();', page, theme)
            self.assertRegex(page, r"<noscript><button type=\"submit\"[^>]*>\$\{msg\(\"doLogout\"\)\}</button></noscript>")
            self.assertNotIn("registrationLayout", page, theme)       # 不套登录卡片外壳
            self.assertNotIn("logoutConfirmHeader", page, theme)      # 不出「您确定要注销吗？」
            self.assertNotIn("pearnlyAiLegal", page, theme)           # 不出「登录即表示…」
            self.assertIn("/css/", page, theme)                       # 底色沿用登录页样式
        # 退出后没有跳回地址时身份服务出「您已被登出」卡片：能跳回（跳回地址 / 产品客户端首页）就直接跳，身份服务自带客户端不跳
        info = (ROOT / "infrastructure/keycloak/themes/pearnly/login/info.ftl").read_text(encoding="utf-8")
        self.assertIn('(message.summary)! == msg("successLogout")', info)
        self.assertIn('<meta http-equiv="refresh" content="0;url=${pnBack}" />', info)
        self.assertIn('"account", "account-console"', info)
        for theme in ("pearnly", "pearnly-ai"):
            props = (ROOT / f"infrastructure/keycloak/themes/{theme}/login/theme.properties").read_text(encoding="utf-8")
            css = re.search(r"^pearnlyBlankCss=(\S+)$", props, re.M)
            self.assertTrue(css, theme)
            self.assertTrue((ROOT / f"infrastructure/keycloak/themes/{theme}/login/resources" / css.group(1)).exists(), theme)
        # sign_out 只带身份服务会接受的提示（别的账号池签发的会让身份服务出错误页）
        identity = (ROOT / "apps/pearnly_core/pearnly_core/identity.py").read_text(encoding="utf-8")
        self.assertIn('_usable_logout_hint(oidc_session.logout_hint(), params["client_id"])', identity)

    def test_theme_messages_cover_the_templates(self):
        theme = ROOT / "infrastructure/keycloak/themes/pearnly-ai/login"
        self.assertIn("parent=pearnly", (theme / "theme.properties").read_text())
        keys = set(re.findall(r'msg\("(pearnlyAi\w+)"\)', (theme / "template.ftl").read_text() + (theme / "login.ftl").read_text()))
        for code in ("th", "zh_CN", "en"):
            defined = {line.split("=", 1)[0] for line in (theme / f"messages/messages_{code}.properties").read_text().splitlines()
                       if "=" in line and not line.startswith("#")}
            self.assertEqual(sorted(keys - defined), [], code)


if __name__ == "__main__":
    unittest.main()
