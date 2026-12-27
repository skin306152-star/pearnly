// 导出弹窗的共用外壳（pearnly_core/public/desk/export-dialog.js，用户 12-27）：只交弹窗里填了的几格、同一个词的几个码一起交、
// 一条都没有留在弹窗里说、服务端收下才关、等后台做的时候弹窗不占着。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync('apps/pearnly_core/pearnly_core/public/desk/export-dialog.js', 'utf8');
const plain = value => JSON.parse(JSON.stringify(value));

function load(answer) {
  const seen = {calls: [], alerts: [], hidden: 0, messages: [], loaded: []};
  const p = {
    escape: text => text,
    dialog: (title, fields, label, action) => Object.assign(seen, {title, fields, label, action}) && {
      clear_alert() {}, set_alert: text => seen.alerts.push(text), hide: () => { seen.hidden += 1; }},
    export_file: (method, args, options) => { seen.calls.push([method, plain(args)]); return answer(options); },
  };
  const frappe = {pearnly: p, msgprint: row => seen.messages.push(row.message),
    model: {with_doctype: async name => { seen.loaded.push(name); }},
    meta: {get_docfield: () => ({options: '\nqueued\nwriting\nfailed'})}};
  vm.runInNewContext(source, {frappe, __: text => text, globalThis: {}});
  return {p, seen};
}
const words = {queued: 'Entering', writing: 'Entering', failed: 'Failed'};
const open = (p, extra = {}) => p.export_dialog({title: 'Export', doctype: 'Doc', method: 'm', ...extra, fields: () => [
  {fieldtype: 'Section Break'}, {fieldname: 'date_from'}, p.export_dialog.select('Doc', 'status', 'Status', code => words[code]),
  p.export_dialog.link('ERP Supplier', 'supplier', 'Supplier')]});

test('codes that read the same are one option and are sent together; untouched boxes are not sent', async () => {
  const {p, seen} = load(async options => { options.accepted(); return {status: 'done'}; });
  await open(p);
  assert.deepEqual(seen.loaded, ['Doc']);
  assert.deepEqual(plain(seen.fields[2].options), [{value: 'all', label: 'All'}, {value: 'queued', label: 'Entering'}, {value: 'failed', label: 'Failed'}]);
  assert.equal(seen.fields[2].default, 'all');
  await seen.action({date_from: '2026-12-01', status: 'queued', supplier: ''});
  await seen.action({date_from: '', status: 'all', supplier: 'S1'});
  await seen.action({status: 'failed'});
  assert.deepEqual(seen.calls.map(call => call[1].params), [{date_from: '2026-12-01', status: ['queued', 'writing']}, {supplier: 'S1'}, {status: 'failed'}]);
  assert.equal(seen.hidden, 3);
});

test('a required box keeps a value that happens to be called all', async () => {
  const {p, seen} = load(async () => ({status: 'empty'}));
  await p.export_dialog({title: 'Export', method: 'm', args: params => ({name: 'N', ...params}), fields: () => [{fieldname: 'report', reqd: 1}]});
  await seen.action({report: 'all'});
  assert.deepEqual(seen.calls, [['m', {name: 'N', report: 'all'}]]);
});

test('the first option of a page\'s own list is All and shows its text instead of a blank box', async () => {
  const {p, seen} = load(async () => ({status: 'empty'}));
  await p.export_dialog({title: 'Export', method: 'm', fields: () => [p.export_dialog.choice('due', 'Due', [{value: '', label: 'Any'}, {value: 'soon', label: 'Soon'}])]});
  assert.deepEqual([seen.fields[0].default, plain(seen.fields[0].options[0])], ['all', {value: 'all', label: 'Any'}]);
  await seen.action({due: 'all'});
  await seen.action({due: 'soon'});
  assert.deepEqual(seen.calls.map(call => call[1].params), [{}, {due: 'soon'}]);
});

test('nothing found is said in the dialog, which stays open', async () => {
  const {p, seen} = load(async () => ({status: 'empty'}));
  await open(p);
  await seen.action({});
  assert.deepEqual([seen.alerts, seen.hidden], [['Nothing to show'], 0]);
});

test('the dialog closes once the server has taken the job, not when the file is ready', async () => {
  const {p, seen} = load(options => { options.accepted(); return new Promise(() => {}); });  // 后台一直没做完
  await open(p);
  await seen.action({});
  assert.equal(seen.hidden, 1);
});

test('a lost connection leaves the dialog open and says so', async () => {
  const {p, seen} = load(async () => { throw new Error('offline'); });
  await open(p);
  await seen.action({});
  assert.deepEqual([seen.hidden, seen.messages], [0, ['intake.error.poll_unreachable']]);
});
