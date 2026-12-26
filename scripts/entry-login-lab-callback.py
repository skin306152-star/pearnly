#!/usr/bin/env python3
"""登录实验栈第 4 步：登录回调（docs/work/2026-12-26-login-callback.md）。不用浏览器，纯标准库，约 1–2 分钟。

三个产品 × 网页 / CC / LINE 各登一次，数每次登录请求登录服务几趟（趟数多了就红，防止又把等待加回回调里）；
失败、别的租户的票据、并发、换签名密钥、登录服务不通、语言写回失败再补、登录后首屏。

    sh scripts/entry-login-lab.sh callback      # 先 up、setup、serve
"""
import concurrent.futures
import html
import http.client
import http.cookiejar
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

PORT = int(os.environ.get("ENTRY_LOGIN_LAB_PORT") or 8449)
COMPOSE = ["docker", "compose", *(os.environ.get("ENTRY_LOGIN_LAB_COMPOSE") or
                                  "-f infrastructure/compose/entry-login-lab.yml").split()]
PASSWORD = "lab-pw-1"  # scan: fake
CALL = "/api/method/"
LINE_UA = "Mozilla/5.0 (iPhone) AppleWebKit Mobile Safari Line/14.9.0 LIFF"
POOL = {"erp.lab": "pearnly-business", "dms.lab": "pearnly-business", "cowork.lab": "pearnly-cowork",
        "cowork2.lab": "pearnly-cowork"}
OWNER = {"erp.lab": "erpone", "dms.lab": "dmsone", "cowork.lab": "cowone", "cowork2.lab": "cowtwo"}
failed = []


def compose(*args):
    return subprocess.run([*COMPOSE, *args], capture_output=True, text=True, stdin=subprocess.DEVNULL, check=True).stdout


def check(name, got, want):
    ok = got == want
    print(("通过 " if ok else "不通过 ") + name + ("" if ok else f"：得到 {got!r}，应为 {want!r}"), flush=True)
    if not ok:
        failed.append(name)


class Lab(http.client.HTTPSConnection):
    """*.lab 都在本机这一个端口上，按域名分站。"""

    def connect(self):
        plain = socket.create_connection(("127.0.0.1", PORT), 60)
        context = ssl.create_default_context()
        context.check_hostname, context.verify_mode = False, ssl.CERT_NONE  # 实验栈自签证书，只到 127.0.0.1
        self.sock = context.wrap_socket(plain, server_hostname=self.host)


class Opener(urllib.request.HTTPSHandler):
    def https_open(self, request):
        return self.do_open(Lab, request)


class Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Browser:
    def __init__(self, agent="Mozilla/5.0 lab", language="en"):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(Opener, Stay, urllib.request.HTTPCookieProcessor(self.jar))
        self.headers = {"User-Agent": agent, "Accept-Language": language}

    def once(self, url, data=None, headers=None):
        """一趟，不跟跳转：返回（状态, 去处, 内容）。"""
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        try:
            answer = self.opener.open(urllib.request.Request(url, body, {**self.headers, **(headers or {})}), timeout=60)
        except urllib.error.HTTPError as error:
            answer = error
        where = answer.headers.get("Location")
        return answer.status, urllib.parse.urljoin(url, where) if where else "", answer.read().decode("utf-8", "replace")

    def go(self, url, user="", password=PASSWORD, stop=None):
        """跟着跳转走，遇到登录表单就填；`stop` 认出的地址不打开，直接返回它。"""
        data = None
        for _ in range(25):
            if stop and stop(url):
                return 0, url, ""
            status, where, body = self.once(url, data)
            data = None
            if where:
                url = where
                continue
            form = re.search(r'<form[^>]*id="kc-form-login"[^>]*action="([^"]+)"', body) or \
                re.search(r'<form[^>]*action="([^"]+login-actions/authenticate[^"]+)"', body)
            if not form or not user:
                return status, url, body
            url, data, user = html.unescape(form[1]), {"username": user, "password": password}, ""
        raise RuntimeError("redirect loop at " + url.split("?")[0])

    def who(self, site):
        status, _, body = self.once(f"https://{site}{CALL}frappe.auth.get_logged_user")
        return json.loads(body)["message"] if status == 200 else "Guest"

    def cookie(self, name, site):
        return next((c.value for c in self.jar if c.name == name and c.domain.lstrip(".") == site), None)


def start(site, **query):
    return f"https://{site}{CALL}pearnly_core.identity.begin_login?" + urllib.parse.urlencode(query)


def is_callback(site):
    return lambda url: url.startswith(f"https://{site}{CALL}pearnly_core.identity.callback")


def ticket(site, user, language=None):
    """登录服务签好、还没交给站点的回调地址。"""
    browser = Browser()
    query = {"redirect_to": "/desk", **({"locale": language} if language else {})}
    return browser, browser.go(start(site, **query), user, stop=is_callback(site))[1]


def trips(since):
    """站点请求登录服务的几趟（按代理日志；浏览器自己打开的不算）。"""
    log = compose("logs", "--no-log-prefix", "--since", since, "proxy")
    return [f"{m[1]} {m[2]}" for m in re.finditer(
        r'"(GET|POST) /realms/[^/]+/(?:protocol/openid-connect/)?(token|certs|account|\.well-known)\S* [^"]*" \d+ \d+ "-" "python', log)]


def counted(action):
    time.sleep(1.1)  # docker 的日志按整秒筛
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    result = action()
    time.sleep(1.5)  # 等响应之后那几趟
    return result, trips(since)


class Keycloak:
    def __init__(self):
        status, _, body = Browser().once("https://auth.lab/realms/master/protocol/openid-connect/token", {
            "grant_type": "password", "client_id": "admin-cli", "username": "lab-admin", "password": "lab-admin-only"})
        self.token = json.loads(body)["access_token"]

    def call(self, path, method="GET", data=None):
        request = urllib.request.Request("https://auth.lab/admin/realms/" + path, method=method,
                                         data=json.dumps(data).encode() if data is not None else None,
                                         headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
        with urllib.request.build_opener(Opener).open(request, timeout=60) as answer:
            text = answer.read()
            return json.loads(text) if text else None

    def user(self, realm, name):
        return self.call(f"{realm}/users?username={name}&exact=true")[0]

    def language(self, realm, name):
        return (self.user(realm, name).get("attributes") or {}).get("locale", [None])[0]


def login(site, user, language=None, agent="Mozilla/5.0 lab", **more):
    browser = Browser(agent)
    query = {"redirect_to": "/desk", **({"locale": language} if language else {}), **more}
    # 停在目标页之前：看的是登录本身
    browser.go(start(site, **query), user, stop=lambda url: url == f"https://{site}/desk" or "/desk/" in url)
    return browser


def successes(kc):
    for site in ("erp.lab", "dms.lab", "cowork.lab"):
        realm, user = POOL[site], OWNER[site]
        login(site, user, "en")   # 账号语言先定成 en
        time.sleep(1.5)
        for _ in range(8):
            login(site, user)     # 每个网页进程都取过一次公钥
        browser, seen = counted(lambda: login(site, user))
        check(f"{site} 网页登录", browser.who(site), f"{user}@lab.test")
        check(f"{site} 网页登录请求登录服务", seen, ["POST token"])
        browser, seen = counted(lambda: login(site, user, "en"))
        check(f"{site} CC 新设备、语言相同", (browser.who(site), seen), (f"{user}@lab.test", ["POST token"]))
        check(f"{site} 语言记在这台设备上", browser.cookie("pearnly_locale", site), "en")
        browser, seen = counted(lambda: login(site, user, "th"))
        check(f"{site} CC 新设备、语言不同", (browser.who(site), seen),
              (f"{user}@lab.test", ["POST token", "POST token", "GET account", "POST account", "GET account"]))
        check(f"{site} 新语言写回了登录服务", kc.language(realm, user), "th")
    browser = Browser(LINE_UA)
    enter = f"https://erp.lab{CALL}pearnly_core.account.line_login.enter?to=/desk/user"
    browser.go(enter, "lineone", stop=lambda url: url == "https://erp.lab/desk/user")
    check("erp.lab LINE 登录", browser.who("erp.lab"), "linked@lab.test")
    browser = Browser(LINE_UA)
    status, where, _ = browser.go(enter, "linetwo", stop=lambda url: url == "https://erp.lab/desk/user")
    check("erp.lab 没绑定的 LINE 在登录服务就被拒", (status, urllib.parse.urlsplit(where).hostname, browser.who("erp.lab")),
          (401, "auth.lab", "Guest"))


def refusals():
    late = {site: ticket(site, OWNER[site])[1] for site in ("erp.lab", "dms.lab", "cowork.lab")}
    issued = time.time()
    for site in late:
        user = OWNER[site]
        browser, url = ticket(site, user)
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        base = url.split("?")[0] + "?"
        stranger = Browser()
        status, where, _ = stranger.once(base + urllib.parse.urlencode({**query, "state": "made-up"}))
        check(f"{site} 状态不符：重新去登录、没登进去", (status, "/openid-connect/auth" in where, stranger.who(site)),
              (302, True, "Guest"))
        stranger = Browser()
        status, _, _ = stranger.once(base + urllib.parse.urlencode({**query, "code": "x" + query["code"][1:]}))
        check(f"{site} 票据不对", (status >= 400, stranger.who(site)), (True, "Guest"))
        status, where, _ = browser.once(url)  # 这次登录的状态上面已经用掉：不能再用同一张票据登进去
        check(f"{site} 用过的状态", (status, "/openid-connect/auth" in where, browser.who(site)), (302, True, "Guest"))
    for site, other in (("cowork.lab", "cowork2.lab"), ("erp.lab", "dms.lab")):
        _, own = ticket(site, OWNER[site])
        _, foreign = ticket(other, OWNER[other])
        read = lambda url: dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        browser = Browser()
        status, _, _ = browser.once(own.split("?")[0] + "?" + urllib.parse.urlencode({**read(own), "code": read(foreign)["code"]}))
        check(f"{site} 收到 {other} 的票据", (status >= 400, browser.who(site)), (True, "Guest"))
        browser = Browser()
        status, _, _ = browser.go(start(site, redirect_to="/desk"), OWNER[other])
        check(f"{site} 别的租户的人", (status, browser.who(site)), (403, "Guest"))
    time.sleep(max(0, issued + 62 - time.time()))  # 登录服务的票据 60 秒过期
    for site, url in late.items():
        browser = Browser()
        status, _, _ = browser.once(url)
        check(f"{site} 票据过期", (status >= 400, browser.who(site)), (True, "Guest"))


def crowd():
    # 密码逐个过（登录服务防爆破，不许同一个人同时提交），回调一起打
    jobs = [(site, OWNER[site], lang) for site in ("erp.lab", "dms.lab", "cowork.lab", "cowork2.lab")
            for lang in (None, "en", "th", "ja")] * 2
    with concurrent.futures.ThreadPoolExecutor(len(jobs)) as pool:
        tickets = [ticket(*job) for job in jobs]
        list(pool.map(lambda one: one[0].once(one[1]), tickets))
        got = [browser.who(site) for (browser, _), (site, _, _) in zip(tickets, jobs)]
    check("32 次同时登录（同一个人各带不同语言），各进各的", got, [f"{user}@lab.test" for _, user, _ in jobs])


def rotated(kc):
    """签名密钥换了：公钥还记着旧的，下一个人也要马上登得进去。"""
    realm = POOL["cowork.lab"]
    parent = kc.call(realm)["id"]
    kc.call(f"{realm}/components", "POST", {
        "name": "lab-next-key", "providerId": "rsa-generated", "providerType": "org.keycloak.keys.KeyProvider",
        "parentId": parent, "config": {"priority": [str(int(time.time()))], "keySize": ["2048"], "algorithm": ["RS256"]}})
    check("换签名密钥之后马上登录", [login("cowork.lab", "cowone").who("cowork.lab") for _ in range(6)], ["cowone@lab.test"] * 6)


def written_back_later(kc):
    """写不回去时登录照样成功、记着，下次登录补上。"""
    realm, site, user = POOL["cowork.lab"], "cowork.lab", "cowone"
    login(site, user, "en")
    time.sleep(1.5)
    check("写回之前是 en", kc.language(realm, user), "en")
    account = kc.call(f"{realm}/clients?clientId=account")[0]
    kc.call(f"{realm}/clients/{account['id']}", "PUT", {**account, "enabled": False})
    try:
        browser = login(site, user, "ja")
        time.sleep(1.5)
        check("语言写不回去：照样登进去", browser.who(site), "cowone@lab.test")
        check("语言写不回去：登录服务那边没变", kc.language(realm, user), "en")
    finally:
        kc.call(f"{realm}/clients/{account['id']}", "PUT", {**account, "enabled": True})
    login(site, user)  # 普通网页登录，没有选语言
    time.sleep(1.5)
    check("下次登录补上", kc.language(realm, user), "ja")


def changed_right_after(kc):
    """刚登进来就自己改语言：登录时那次写回不能盖掉它。"""
    for _ in range(5):
        browser = login("cowork.lab", "cowone", "th")
        status, _, body = browser.once(f"https://cowork.lab{CALL}pearnly_core.account.preferences.set_language", {"language": "zh"})
        time.sleep(1.5)
        got = (status, kc.language(POOL["cowork.lab"], "cowone"))
        if got != (200, "zh-CN"):
            break
        login("cowork.lab", "cowone", "en")
        time.sleep(1)
    check("登录后马上自己改语言，5 次都留住", got, (200, "zh-CN"))


def first_screen():
    """登录后第一屏：启动缓存是响应之后才建的，立刻打开也要和建好之后一样。"""
    for site in ("erp.lab", "dms.lab", "cowork.lab"):
        compose("exec", "-T", "redis-cache", "redis-cli", "flushall")
        browser = login(site, OWNER[site])
        ask = lambda path, **data: json.loads(browser.once(f"https://{site}{CALL}frappe.desk.{path}", data)[2]).get("message")

        def read():
            pages = ask("desktop.get_workspaces")
            return pages, [ask("desktop.get_desktop_page", page=json.dumps(page)) for page in pages["pages"]]
        now = read()
        time.sleep(3)
        later = read()
        check(f"{site} 缓存全空时登录后立刻打开的首屏与 3 秒后一样", now, later)
        check(f"{site} 首屏有内容", len(now[0]["pages"]) > 0 and any(page and page["shortcuts"]["items"] for page in now[1]), True)


def unreachable():
    """登录服务不通：报错、不留半截登录；恢复后照常。放最后（要重启登录服务）。"""
    waiting = {site: ticket(site, OWNER[site])[1] for site in ("erp.lab", "dms.lab", "cowork.lab")}
    compose("stop", "-t", "3", "keycloak")
    try:
        for site, url in waiting.items():
            browser = Browser()
            began = time.time()
            status, _, _ = browser.once(url)
            check(f"{site} 登录服务不通", (status >= 400, browser.who(site), time.time() - began < 20), (True, "Guest", True))
    finally:
        compose("start", "keycloak")
    for _ in range(60):
        if Browser().once("https://auth.lab/realms/pearnly-cowork/.well-known/openid-configuration")[0] == 200:
            break
        time.sleep(2)
    for site in waiting:
        check(f"{site} 恢复后登录", login(site, OWNER[site]).who(site), OWNER[site] + "@lab.test")


def main():
    began, kc = time.time(), Keycloak()
    steps = {"success": lambda: successes(kc), "refuse": refusals, "crowd": crowd, "rotate": lambda: rotated(kc),
             "later": lambda: written_back_later(kc), "race": lambda: changed_right_after(kc), "screen": first_screen,
             "down": unreachable}
    for name in sys.argv[1:] or steps:
        kc.__init__()  # 管理令牌 60 秒过期
        steps[name]()
    print(f"RESULT {'failed ' + str(len(failed)) if failed else 'ok'}（{time.time() - began:.0f} 秒）")
    raise SystemExit(bool(failed))


if __name__ == "__main__":
    main()
