// 后台导出的提示（pearnly_core/public/desk/product.js 的 `p.export_file`）：分段做的跟着真实张数走、勤问；报不出张数的照旧只说正在准备、不勤问。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync('apps/pearnly_core/pearnly_core/public/desk/product.js', 'utf8');
const from = source.indexOf('const EXPORT_API ='), to = source.indexOf('// ── 导入：大表在后台进');
assert.ok(from > 0 && to > from);

async function run(states) {
  const seen = {texts: [], waits: [], removed: 0, downloads: 0};
  const p = {escape: text => text, number: value => Number(value).toLocaleString('en-US'), success() {},
    call: async () => { const next = states.shift(); if (next instanceof Error) throw next; return next; }};
  const element = () => ({click() { seen.downloads += 1; }, remove() {}});
  await vm.runInNewContext(`(async () => {${source.slice(from, to)}; await p.export_file('m');})()`, {
    p, URLSearchParams, FormData, Blob, URL, navigator: {userAgent: ''}, window: {}, globalThis: {}, __: text => text, clearTimeout() {},
    setTimeout: (go, wait) => { seen.waits.push(wait); queueMicrotask(go); return 1; },
    document: {createElement: element, body: {appendChild() {}}},
    fetch: async () => ({ok: true, status: 200, headers: {get: () => 'application/json'}, json: async () => ({message: {export_job: 'J'}})}),
    frappe: {csrf_token: '', boot: {}, realtime: {socket: {connected: true}, on() {}, off() {}},
      show_alert: () => ({find: () => ({text: value => seen.texts.push(value)}), remove: () => { seen.removed += 1; }})}});
  return seen;
}

test('a job done in parts shows how many are really done, and is asked often', async () => {
  const seen = await run([{status: 'queued', done: 0, total: 0}, {status: 'running', done: 8, total: 1200}, {status: 'running', done: 1016, total: 1200}, {status: 'done'}]);
  assert.deepEqual(seen.texts, ['Preparing the file 8 / 1,200', 'Preparing the file 1,016 / 1,200']);
  assert.deepEqual([seen.waits.slice(0, 3), seen.removed, seen.downloads], [[2000, 2000, 2000], 1, 1]);
});

test('a job that cannot tell how far it is keeps the plain notice and is asked as before', async () => {
  const seen = await run([{status: 'running'}, {status: 'done'}]);
  assert.deepEqual([seen.texts, seen.waits[0], seen.downloads], [[], 20000, 1]);
});

test('while the server is not answering it is asked as before, then often again', async () => {
  const seen = await run([{status: 'running', done: 1, total: 9}, new Error('502'), {status: 'running', done: 2, total: 9}, {status: 'done'}]);
  assert.deepEqual([seen.waits.slice(0, 3), seen.downloads], [[2000, 20000, 2000], 1]);
});
