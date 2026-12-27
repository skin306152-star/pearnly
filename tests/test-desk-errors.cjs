// 页面 JS 报错回传（public/desk/errors.js）：报错与脚本自己的 Promise 拒绝都发给服务端；同一条只发一次、每页最多 10 条；
// 资源加载失败和 frappe.call 的失败（框架已提示、服务端已记）不发。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('apps/pearnly_core/pearnly_core/public/desk/errors.js', 'utf8');
const listeners = {}, posts = [];
const window = { addEventListener: (name, fn) => { listeners[name] = fn; } };
vm.runInNewContext(source, { window, Error, location: { pathname: '/desk/pearnly-stock-count/STC-1' },
  frappe: { csrf_token: 'tok' },
  fetch: (url, options) => { posts.push({ url, options, body: JSON.parse(options.body) }); return Promise.resolve(); } });
window.frappe = { csrf_token: 'tok' };
listeners.error({ message: 'p.scan is not a function', filename: '/assets/pearnly_core/desk/scan.js', lineno: 9, colno: 2,
  error: { stack: 'TypeError: p.scan is not a function' } });
listeners.error({ message: 'p.scan is not a function', filename: '/assets/pearnly_core/desk/scan.js', lineno: 9, colno: 2 });
listeners.error({});  // 图片等资源加载失败
listeners.unhandledrejection({ reason: { exc_type: 'ValidationError', exc: '[]', message: 'x' } });
listeners.unhandledrejection({ reason: 'Filter missing' });  // 框架的字符串拒绝（报表缺筛选）
listeners.unhandledrejection({ reason: new Error('decode failed') });
assert.equal(posts.length, 2);
assert.equal(posts[0].url, '/api/method/pearnly_core.desk.client_errors.report');
assert.equal(posts[0].options.headers['X-Frappe-CSRF-Token'], 'tok');
assert.deepEqual([posts[0].body.kind, posts[0].body.line, posts[0].body.route], ['error', 9, '/desk/pearnly-stock-count/STC-1']);
assert.equal(posts[1].body.kind, 'rejection');
for (let n = 0; n < 20; n++) listeners.error({ message: `boom ${n}`, filename: 'a.js', lineno: n });
assert.equal(posts.length, 10);
// 前端单页：Vue / React 接住的报错经 window.pearnlyReportError 交过来；CSRF 取单页自己放的 window.csrf_token
const spaPosts = [], spaWindow = { addEventListener() {}, csrf_token: 'spa' };
vm.runInNewContext(source, { window: spaWindow, Error, location: { pathname: '/pearnly-app/dms/editor' },
  fetch: (url, options) => { spaPosts.push({ options, body: JSON.parse(options.body) }); return Promise.resolve(); } });
spaWindow.pearnlyReportError('not an error', 'vue');
spaWindow.pearnlyReportError(new Error('render failed'), 'react');
assert.equal(spaPosts.length, 1);
assert.equal(spaPosts[0].options.headers['X-Frappe-CSRF-Token'], 'spa');
assert.deepEqual([spaPosts[0].body.kind, spaPosts[0].body.message, spaPosts[0].body.route], ['react', 'render failed', '/pearnly-app/dms/editor']);
// 地址里的参数（票据、签名）不离开页面：来源页只给站点，文件与堆栈里的参数去掉
const barePosts = [], bareOn = {};
vm.runInNewContext(source, { window: { addEventListener: (name, fn) => { bareOn[name] = fn; } }, Error, location: { pathname: '/liff/dms-booking' },
  fetch: (url, options) => { barePosts.push(options); return Promise.resolve({ status: 200 }); } });
bareOn.error({ message: 'boom', filename: 'https://x.test/liff/dms-booking?ticket=SECRET', lineno: 3, error: { stack: 'Error: boom\n at f (https://x.test/liff/dms-booking?ticket=SECRET#a:3:1)\n at g (https://x.test/a.js?v=ab12cd:1:2)\n    at https://x.test/b.js?v=9f:526:14' } });
assert.equal(barePosts[0].referrerPolicy, 'origin');
assert.ok(!barePosts[0].body.includes('SECRET') && !barePosts[0].body.includes('ab12cd'));
assert.equal(JSON.parse(barePosts[0].body).stack, 'Error: boom\n at f (https://x.test/liff/dms-booking:3:1)\n at g (https://x.test/a.js:1:2)\n    at https://x.test/b.js:526:14');  // 行号还在
// 同一页挂了两次（网页壳挂一份、壳里装的前端包又带一份）：只有先到的那份管事，同一条不发两遍（D-179）
const twicePosts = [], twiceOn = [], twice = { addEventListener: (name, fn) => { if (name === 'error') twiceOn.push(fn); } };
const twiceContext = vm.createContext({ window: twice, Error, location: { pathname: '/pearnly-app' },
  fetch: (url, options) => { twicePosts.push(options.body); return Promise.resolve({ status: 200 }); } });
for (let n = 0; n < 2; n++) vm.runInContext(source, twiceContext);
for (const fn of twiceOn) fn({ message: 'once', filename: 'a.js', lineno: 1 });
assert.equal(twicePosts.length, 1);
// 页面正在离开（换页、关标签）时被打断的 fetch（TypeError: Failed to fetch / Load failed / NetworkError）不回传；
// 离开前的同一类照常回传，离开后别的报错也照常回传；离开被取消（beforeunload 后 3 秒页面还在）、从往返缓存回来后恢复（12-18）
const leavePosts = [], leaveOn = {}, leaveTimers = [], leaveWindow = { addEventListener: (name, fn) => { leaveOn[name] = fn; }, csrf_token: 't' };
vm.runInNewContext(source, { window: leaveWindow, Error, location: { pathname: '/assistant' },
  setTimeout: fn => { leaveTimers.push(fn); return leaveTimers.length; }, clearTimeout: () => {},
  fetch: (url, options) => { leavePosts.push(JSON.parse(options.body)); return Promise.resolve({ status: 200 }); } });
const lost = (message) => new TypeError(message);
const sentMessages = () => leavePosts.map(b => b.message);
leaveWindow.pearnlyCaught(lost('Failed to fetch'), 'tool-labels');                  // 还没离开：真错误，照报
assert.deepEqual(sentMessages(), ['Failed to fetch']);
leaveOn.pagehide({ type: 'pagehide', persisted: false });
leaveWindow.pearnlyCaught(lost('Load failed'), 'tool-labels');                       // 离开后 Safari 的说法：不报
leaveWindow.pearnlyCaught(lost('NetworkError when attempting to fetch resource.'), 'x'); // Firefox：不报
leaveOn.unhandledrejection({ reason: lost('Failed to fetch.') });                     // 没接住的同一类：不报
leaveWindow.pearnlyCaught(lost('p.scan is not a function'), 'scan');                 // 离开后别的 TypeError：照报
leaveWindow.pearnlyCaught(new Error('Failed to fetch the catalog'), 'not-a-typeerror');          // 不是 TypeError：照报
assert.deepEqual(sentMessages(), ['Failed to fetch', 'p.scan is not a function', 'Failed to fetch the catalog']);
leaveOn.pageshow({ persisted: true });                                               // 从往返缓存回来：恢复
leaveWindow.pearnlyCaught(lost('Load failed'), 'tool-labels');
assert.equal(sentMessages().at(-1), 'Load failed');
leaveOn.beforeunload({ type: 'beforeunload' });
leaveWindow.pearnlyCaught(lost('NetworkError when attempting to fetch resource.'), 'x');
assert.equal(leavePosts.length, 4, 'leaving: not sent');
leaveTimers.at(-1)();                                                                // 3 秒后页面还在：离开被取消，恢复
leaveWindow.pearnlyCaught(lost('NetworkError when attempting to fetch resource.'), 'x');
assert.equal(sentMessages().at(-1), 'NetworkError when attempting to fetch resource.');
// Desk 启动脚本没下载到（12-21：断网一下，整页全白、连环报错）：自动重新载入最多两次，连环报错不回传，只回传一条真原因；
// 单页（没有 window.app）、正在离开的页面、页面已经画好之后不动
const desk = (store, { drop = [], lost = false, app = true, storage = true } = {}) => {
  const on = {}, sent = [], reloads = [];
  const form = { Form: 1, Control: 1 }, views = { BaseList: 1, ReportView: 1 };
  const frappe = { csrf_token: 't', boot: { pearnly_messages: { lang: 'th', v: '1' } }, provide: () => {}, views, ui: { form } };
  const win = { app, frappe, jQuery: 1, addEventListener: (name, fn) => { (on[name] ||= []).push(fn); } };
  if (drop.includes('libs')) delete win.jQuery;
  if (drop.includes('desk')) delete frappe.provide;
  if (drop.includes('list')) delete views.BaseList;
  if (drop.includes('form')) delete form.Form;
  if (drop.includes('controls')) delete form.Control;
  if (drop.includes('report')) delete views.ReportView;
  const document = { readyState: 'loading', addEventListener: (name, fn) => { (on[name] ||= []).push(fn); },
    scripts: drop.includes('messages') ? [] : [{ src: 'https://x/api/method/pearnly_core.desk.boot_messages.messages?lang=th', dataset: lost ? { lost: '1' } : {} }] };
  vm.runInNewContext(source, { window: win, frappe, document, Error, URL, clearTimeout: () => {},
    location: { pathname: '/desk/pearnly-home', reload: () => reloads.push('now') }, setTimeout: (fn, ms) => { reloads.push(ms); return 1; },
    sessionStorage: storage ? { getItem: key => store[key] ?? null, setItem: (key, value) => { store[key] = value; }, removeItem: key => { delete store[key]; } }
      : { getItem() { throw new Error('storage is off'); } },
    fetch: (url, options) => { sent.push(JSON.parse(options.body).message); return Promise.resolve({ status: 200 }); } });
  const fire = (name, event) => (on[name] || []).forEach(fn => fn(event));
  return { fire, sent, reloads, document };
};
const cascade = { message: '$ is not defined', filename: '/assets/pearnly_erp_portal/desk/company-menu.js', lineno: 23 };
const tab = {};
let page = desk(tab, { drop: ['libs', 'desk'] });
page.fire('error', cascade);
assert.deepEqual([page.reloads, page.sent], [[0], []], 'first loss: reload at once, the cascade is not reported');
page = desk(tab, { drop: ['desk'] });
assert.deepEqual([page.reloads, page.sent], [[3000], []], 'second loss: reload after 3 seconds');
page = desk(tab, { drop: ['desk'] });
page.fire('error', cascade);
assert.deepEqual([page.reloads, page.sent], [[], ['Startup scripts did not load or run, still missing: desk.bundle']], 'third loss: stop, one report');
page.fire('DOMContentLoaded');
page.fire('error', { ...cascade, message: 'a real error later' });
assert.equal(page.sent.at(-1), 'a real error later', 'once loading is over real errors are sent again');
assert.deepEqual(desk(tab, { drop: ['desk'] }).reloads, [], 'a script that never arrives does not reload every visit');
page = desk(tab);
page.fire('DOMContentLoaded');
assert.deepEqual([page.reloads, tab], [[], {}], 'a healthy page clears the count');
for (const drop of ['list', 'form', 'controls', 'report', 'messages']) assert.deepEqual(desk({}, { drop: [drop] }).reloads, [0], drop);
assert.deepEqual(desk({}, { lost: true }).reloads, [0], 'the translation table did not arrive');
const own = {};
page = desk(own);
assert.deepEqual(page.reloads, []);
page.fire('error', { target: { tagName: 'IMG', src: 'https://x/assets/a.png' } });
page.fire('error', { target: { tagName: 'SCRIPT', src: 'https://cdn.example/x.js' } });
assert.deepEqual(page.reloads, [], 'images and other sites are not startup scripts');
page.fire('error', { target: { tagName: 'SCRIPT', src: 'https://x/assets/pearnly_core/desk/product.js?v=1' } });
page.fire('DOMContentLoaded');
assert.deepEqual([page.reloads, page.sent], [[0], []]);
page = desk(own);
page.fire('DOMContentLoaded');
assert.deepEqual(page.sent, ['Startup scripts did not load or run, recovered after 1 reload(s): /assets/pearnly_core/desk/product.js']);
assert.deepEqual(own, {});
page.document.readyState = 'complete';
page.fire('error', { target: { tagName: 'SCRIPT', src: 'https://x/assets/late.js' } });
assert.deepEqual(page.reloads, [], 'after the page is drawn nothing reloads by itself');
page = desk({});
page.fire('pagehide', { type: 'pagehide' });
page.fire('error', { target: { tagName: 'SCRIPT', src: 'https://x/assets/pearnly_core/desk/list.js' } });
assert.deepEqual(page.reloads, [], 'leaving the page aborts its scripts');
assert.deepEqual(desk({}, { drop: ['libs'], app: false }).reloads, [], 'single pages have no Desk scripts');
assert.deepEqual(desk({}, { drop: ['libs'], storage: false }).reloads, [], 'no storage to count in: never loop');
// 登录会话、页面还没拿到令牌：服务端 CSRF 拒绝（400）→ 留着，页面拿到令牌后补发一次
const retryPosts = [], timers = [], retryWindow = { addEventListener() {} };
vm.runInNewContext(source, { window: retryWindow, Error, location: { pathname: '/stocktake' },
  setInterval: fn => { timers.push(fn); return timers.length; }, clearInterval: () => { timers.length = 0; },
  fetch: (url, options) => { retryPosts.push(options.headers['X-Frappe-CSRF-Token']);
    return Promise.resolve({ status: options.headers['X-Frappe-CSRF-Token'] ? 200 : 400 }); } });
retryWindow.pearnlyReportError(new Error('scan failed'), 'error');
setImmediate(() => {
  assert.deepEqual(retryPosts, ['']);
  assert.equal(timers.length, 1);
  timers[0]();
  assert.deepEqual(retryPosts, [''], 'no token yet: keep waiting');
  retryWindow.csrf_token = 'page-token';
  timers[0]();
  assert.deepEqual(retryPosts, ['', 'page-token']);
  assert.equal(timers.length, 0);
  console.log('desk errors: ok');
});
