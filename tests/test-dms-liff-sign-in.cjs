// DMS 的 LIFF 交接页（www/liff/dms-booking.html）：LINE 登录回来后 SDK 的 `init` 不返回时，页面照样往下走或说清楚，不一直转圈。
//
// 2026-12-23 三星真机：站点直链在 LINE 内置浏览器里打开，登录成功后一直「正在加载资料」。LIFF SDK（2.32.1）在安卓普通浏览器登录回来时
// 弹「登录成功」框并等一个不会完成的 Promise，点「继续」只会开新标签页，内置浏览器开不了。这里照页面原样跑它的脚本，SDK 用替身。
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test, mock } = require("node:test");
const vm = require("node:vm");

const PAGE = path.join(__dirname, "../apps/pearnly_dms/pearnly_dms/www/liff/dms-booking.html");
const SCRIPT = fs.readFileSync(PAGE, "utf8").match(/<script>\s*(\(function \(\) \{[\s\S]*?\}\)\(\);)\s*<\/script>/)[1];
const SIGN_IN = fs.readFileSync(path.join(__dirname, "../apps/pearnly_core/pearnly_core/public/line/sign-in.js"), "utf8");
const BACK = "?draft=abc&liffClientId=1&liffRedirectUri=x&code=c&state=s";

async function open(search, liff, seconds, referrer = "") {
  mock.timers.enable({ apis: ["setTimeout", "setInterval"] });
  const calls = [];
  const elements = { msg: {}, spin: {}, chat: {} };
  const session = new Map();
  const location = {
    search, pathname: "/liff/dms-booking", origin: "https://shop.example", href: "https://shop.example/liff/dms-booking" + search,
    replace(target) { calls.push(["go", target, location.search]); },
  };
  const answers = {
    browser_config: { liff_id: "1-a", csrf_token: "x" }, browser_text: {},
    browser_auth: { ticket: "T", language: "zh" }, authenticate: { ticket: "T", language: "zh" },
  };
  const context = {
    URL, URLSearchParams, setTimeout, setInterval, clearInterval, location, navigator: { language: "zh", userAgent: "Android" },
    document: { referrer, getElementById: (id) => elements[id] },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    sessionStorage: { getItem: (k) => session.get(k) ?? null, setItem: (k, v) => session.set(k, v) },
    history: { replaceState(_state, _title, url) { location.search = ""; location.pathname = url; } },
    fetch: async (url, options) => {
      const method = String(url).split("?")[0].split(".").pop();
      calls.push([method, options.body ? JSON.parse(options.body).id_token : undefined]);
      return { ok: true, json: async () => ({ message: answers[method] }) };
    },
  };
  context.window = context;
  context.liff = { login: () => calls.push(["login"]), logout() {}, isInClient: () => false, ...liff };
  vm.createContext(context);
  vm.runInContext(SIGN_IN, context);
  vm.runInContext(SCRIPT, context);
  for (let step = 0; step < seconds * 2; step++) {
    for (let turn = 0; turn < 20; turn++) await Promise.resolve();
    await new Promise(setImmediate);
    mock.timers.tick(500);
  }
  await new Promise(setImmediate);
  mock.timers.reset();
  return { calls, elements, went: calls.filter((c) => c[0] === "go"), asked: calls.filter((c) => ["browser_auth", "authenticate"].includes(c[0])) };
}

const never = () => new Promise(() => {});

test("signed in but init never settles: the editor opens with that identity, once", async () => {
  const seen = await open(BACK, { init: never, isLoggedIn: () => true, getIDToken: () => "tok" }, 5);
  assert.deepEqual(seen.asked, [["browser_auth", "tok"]]);
  assert.equal(seen.went.length, 1);
  assert.match(seen.went[0][1], /#\/dms\/editor\?draft=abc&editor=booking$/);
  assert.equal(seen.went[0][2], "", "the sign-in parameters are gone before leaving, so the next page's init sees none");
});

// 真机（12-23 三星，访问日志）：登录回来先到 BACK 那样的地址，SDK 约 1 秒后自己再跳到只剩 draft 的地址，登录参数只留在来源地址里。
test("the second hop after sign-in: only the page before carries the sign-in parameters, and the editor still opens", async () => {
  const seen = await open("?draft=abc", { init: never, isLoggedIn: () => true, getIDToken: () => "tok" }, 5, "https://shop.example/liff/dms-booking" + BACK);
  assert.deepEqual(seen.asked, [["browser_auth", "tok"]]);
  assert.equal(seen.went.length, 1);
  assert.match(seen.went[0][1], /#\/dms\/editor\?draft=abc&editor=booking$/);
});

test("the account pages go the same way", async () => {
  const seen = await open(BACK.replace("draft=abc", "action=portal"), { init: never, isLoggedIn: () => true, getIDToken: () => "tok" }, 5);
  assert.deepEqual(seen.asked, [["authenticate", "tok"]]);
  assert.match(seen.went[0][1], /#\/dms\/account\?action=portal$/);
});

test("no identity and init never settles: it says so instead of spinning", async () => {
  const seen = await open(BACK, { init: never, isLoggedIn: () => { throw new Error("not ready"); }, getIDToken: () => "" }, 31);
  assert.deepEqual(seen.asked, []);
  assert.equal(seen.elements.spin.hidden, true);
  assert.equal(seen.elements.msg.textContent, "dms.edit.lineSignIn");
});

test("opened from a card inside LINE: a remembered identity is not used before init is done", async () => {
  let done;
  const seen = await open("?draft=abc", { init: () => new Promise((r) => { done = r; }), isLoggedIn: () => true, getIDToken: () => "old" }, 10, "https://liff.line.me/1-a?draft=abc");
  assert.ok(done);
  assert.deepEqual(seen.asked, []);
});

test("init settles: unchanged, and signed out goes to LINE's sign-in", async () => {
  const inLine = await open("?draft=abc", { init: async () => {}, isLoggedIn: () => true, getIDToken: () => "tok" }, 1);
  assert.deepEqual(inLine.asked, [["browser_auth", "tok"]]);
  assert.equal(inLine.went.length, 1);
  const out = await open("?draft=abc", { init: async () => {}, isLoggedIn: () => false, getIDToken: () => "" }, 1);
  assert.deepEqual(out.calls.at(-1), ["login"]);
  assert.deepEqual(out.asked, []);
});
