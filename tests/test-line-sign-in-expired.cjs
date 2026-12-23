// 用 LINE 身份换票的两个页面（DMS 交接页、ERP 手机盘点）：登录还在、身份令牌已过期时重新登录一次再继续（D-65）。
//
// SDK 替身照 LIFF SDK 2.32.1 的真实做法：登录与否只看访问令牌；`getIDToken` 原样给出存着的那张；`init` 已登录时不换新的，
// 登录回来只有在没登录时才兑换新令牌。每次 `open` 是一次页面载入，浏览器存储跨载入保留。
const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");

const APPS = path.join(__dirname, "../apps");

// 从 LINE 登录回来先落到哪、最后停在哪：落地地址取开户与部署核对的那份规定（`line_liff.endpoint`，ERP / Cowork 是站点根，DMS 是交接页），
// LINE 把目标页写进 `liff.state`、登录参数加在落地地址上；落在站点根的再经站点自己的跳转（`login_redirect.liff_landing` 原文）。
// 不靠假设「登录直接回到那一页」（D-79 就是这么漏掉的）。
const LANDING = `
import importlib.util, sys, types
from urllib.parse import parse_qsl, urlencode, urlsplit
root, product, target = sys.argv[1:4]
def load(name, file):
    spec = importlib.util.spec_from_file_location(name, root + "/" + file); module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module); return module
for name, attrs in {"frappe": {}, "werkzeug": {}, "werkzeug.exceptions": {"HTTPException": Exception}, "werkzeug.utils": {"redirect": None}}.items():
    sys.modules[name] = types.ModuleType(name); sys.modules[name].__dict__.update(attrs)
class Quiet(types.ModuleType):
    __path__ = []
    def __getattr__(self, name): return lambda *args, **kwargs: None
sys.modules["pearnly_core"] = Quiet("pearnly_core")
endpoint = load("line_liff", "pearnly_control/pearnly_control/onboarding/line_liff.py").endpoint("shop.example", product)
gate = load("login_redirect", "pearnly_core/pearnly_core/login_redirect.py")
state = target[len(endpoint.rstrip("/")):]
query = {"liff.state": state, "code": "c", "state": "s", "liffClientId": "1", "liffRedirectUri": target}
landed = urlsplit(endpoint).path
if landed in ("/", "/desk", "/app"):
    print("https://shop.example" + gate.liff_landing(query))
else:
    print(endpoint + "?" + urlencode(query))
`;
const landings = new Map();
function landing(product, target) {
  const key = `${product} ${target}`;
  if (!landings.has(key)) landings.set(key, execFileSync("python3", ["-c", LANDING, APPS, product, target], { encoding: "utf8" }).trim());
  return landings.get(key);
}
const SIGN_IN = fs.readFileSync(path.join(APPS, "pearnly_core/pearnly_core/public/line/sign-in.js"), "utf8");
const inline = (file) => [...fs.readFileSync(path.join(APPS, file), "utf8").matchAll(/<script>([\s\S]*?)<\/script>/g)].at(-1)[1];
const PAGES = {
  dms: { script: inline("pearnly_dms/pearnly_dms/www/liff/dms-booking.html"), url: "https://shop.example/liff/dms-booking?draft=abc", auth: "browser_auth", product: "dms" },
  account: { script: inline("pearnly_dms/pearnly_dms/www/liff/dms-booking.html"), url: "https://shop.example/liff/dms-booking?action=portal", auth: "authenticate", product: "dms" },
  erp: { script: inline("pearnly_erp_portal/pearnly_erp_portal/www/stocktake.html"), url: "https://shop.example/stocktake", auth: "api_line_stocktake_auth", product: "erp" },
};

const storage = (map) => ({
  getItem: (k) => (map.has(k) ? map.get(k) : null), setItem: (k, v) => map.set(k, String(v)), removeItem: (k) => map.delete(k),
});

// 一个浏览器：`accepts(token)` 是服务端认不认这张身份令牌；`refuse` 是不认时的回应。
function browser(page, { token = "", accepts, refuse = { status: 401, message: "dms_booking.line_sign_in_required" }, inClient = false, siteUser = false, liffId = "1-a", cancel = false, checked = false, lost = false }) {
  const local = new Map(), session = new Map();
  if (token) local.set("access", "a").set("id", token);
  const seen = { asked: [], logins: [], reloads: 0, shown: "", went: "" };
  const addresses = [];
  let returning = false, issued = 0;

  async function open(href = PAGES[page].url) {
    let left = false;
    const elements = {};
    const element = (id) => (elements[id] ??= { style: {}, classList: { add() {}, remove() {} }, querySelector: element, querySelectorAll: () => [] });
    const at = new URL(href);
    const location = {
      href, search: at.search, pathname: at.pathname, origin: at.origin,
      replace(to) { left = true; seen.went = to; }, reload() { left = true; seen.reloads++; },
    };
    const context = {
      URL, URLSearchParams, console, setTimeout, clearTimeout, setInterval, clearInterval, location,
      navigator: { language: "zh", userAgent: "Chrome" }, history: { replaceState: (_state, _title, url) => addresses.push(url) },
      document: { referrer: "", getElementById: element, createElement: element, addEventListener() {}, visibilityState: "visible" },
      localStorage: storage(local), sessionStorage: storage(session), addEventListener() {},
      fetch: async (url, options = {}) => {
        const method = String(url).split("?")[0].split(".").pop();
        const ok = (message) => ({ ok: true, status: 200, json: async () => ({ message }) });
        if (method.endsWith("config")) return ok({ liff_id: liffId, csrf_token: "x" });
        if (method.endsWith("tasks")) return ok([]);
        if (method !== PAGES[page].auth) return ok({});
        const id = JSON.parse(options.body).id_token;
        seen.asked.push(id);
        if (id ? accepts(id) : siteUser) return ok({ ticket: "T", language: "zh" });
        const refused = id ? refuse : { status: 401, message: "dms_booking.line_sign_in_required" };
        return { ok: false, status: refused.status, json: async () => ({ _server_messages: JSON.stringify([JSON.stringify({ message: refused.message })]) }) };
      },
    };
    context.window = context;
    context.liff = {
      init: async () => {
        if (returning && cancel) { returning = false; throw new Error("access_denied"); }
        if (returning && !/[?&]code=c(&|$)/.test(href)) returning = false;   // 没带登录参数到这一页：SDK 换不到令牌
        if (lost) returning = false;   // 登录参数丢在半路（D-79）：回来了，SDK 仍算没登录
        if ((returning || inClient) && !local.has("access")) local.set("access", "a").set("id", `fresh${++issued}`);
        returning = false;
        if (checked && !accepts(local.get("id"))) throw Object.assign(new Error("exp"), { code: "INVALID_ID_TOKEN" });
      },
      isLoggedIn: () => local.has("access"), getIDToken: () => local.get("id") ?? null,
      logout: () => { local.delete("access"); local.delete("id"); }, isInClient: () => inClient,
      login: ({ redirectUri }) => { assert.equal(inClient, false, "login() is not available inside LINE"); left = true; seen.logins.push(redirectUri); },
    };
    vm.createContext(context);
    vm.runInContext(SIGN_IN, context);
    vm.runInContext(PAGES[page].script, context);
    for (let turn = 0; turn < 30; turn++) await new Promise(setImmediate);
    seen.shown = page === "erp" ? elements.app?.innerHTML ?? "" : elements.msg?.textContent ?? "";
    return left;
  }

  // 一直走到页面不再离开（最多 6 次载入，走不完就是来回跳）
  async function run(href) {
    for (let step = 0; step < 6; step++) {
      const logins = seen.logins.length;
      if (!(await open(href)) || seen.went) return seen;
      if (seen.logins.length > logins) { returning = true; href = cancel ? seen.logins.at(-1) + (seen.logins.at(-1).includes("?") ? "&" : "?") + "error=access_denied&liffOAuth2Error=true"
        : landing(PAGES[page].product, seen.logins.at(-1)); seen.landed = href; }
    }
    throw new Error("the page keeps reloading");
  }
  return { run, seen, local, addresses };
}

const fresh = (id) => id.startsWith("fresh");

for (const page of ["dms", "account", "erp"]) {
  test(`${page}: signed in but the identity is refused — signs in again once and goes on`, async () => {
    const { run, local } = browser(page, { token: "old", accepts: fresh });
    const seen = await run();
    assert.deepEqual(seen.asked, ["old", "fresh1"]);
    assert.deepEqual(seen.logins, [PAGES[page].url]);
    if (page === "erp") assert.doesNotMatch(seen.shown, /error/);
    else assert.match(seen.went, /pearnly-app/);
    assert.equal(local.has("pearnly_line_sign_in_again"), false, "the next expiry can sign in again");
  });

  test(`${page}: inside LINE the page is opened again instead of calling login()`, async () => {
    const seen = await browser(page, { token: "old", accepts: fresh, inClient: true }).run();
    assert.deepEqual([seen.asked, seen.reloads, seen.logins], [["old", "fresh1"], 1, []]);
  });

  test(`${page}: still refused after signing in — stops and says the sign-in could not be confirmed`, async () => {
    const seen = await browser(page, { token: "old", accepts: () => false }).run();
    assert.equal(seen.logins.length, 1);
    if (page === "erp") {
      assert.match(seen.shown, /error/);
      assert.doesNotMatch(seen.shown, /notBound/, "an expired sign-in is not an unbound account");
    } else assert.equal(seen.shown, "dms.edit.lineSignIn");
  });

  test(`${page}: LINE itself is down or the account is not bound — no sign-in, its own words`, async () => {
    const down = await browser(page, { token: "ok", accepts: () => false, refuse: { status: 503, message: "dms_booking.line_unreachable" } }).run();
    const unbound = await browser(page, { token: "ok", accepts: () => false, refuse: { status: 403, message: "dms_booking.not_bound" } }).run();
    assert.deepEqual([down.logins, unbound.logins], [[], []]);
    if (page === "erp") {
      assert.doesNotMatch(down.shown, /notBound/);
      assert.match(unbound.shown, /notBound/);
    } else assert.deepEqual([down.shown, unbound.shown], ["dms.edit.lineUnreachable", "dms.edit.notBound"]);
  });

  test(`${page}: sign-in cancelled — says so and does not send the person to LINE again`, async () => {
    const seen = await browser(page, { token: "old", accepts: fresh, cancel: true }).run();
    assert.equal(seen.logins.length, 1);
    if (page === "erp") assert.match(seen.shown, /error/);
    else assert.equal(seen.shown, "dms.edit.lineSignIn");
  });
}

test("the SDK itself refuses the stored identity in init: also signs in again once", async () => {
  for (const page of ["dms", "erp"])
    for (const inClient of [false, true]) {
      const seen = await browser(page, { token: "old", accepts: fresh, checked: true, inClient }).run();
      assert.deepEqual([seen.asked, seen.logins.length + seen.reloads], [["fresh1"], 1], page);
    }
});

test("inside LINE an old identity left in the address is dropped before the page opens again", async () => {
  const { run, addresses } = browser("dms", { token: "old", accepts: fresh, checked: true, inClient: true });
  await run(PAGES.dms.url + "#id_token=old");
  assert.deepEqual(addresses.slice(0, 1), [PAGES.dms.url]);
});

test("back from LINE every page is the one asked for, with the sign-in answer, whatever the product's landing address", async () => {
  for (const page of ["dms", "account", "erp"])
    for (const token of ["", "old"]) {
      const seen = await browser(page, { token, accepts: fresh }).run();
      const at = new URL(seen.landed), asked = new URL(PAGES[page].url);
      assert.equal(at.pathname, asked.pathname, page);
      for (const [name, value] of asked.searchParams) assert.ok(at.searchParams.get(name) === value || at.searchParams.get("liff.state").includes(`${name}=${value}`), page);
      assert.equal(at.searchParams.get("liffClientId"), "1", page);
      assert.equal(seen.logins.length, 1, page);
      assert.equal(seen.asked.at(-1), "fresh1", page);
    }
});

test("only the shared file ever sends anyone to LINE's sign-in", () => {
  const found = [];
  const walk = (dir) => fs.readdirSync(dir, { withFileTypes: true }).forEach((entry) => {
    const file = path.join(dir, entry.name);
    if (entry.isDirectory()) { if (!["node_modules", "pearnly-app", "assistant", "vendor"].includes(entry.name) || dir.endsWith("frontend")) walk(file); }
    else if (/\.(js|ts|tsx|vue|html)$/.test(entry.name) && /liff\??\.login\(\{|liff\.login\(\)/.test(fs.readFileSync(file, "utf8").replace(/^\s*\/\/.*$/gm, ""))) found.push(path.relative(APPS, file));
  });
  walk(APPS);
  walk(path.join(APPS, "../frontend/src"));
  assert.deepEqual(found, ["pearnly_core/pearnly_core/public/line/sign-in.js"], "use line/sign-in.js: it stops instead of going round in circles");
});

test("back from LINE but still not signed in: one sign-in, then it says so (D-79)", async () => {
  for (const page of ["dms", "account", "erp"])
    for (const token of ["", "old"]) {
      const { run, seen } = browser(page, { token, accepts: fresh, lost: true });
      await run();
      assert.equal(seen.logins.length, 1, page);
      if (page === "erp") assert.match(seen.shown, /error/);
      else assert.equal(seen.shown, "dms.edit.lineSignIn");
      const before = seen.logins.length;
      await run();
      assert.equal(seen.logins.length, before, "opening it again at once does not start over");
    }
});

test("sign-in cancelled, then the page is opened again at once: it goes to sign-in", async () => {
  for (const page of ["dms", "erp"]) {
    const { run, seen } = browser(page, { token: "old", accepts: fresh, cancel: true });
    await run();
    await run();
    assert.ok(seen.logins.length > 1, page);
  }
});

test("a site without LINE pages still says the entry is not enabled", async () => {
  const seen = await browser("dms", { token: "x", accepts: () => false, refuse: { status: 401, message: "dms_booking.line_auth_required" } }).run();
  assert.equal(seen.shown, "dms.edit.liffUnavailable");
});

test("the parameters of the previous sign-in are not taken into the next one", async () => {
  const seen = await browser("dms", { token: "old", accepts: fresh }).run(PAGES.dms.url + "&code=c&state=s&liffClientId=1&liffRedirectUri=x");
  assert.deepEqual(seen.logins, [PAGES.dms.url]);
});

test("stocktake: not signed in to LINE — a site sign-in is enough; without one it goes to LINE", async () => {
  const site = await browser("erp", { accepts: fresh, siteUser: true }).run();
  assert.deepEqual([site.asked, site.logins], [[""], []]);
  const without = await browser("erp", { accepts: fresh, siteUser: true, liffId: "" }).run();
  assert.deepEqual([without.asked, without.logins], [[""], []], "a site without LINE pages");
  const none = await browser("erp", { accepts: fresh }).run();
  assert.deepEqual([none.asked, none.logins.length], [["", "fresh1"], 1]);
});
