"""Sign-in mix-up lab, step 3: at every sign-in entry the person who types is the person who gets in.

Runs on the host against scripts/entry-login-lab.sh, in real browsers (Chromium as CC web / CC Desktop's WebView2,
WebKit as iPhone). Needs Playwright (~/pearnly-devtools/e2e-venv). Exit status is non-zero when any check fails.

    entry-login-lab-verify.py [chromium|webkit ...] [--only 场景编号前缀]
"""
import re
import select
import socket
import subprocess
import sys
import threading
import time

from playwright.sync_api import Error, sync_playwright

ENTRY, PASSWORD = "https://cc.lab", "lab-pw-1"  # scan: fake
LINE_UA = "Mozilla/5.0 (iPhone) AppleWebKit Mobile Safari Line/14.9.0 LIFF"
SITE_OF = {"erpone": "erp.lab", "cowone": "cowork.lab"}
WHO = "/api/method/frappe.auth.get_logged_user"
results = []


def lab_proxy():
    """CONNECT *.lab → the lab's TLS port. Works for every engine (WebKit has no host mapping switch)."""
    server = socket.create_server(("127.0.0.1", 0))

    def pump(client):
        try:
            head = b""
            while b"\r\n\r\n" not in head:
                piece = client.recv(4096)
                if not piece:
                    return
                head += piece
            target = head.split(b" ")[1].decode()
            if not re.fullmatch(r"[a-z0-9]+\.lab:443", target):
                client.sendall(b"HTTP/1.1 502 Not the lab\r\n\r\n")
                return
            with socket.create_connection(("127.0.0.1", 8449)) as up:
                client.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
                while True:
                    for ready in select.select([client, up], [], [])[0]:
                        data = ready.recv(65536)
                        if not data:
                            return
                        (up if ready is client else client).sendall(data)
        except OSError:
            pass
        finally:
            client.close()

    def accept():
        while True:
            threading.Thread(target=pump, args=(server.accept()[0],), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    return f"http://127.0.0.1:{server.getsockname()[1]}"


class Person:
    """One browser profile and the page someone sits at."""

    def __init__(self, browser, ua=None, state=None):
        options = {"ignore_https_errors": True, "viewport": {"width": 1280, "height": 800}, "service_workers": "block"}
        self.context = browser.new_context(**options, **({"user_agent": ua} if ua else {}),
                                           **({"storage_state": state} if state else {}))
        self.page = self.context.new_page()
        self.seen = []       # every address the main frame showed
        self._watch(self.page)
        self.context.on("request", lambda r: starts.append(time.monotonic()) if "assistant_entry.api.start" in r.url else None)

    def _watch(self, page):
        page.set_default_timeout(20000)
        page.on("framenavigated", lambda f: self.seen.append(f.url) if f == page.main_frame else None)

    def tab(self):
        page = self.context.new_page()
        self._watch(page)
        return page

    def open(self, url, page=None):
        page = page or self.page
        for attempt in range(2):
            try:
                page.goto(url)
                break
            except Error as error:      # WebKit reports a redirect that overtakes the load
                if "interrupted" not in str(error) or attempt:
                    raise
        settle(page)

    def cc(self, user, password=PASSWORD, page=None, fresh=True):
        page = page or self.page
        if fresh:
            self.open(ENTRY + "/?fresh=1", page)
        page.fill("#login", user)
        page.fill("#password", password)
        page.click("#go")
        page.wait_for_url(lambda url: not url.startswith((ENTRY + "/?fresh", ENTRY + "/?site")) and url != ENTRY + "/")
        settle(page)

    def choose(self, product, expected=("ERP", "Cowork")):
        """入口问是哪个产品：核对列了哪些、没露公司，再点一个。"""
        picks = self.page.locator("#which .pick")
        picks.first.wait_for()
        expect((picks.all_inner_texts(), self.page.locator("#entry").is_visible()), (list(expected), False), "先点产品")
        picks.filter(has_text=product).click()
        self.page.wait_for_url(lambda url: not url.startswith(ENTRY))
        settle(self.page)

    def ask(self, user, password=PASSWORD, fresh=True):
        """填好账号点登录，停在「先点产品」那一屏。"""
        if fresh:
            self.open(ENTRY + "/?fresh=1")
        self.page.fill("#login", user)
        self.page.fill("#password", password)
        self.page.click("#go")
        self.page.locator("#which .pick").first.wait_for()

    def switch(self):
        """左下角菜单 → 切换账号，返回列出的几行 [(产品, 站点或账号名)]。"""
        self.page.locator('[data-slot="cc-user-menu"]').first.click()
        self.page.locator('[data-slot="cc-switch-account"]').click()
        rows = self.page.locator("#switch .pick")
        rows.first.wait_for()
        return [(r.locator("b").inner_text(), r.locator("small").inner_text()) for r in rows.all()]

    def go_to(self, text):
        self.page.locator("#switch .pick", has_text=text).first.click()
        self.page.wait_for_url(lambda url: not url.startswith(ENTRY))
        settle(self.page)

    def from_company(self, site, user, password):
        """从自己公司的对话页地址进来（书签、主屏幕图标、LINE、桌面版上次那家）：入口带着 ?site=，在入口登录页填账号。"""
        self.open(f"https://{site}/assistant")
        expect((self.page.url.startswith(ENTRY + "/?"), f"site={site}" in self.page.url), (True, True), "停在入口登录页且带着公司")
        self.cc(user, password, fresh=False)

    def web(self, site, user, password=PASSWORD, page=None):
        page = page or self.page
        self.open(f"https://{site}/", page)
        if page.locator("#password").count():
            page.fill("#username", user)
            page.fill("#password", password)
            page.press("#password", "Enter")
            settle(page)

    def at(self, page=None):
        return re.sub(r"[?#].*", "", (page or self.page).url)

    def who(self, site, page=None):
        """Who this browser is signed in as on a site (never starts a sign-in)."""
        probe = page or self.tab()
        probe.goto(f"https://{site}{WHO}")
        text = probe.evaluate("document.body.innerText")
        if not page:
            probe.close()
        found = re.search(r'"message":\s*"([^"@]+)@lab\.test"', text)
        return found.group(1) if found else "Guest"

    def corner(self):
        """左下角显示的账号。"""
        return self.page.locator('[data-slot="cc-user-menu"] .cc-nav-label').first.inner_text().split("·")[0].strip()

    def sign_out(self, to=""):
        reply = self.page.evaluate("""(to) => fetch('/api/method/pearnly_core.identity.sign_out' + to, {method: 'POST',
            headers: {'X-Frappe-CSRF-Token': window.csrf_token || (window.frappe && frappe.csrf_token) || ''}}).then((r) => r.json())""", to)
        self.open(reply["message"]["redirect_url"])

    def require(self, username, actions):
        """账号池管理员给这个人加（或清掉）登录后必须做的操作。"""
        base, api = "https://auth.lab", self.context.request
        token = api.post(base + "/realms/master/protocol/openid-connect/token", form={
            "grant_type": "password", "client_id": "admin-cli", "username": "lab-admin",
            "password": "lab-admin-only"}).json()["access_token"]
        users, auth = base + "/admin/realms/pearnly-business/users", {"Authorization": "Bearer " + token}
        person = api.get(f"{users}?username={username}&exact=true", headers=auth).json()[0]
        reply = api.put(f"{users}/{person['id']}", headers=auth, data={**person, "requiredActions": actions})
        expect(reply.ok, True, "设置必需操作")

    def done(self):
        leaked = [url for url in self.seen if "#pn" in url and not url.startswith(("https://auth.lab/", ENTRY))]
        self.context.close()
        return leaked


def settle(page):
    """Wait until the redirects stop."""
    last, still = "", 0
    for _ in range(80):
        page.wait_for_timeout(150)
        try:
            busy = page.evaluate("document.readyState") != "complete" or page.evaluate(
                "document.documentElement.classList.contains('pn-auto')")
        except Error:
            busy = True
        still = still + 1 if page.url == last and not busy else 0
        last = page.url
        if still >= 3:
            return


def forget_states():
    """让入口记的登录 state 全部过期（正式环境是 10 分钟）。"""
    script = "redis-cli --scan --pattern '*pearnly_ai_state*' | while read -r key; do redis-cli del \"$key\"; done"
    for redis in ("redis-queue", "redis-cache"):
        subprocess.run(["docker", "compose", "-p", "pearnly-entry-login-lab", "exec", "-T", redis, "sh", "-c", script],
                       check=True, capture_output=True, stdin=subprocess.DEVNULL)


SCENARIOS = []
starts = []      # when each sign-in was started at the CC entry (pace)


def scenario(name):
    def add(fn):
        SCENARIOS.append((name, fn))
        return fn
    return add


def expect(got, want, what=""):
    if got != want:
        raise AssertionError(f"{what} 应为 {want}，实际 {got}")


def on_password_page(page):
    expect(page.url.startswith("https://auth.lab/") and page.locator("#password").count() == 1, True, "停在密码页")


@scenario("A1 CC 入口：干净浏览器，两个账号池各登一次，左下角是本人")
def _(new):
    for user in ("erpone", "cowone"):
        p = new()
        p.cc(user)
        expect((p.at(), p.who(SITE_OF[user])), (f"https://{SITE_OF[user]}/assistant", user), user)
        expect(p.corner(), user, "左下角")


@scenario("A2 CC 入口：上一个人没退出（同池），输谁就是谁，左下角换成新的人")
def _(new):
    p = new()
    p.cc("cowtwo")
    expect(p.corner(), "cowtwo", "左下角")
    p.cc("cowone")
    expect((p.at(), p.who("cowork.lab"), p.corner()), ("https://cowork.lab/assistant", "cowone", "cowone"))
    expect(p.who("cowork2.lab"), "Guest", "上一个人在他公司站点上的登录")
    p.cc("cowtwo")
    expect((p.at(), p.corner()), ("https://cowork2.lab/assistant", "cowtwo"))


@scenario("A3 CC 入口：12-20 13:53 现场（另一个账号池留着别人，退出当前账号后再登）")
def _(new):
    p = new()
    p.cc("cowtwo")
    p.cc("erpone")
    expect(p.corner(), "erpone", "左下角")
    p.sign_out("?to=assistant")
    expect(p.page.url, ENTRY + "/?fresh=1&site=erp.lab", "退出后回到入口，带着刚退出的那家")
    p.cc("cowone")
    expect((p.at(), p.who("cowork.lab"), p.corner()), ("https://cowork.lab/assistant", "cowone", "cowone"))


@scenario("A4 CC 入口：密码错，不管浏览器里留着谁都不让进")
def _(new):
    for before in (None, "erpone", "erptwo", "cowone"):
        p = new()
        if before:
            p.cc(before)
        p.cc("erpone", "wrong-password")
        on_password_page(p.page)
        expect(p.page.locator(".pn-field-error").count(), 1, f"先登 {before}：显示密码错误")
        expect(p.who("erp.lab"), "Guest", f"先登 {before}")
        p.page.fill("#password", PASSWORD)
        p.page.click("#kc-login")
        settle(p.page)
        expect((p.at(), p.who("erp.lab")), ("https://erp.lab/assistant", "erpone"), "改对密码后")


@scenario("A5 CC 入口：密码页点「更换」登另一个人，进的是后来那个人")
def _(new):
    p = new()
    p.cc("erptwo")
    p.cc("erpone", "wrong-password")
    on_password_page(p.page)
    if p.page.locator("#who-change").count():
        p.page.click("#who-change")
    p.page.fill("#username", "linked")
    p.page.fill("#password", PASSWORD)
    p.page.click("#kc-login")
    settle(p.page)
    # linked 没在入口登记公司：提示没有可进的公司，但绝不是 erpone / erptwo
    expect(p.page.url, ENTRY + "/?none=1")
    expect({p.who(site) for site in ("erp.lab", "erp2.lab", "dms.lab")}, {"Guest"})


@scenario("A6 CC 入口：用邮箱、大小写不同的账号登录")
def _(new):
    p = new()
    p.cc("cowtwo")
    p.cc("CowOne@Lab.test")
    expect((p.at(), p.corner()), ("https://cowork.lab/assistant", "cowone"))
    p.cc("COWONE")
    expect((p.at(), p.corner()), ("https://cowork.lab/assistant", "cowone"), "同一个人再登一次")


@scenario("A7 CC 入口：一人管两家，选一次进选的那家；之后换人不受影响")
def _(new):
    p = new()
    p.cc("erpone")
    p.cc("erptwo")
    expect("/?pick=" in p.page.url, True, "出现公司选择")
    p.page.locator('a[href*="dms.lab"], button[value="dms.lab"]').first.click()
    settle(p.page)
    expect((p.at(), p.who("dms.lab"), p.who("erp.lab")), ("https://dms.lab/assistant", "erptwo", "Guest"))
    p.open(ENTRY + "/")
    expect((p.at(), p.corner()), ("https://dms.lab/assistant", "erptwo"), "再打开入口静默回上次公司")
    p.cc("erpone")
    expect((p.at(), p.corner()), ("https://erp.lab/assistant", "erpone"))


@scenario("A8 CC 入口：没有这个账号、没有可进的公司，都不会落到上一个人")
def _(new):
    p = new()
    p.cc("erpone")
    p.cc("ghost")
    on_password_page(p.page)
    expect(p.who("erp.lab"), "Guest")
    p.cc("nobody")
    expect(p.page.url, ENTRY + "/?none=1")
    p.page.locator('a[href="/?fresh=1"]').click()
    settle(p.page)
    p.cc("erpone", fresh=False)
    expect((p.at(), p.corner()), ("https://erp.lab/assistant", "erpone"))


@scenario("A9 CC 入口：忘记密码在别人的登录还在时打开找回密码页，不进别人")
def _(new):
    for before in (None, "erptwo"):
        p = new()
        if before:
            p.cc(before)
        p.open(ENTRY + "/?fresh=1")
        p.page.fill("#login", "erpone")
        p.page.click("#forgot")
        p.page.wait_for_url(lambda url: "reset-credentials" in url)
        settle(p.page)
        expect("reset-credentials" in p.page.url and p.page.locator("#username").count() == 1, True, "找回密码页")


@scenario("A10 CC 入口：勾「记住我」关掉浏览器再开，静默回本人；换人登照样按输入的")
def _(new):
    p = new()
    p.cc("cowtwo")
    state = p.context.storage_state()
    state["cookies"] = [c for c in state["cookies"] if c["expires"] != -1]      # 关浏览器后只剩长期 Cookie
    again = new(state=state)
    again.open(ENTRY + "/")
    expect((again.at(), again.corner()), ("https://cowork2.lab/assistant", "cowtwo"), "重开浏览器")
    again.cc("cowone")
    expect((again.at(), again.corner()), ("https://cowork.lab/assistant", "cowone"))


@scenario("A11 CC 入口：不勾「记住我」，关掉浏览器后账号池不留登录")
def _(new):
    p = new()
    p.open(ENTRY + "/?fresh=1")
    p.page.uncheck("#remember")
    p.cc("cowone", fresh=False)
    kept = [c["name"] for c in p.context.storage_state()["cookies"] if c["domain"] == "auth.lab" and c["expires"] != -1
            and c["name"] == "KEYCLOAK_IDENTITY"]
    expect((p.corner(), kept), ("cowone", []))


@scenario("A12 CC 入口：两个标签各登一人，先开着的密码页不会混成另一个人")
def _(new):
    p = new()
    p.cc("erpone", "wrong-password")
    on_password_page(p.page)
    other = p.tab()
    p.cc("erptwo", page=other)
    p.page.fill("#password", PASSWORD)
    p.page.click("#kc-login")
    settle(p.page)
    # 登录服务拒绝（这台浏览器刚登了 erptwo）；重要的是没有以任何人的身份进站
    expect((p.page.url.startswith("https://auth.lab/"), p.who("erp.lab")), (True, "Guest"))
    p.cc("erpone")
    expect((p.at(), p.corner()), ("https://erp.lab/assistant", "erpone"), "重新登录")


@scenario("A13 CC 入口：结束旧登录的回跳地址重复打开、伪造，都只出登录页")
def _(new):
    p = new()
    p.cc("erpone")
    p.cc("cowone")
    for url in [u for u in p.seen if "?state=" in u and u.startswith(ENTRY)] + [ENTRY + "/?state=forged"]:
        p.open(url)
        expect(p.page.locator("#login").count(), 1, url)


@scenario("A14 CC 入口：上一个人的登录还有必须改的密码没改，换人照样进新的人")
def _(new):
    p = new()
    p.cc("erptwo")
    p.require("erptwo", ["UPDATE_PASSWORD"])
    try:
        p.cc("erpone")
        if "/login-actions/authenticate" in p.page.url or "/openid-connect/auth" in p.page.url:
            # 拿不到旧登录的凭据时由退出确认页自动确认，密码带不过来，在密码页再输一次
            on_password_page(p.page)
            expect(p.page.locator("#who").inner_text().startswith("erpone"), True, "密码页是刚才输的账号")
            p.page.fill("#password", PASSWORD)
            p.page.click("#kc-login")
            settle(p.page)
        expect((p.at(), p.who("erp.lab"), p.corner()), ("https://erp.lab/assistant", "erpone", "erpone"))
    finally:
        p.require("erptwo", [])


@scenario("A15 CC 入口：密码页停到过期再提交，进输的人，不进另一个账号池里留着的人")
def _(new):
    p = new()
    p.cc("cowtwo")
    p.cc("erpone", "wrong-password")
    on_password_page(p.page)
    forget_states()
    p.page.fill("#password", PASSWORD)
    p.page.click("#kc-login")
    settle(p.page)
    expect((p.at(), p.corner()), ("https://erp.lab/assistant", "erpone"))


@scenario("B1 切换站点：同池进得了直接进，进不了回入口登录页，登谁是谁")
def _(new):
    p = new()
    p.cc("erptwo")
    p.open("https://dms.lab/assistant")
    expect((p.at(), p.corner()), ("https://dms.lab/assistant", "erptwo"), "同一个人的另一家")
    p.open("https://erp.lab/assistant")
    expect(p.page.url, ENTRY + "/?fresh=1&site=erp.lab", "别人的公司")
    p.cc("erpone", fresh=False)
    expect((p.at(), p.corner()), ("https://erp.lab/assistant", "erpone"))
    p.open("https://cowork.lab/assistant")
    expect(p.page.locator("#login").count(), 1, "跨池")
    p.cc("cowone", fresh=False)
    expect((p.at(), p.corner(), p.who("erp.lab")), ("https://cowork.lab/assistant", "cowone", "erpone"),
           "两个产品各登各的，切回去仍是本人")


@scenario("C1 三个产品网页：干净登录、错密码、退出后换人")
def _(new):
    for site, first, second in (("erp.lab", "erpone", "linked"), ("dms.lab", "dmsone", "erptwo"),
                                ("cowork.lab", "cowone", None)):
        p = new()
        p.web(site, first, "wrong-password")
        on_password_page(p.page)
        expect(p.who(site), "Guest", site)
        p.web(site, first)
        expect(p.who(site), first, site)
        p.open(f"https://{site}/assistant")
        expect(p.corner(), first, site)
        p.sign_out()
        on_password_page(p.page)      # 不出退出确认页，直接回登录页
        if second:
            p.web(site, second)
            expect(p.who(site), second, site + " 换人")


@scenario("C2 产品网页与 CC 入口先后两个人：网页留着旧登录，入口登谁是谁")
def _(new):
    p = new()
    p.web("erp.lab", "linked")
    expect(p.who("erp.lab"), "linked")
    p.cc("erpone")
    expect((p.who("erp.lab"), p.corner()), ("erpone", "erpone"))
    p.sign_out("?to=assistant")
    p.web("erp.lab", "linked")
    expect(p.who("erp.lab"), "linked", "入口退出后网页登另一个人")


@scenario("C3 同池别家的网页：上一个人不属于这家就拒绝并给登录按钮，点了能登自己的号")
def _(new):
    p = new()
    p.web("erp.lab", "erpone")
    p.open("https://dms.lab/")
    expect(p.who("dms.lab"), "Guest")
    p.page.locator('a[href*="/logout"]').first.click()
    settle(p.page)
    p.web("dms.lab", "dmsone")
    expect(p.who("dms.lab"), "dmsone")


def line(p, user="lineone"):
    p.open("https://erp.lab/api/method/pearnly_core.account.line_login.enter?to=/assistant")
    if "/realms/fakeline/" in p.page.url:
        p.page.fill("#username", user)
        p.page.fill("#password", PASSWORD)
        p.page.press("#password", "Enter")
        settle(p.page)


@scenario("D1 LINE 链接：绑了谁进谁；没绑定的 LINE 不让进")
def _(new):
    p = new(ua=LINE_UA)
    line(p)
    expect((p.at(), p.who("erp.lab"), p.corner()), ("https://erp.lab/assistant", "linked", "linked"))
    p = new(ua=LINE_UA)
    line(p, "linetwo")
    expect(p.who("erp.lab"), "Guest")


@scenario("D2 LINE 链接：手机里留着别人的密码登录，仍进 LINE 绑的人")
def _(new):
    for site, before in (("erp.lab", "erpone"), ("erp2.lab", "erptwo")):
        p = new(ua=LINE_UA)
        p.web(site, before)
        expect(p.who(site), before)
        p.context.clear_cookies(domain="erp.lab")      # 站点登录过期、账号池登录还在
        line(p)
        expect((p.at(), p.who("erp.lab")), ("https://erp.lab/assistant", "linked"), f"先密码登过 {before}")


@scenario("D3 LINE 链接：本人先用密码登过，直接进、不多走一遍 LINE")
def _(new):
    p = new(ua=LINE_UA)
    p.web("erp.lab", "linked")
    p.context.clear_cookies(domain="erp.lab")
    p.open("https://erp.lab/api/method/pearnly_core.account.line_login.enter?to=/assistant")
    expect((p.at(), p.who("erp.lab")), ("https://erp.lab/assistant", "linked"))


@scenario("D4 LINE 里打开 CC 入口：LINE 登录还在时输别的账号，进输的人")
def _(new):
    p = new(ua=LINE_UA)
    line(p)
    p.cc("erpone")
    expect((p.who("erp.lab"), p.corner()), ("erpone", "erpone"))


TWINS = (("erp.lab", "erp-pw", "twin.erp"), ("cowork2.lab", "cow-pw", "twin.cow"))  # scan: fake


@scenario("G1 两家不同产品各有一个 twin：从自己公司的对话页登，各进各的站；用另一个 twin 的密码不让进")
def _(new):
    for site, password, who in TWINS:
        p = new()
        p.from_company(site, "twin", password)
        expect((p.at(), p.who(site)), (f"https://{site}/assistant", who), site)
        p = new()
        p.from_company(site, "twin", "cow-pw" if password == "erp-pw" else "erp-pw")  # scan: fake
        on_password_page(p.page)
        expect([p.who(s) for s, _password, _who in TWINS], ["Guest", "Guest"], "用另一个 twin 的密码")


@scenario("G2 同一个浏览器先后两个 twin：从谁家进来就是谁，回到入口按上次那家")
def _(new):
    p = new()
    for site, password, who in (*TWINS, TWINS[0]):
        if p.who(site) != "Guest":
            p.open(f"https://{site}/assistant")
            p.sign_out("?to=assistant")
        p.from_company(site, "twin", password)
        expect((p.at(), p.who(site)), (f"https://{site}/assistant", who), site)
    p.sign_out("?to=assistant")
    p.cc("twin", "erp-pw")  # scan: fake
    expect((p.at(), p.who("erp.lab")), ("https://erp.lab/assistant", "twin.erp"), "没带公司：按上次用过的池")


@scenario("G3 产品网页：twin 拿自己的账号去别家站点登录被拒，去自己家能登")
def _(new):
    for site, password in (("cowork2.lab", "erp-pw"), ("cowork.lab", "erp-pw"), ("erp.lab", "cow-pw"), ("erp2.lab", "erp-pw"),
                           ("cowork.lab", "cow-pw")):
        p = new()
        p.web(site, "twin", password)
        expect(p.who(site), "Guest", f"{site} 用 {password}")
    for site, password, who in TWINS:
        p = new()
        p.web(site, "twin", password)
        expect(p.who(site), who, site)


@scenario("G4 从别家产品的对话页进来、填的账号不在那家的池：照旧按账号在的池登，进自己的站")
def _(new):
    p = new()
    p.from_company("cowork.lab", "erpone", PASSWORD)
    expect((p.at(), p.who("erp.lab"), p.who("cowork.lab")), ("https://erp.lab/assistant", "erpone", "Guest"))


@scenario("G5 从自己公司进来、密码页中途断了：回到的登录页还带着公司，再登仍进自己的站")
def _(new):
    p = new()
    p.from_company("cowork2.lab", "twin", "erp-pw")  # scan: fake
    on_password_page(p.page)
    state = re.search(r"[?&]state=([^&]+)", [u for u in p.seen if "/protocol/openid-connect/auth" in u][-1]).group(1)
    p.open(f"{ENTRY}/api/method/pearnly_control.assistant_entry.api.callback?error=temporarily_unavailable&state={state}")
    expect(p.page.url, ENTRY + "/?fresh=1&site=cowork2.lab", "登录页带着公司")
    p.cc("twin", "cow-pw", fresh=False)  # scan: fake
    expect((p.at(), p.who("cowork2.lab")), ("https://cowork2.lab/assistant", "twin.cow"))


@scenario("H1 同一个人两边都有、密码一样：第一次点一下，之后用「切换账号」来回切，第二次起不输密码")
def _(new):
    p = new()
    p.ask("duo")
    p.choose("ERP")
    expect((p.at(), p.who("erp2.lab"), p.who("cowork.lab")), ("https://erp2.lab/assistant", "duo.erp", "Guest"), "点 ERP")
    expect(p.switch(), [("ERP", "erp2.lab"), ("Cowork", "duo")], "另一个产品还没登过：只写账号名")
    p.go_to("Cowork")
    on_password_page(p.page)
    expect(p.page.input_value("#username"), "duo", "账号已带过去")
    p.page.fill("#password", PASSWORD)
    p.page.press("#password", "Enter")
    settle(p.page)
    expect((p.at(), p.who("cowork.lab"), p.who("erp2.lab")), ("https://cowork.lab/assistant", "duo.cow", "duo.erp"), "切到 Cowork")
    expect(p.switch(), [("Cowork", "cowork.lab"), ("ERP", "erp2.lab")], "两边都登过")
    p.go_to("ERP")
    expect((p.at(), p.corner()), ("https://erp2.lab/assistant", "duo"), "切回来不输密码")


@scenario("H2 退出再登：回到刚退出的那家，不再问；新开入口按上次登进的")
def _(new):
    p = new()
    for product, site, who in (("ERP", "erp2.lab", "duo.erp"), ("Cowork", "cowork.lab", "duo.cow")):
        if product == "ERP":
            p.ask("duo")
            p.choose(product)
        else:
            p.switch()
            p.go_to(product)
            p.page.fill("#password", PASSWORD)
            p.page.press("#password", "Enter")
            settle(p.page)
    p.open("https://erp2.lab/assistant")
    p.sign_out("?to=assistant")
    expect(p.page.url, ENTRY + "/?fresh=1&site=erp2.lab", "退出后带着刚退出的那家")
    p.cc("duo", fresh=False)
    expect((p.at(), p.who("erp2.lab")), ("https://erp2.lab/assistant", "duo.erp"), "退出 ERP 再登还是 ERP")
    p.sign_out("?to=assistant")
    p.cc("duo")
    expect(p.at(), "https://erp2.lab/assistant", "没带公司：按上次用这个名字登进的")


@scenario("H3 两个不同的人同名：点错产品登不进，回来再问一次；点对了进自己那家")
def _(new):
    p = new()
    p.ask("twin", "cow-pw")  # scan: fake
    p.choose("ERP")
    on_password_page(p.page)
    expect([p.who(s) for s, _password, _who in TWINS], ["Guest", "Guest"], "点错产品")
    p.ask("twin", "cow-pw")  # scan: fake
    p.choose("Cowork")
    expect((p.at(), p.who("cowork2.lab"), p.who("erp.lab")), ("https://cowork2.lab/assistant", "twin.cow", "Guest"), "点对了")
    p.sign_out("?to=assistant")
    p.cc("twin", "erp-pw")  # scan: fake
    on_password_page(p.page)                         # 同一台设备换成另一个 twin：第一次仍按上次的
    p.ask("twin", "erp-pw")  # scan: fake
    p.choose("ERP")                                  # 没登成就再问，不锁死
    expect((p.at(), p.who("erp.lab")), ("https://erp.lab/assistant", "twin.erp"), "另一个 twin 进自己那家")


@scenario("H4 有两家公司：登过的、同一个账号能进的都列出来；加一家新的；换人登的也在")
def _(new):
    p = new()
    p.cc("erptwo")
    p.page.locator('a.pick[href*="erp2.lab"]').click()
    settle(p.page)
    expect(p.switch(), [("ERP", "erp2.lab"), ("DMS", "dms.lab")], "一人管两家：另一家直接列出")
    p.go_to("dms.lab")
    expect((p.at(), p.corner()), ("https://dms.lab/assistant", "erptwo"), "同一个账号直接进，不输密码")
    p.switch()
    p.page.locator("#switch .link-btn").click()
    p.cc("cowone", fresh=False)
    expect(p.at(), "https://cowork.lab/assistant", "加一家新的")
    expect(p.switch(), [("Cowork", "cowork.lab"), ("DMS", "dms.lab"), ("ERP", "erp2.lab")], "登过的都在，最近的在前")


@scenario("H5 选产品那一屏：返回改名字、忘记密码；没登录过的设备打开切换页是登录页")
def _(new):
    p = new()
    p.ask("duo")
    p.page.click("#which-back")
    expect((p.page.input_value("#login"), p.page.input_value("#password")), ("duo", PASSWORD), "返回后填的还在")
    p.page.fill("#login", "erpone")
    p.page.click("#go")
    p.page.wait_for_url(lambda url: not url.startswith(ENTRY))
    settle(p.page)
    expect(p.at(), "https://erp.lab/assistant", "改成只在一边的名字：不问")
    p = new()
    p.open(ENTRY + "/?fresh=1")
    p.page.fill("#login", "duo")
    p.page.click("#forgot")
    p.page.locator("#which .pick", has_text="Cowork").click()
    p.page.wait_for_url(re.compile("^https://auth.lab/realms/pearnly-cowork/login-actions/reset-credentials"))
    p = new()
    p.open(ENTRY + "/?switch=1")
    expect((p.page.locator("#switch").count(), p.page.locator("#entry").is_visible()), (0, True), "没有登录过的地方")


@scenario("F1 控制面后台：本地账号登录，错密码不进，换人是新的人")
def _(new):
    p = new()

    def login(user, password):
        p.open("https://control.lab/login")
        p.page.evaluate("""([usr, pwd]) => fetch('/api/method/login', {method: 'POST',
            headers: {'Content-Type': 'application/json'}, body: JSON.stringify({usr, pwd})}).then((r) => r.status)""",
                        [user, password])
        return p.who("control.lab")

    expect(login("boss@lab.test", "wrong-password"), "Guest")
    expect(login("boss@lab.test", PASSWORD), "boss")
    expect(login("helper@lab.test", PASSWORD), "helper")


@scenario("E1 登录回调被浏览器发两次：换账号后第二次不落回上一个人")
def _(new):
    p = new()
    p.web("erp.lab", "linked")
    old = [c for c in p.context.cookies("https://erp.lab") if c["name"] == "sid"]
    p.context.clear_cookies(domain="auth.lab")       # 账号池登录已过期、站点登录还在
    calls = []
    p.page.on("request", lambda r: calls.append(r.url) if "pearnly_core.identity.callback" in r.url else None)
    p.cc("erpone")
    expect(p.who("erp.lab"), "erpone")
    p.page.goto("about:blank")                       # 页面还没回来的请求会把新登的 Cookie 又写回去，先离开
    p.context.add_cookies(old)                       # 第一次回应没送到：浏览器里还是上一个人的登录
    expect(p.who("erp.lab"), "linked", "前提")
    p.open(calls[-1])
    expect(p.who("erp.lab"), "erpone")


def pace():
    """The entry takes 30 sign-in starts a minute from one address (assistant_entry/api.py) and every scenario comes from
    one: wait until the next one (at most 7 starts) fits, or it is refused with 429 and looks like a broken sign-in."""
    while len([t for t in starts if time.monotonic() - t < 61]) > 20:
        time.sleep(1)


def run(engine, playwright, proxy, only):
    browser = getattr(playwright, engine).launch(proxy={"server": proxy})
    for name, fn in SCENARIOS:
        if only and name.split()[0] != only:
            continue
        pace()
        people = []

        def new(ua=None, state=None):
            people.append(Person(browser, ua, state))
            return people[-1]

        problem = ""
        try:
            fn(new)
        except (AssertionError, Error) as error:
            problem = str(error).split("\n")[0][:300] + "｜停在 " + (people[-1].page.url[:120] if people else "")
        leaked = [url for p in people for url in p.done()]
        if leaked and not problem:
            problem = f"密码留在公司页面的地址栏 {len(leaked)} 次"
        results.append(not problem)
        print(("PASS " if not problem else "FAIL ") + f"[{engine}] {name}" + (f"  {problem}" if problem else ""), flush=True)
    browser.close()


def main():
    args = sys.argv[1:]
    only = args.pop(args.index("--only") + 1) if "--only" in args else ""
    engines = [a for a in args if a != "--only"] or ["chromium", "webkit"]
    proxy = lab_proxy()
    with sync_playwright() as playwright:
        for engine in engines:
            run(engine, playwright, proxy, only)
    print(f"{sum(results)}/{len(results)} passed")
    raise SystemExit(0 if results and all(results) else 1)


if __name__ == "__main__":
    main()
