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
