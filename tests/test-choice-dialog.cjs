// 要人选的题的网页弹窗共用排法（pearnly_core/public/desk/choice-dialog.js，Cowork 与 ERP 同一份，提问重做 12-17）：
// 标题 = 描述句 / 几种时「这张票有 N 项」、按描述句分节（同税号几个对方档那一节排最前）、ERP 叫物料、没有原件不放按钮。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

// 替身里跑出来的数组属于另一个 realm：按 JSON 比
const same = (actual, expected) => assert.equal(JSON.stringify(actual), JSON.stringify(expected));

const source = fs.readFileSync('apps/pearnly_core/pearnly_core/public/desk/choice-dialog.js', 'utf8');

function load() {
  const p = {};
  const __ = (text, args) => (args ? `${text}(${args.join(',')})` : text);
  vm.runInNewContext(source, {frappe: {pearnly: p}, __, window: {open() {}}, format_number: value => Number(value).toFixed(2)});
  return p.choice_dialog;
}

const doc = {number: 'IV-1', party: 'Shop', direction: 'sales', original: '/o/1'};
const item = {kind: 'item', subject: 's|i', label: 'Ice', context: {doc, line: {qty: '16', price: '11'}, ask: 'item', scope: 'party',
  why: 'choice.why.item'}};
const party = {kind: 'party', subject: 's|p', record_subject: 's|p|IV-1', label: 'Shop',
  context: {doc, ask: 'customer', scope: 'batch', why: 'choice.why.customer_several'}};
const old = {kind: 'payment', subject: 's|pay', label: 'Shop'};

test('one description is the title; several get a count title and one section each, the several-records one first', () => {
  const dialog = load();
  assert.equal(dialog.title([item], 'Express'), 'choice.why.item');
  assert.equal(dialog.title([old], 'Express'), 'Express');
  assert.equal(dialog.title([item, party], 'Express'), 'choice.manyTitle(2)');
  const fields = dialog.fields([item, party], (row, index) => ({fieldname: `c${index}`}));
  same(fields.map(row => row.fieldname || `${row.fieldtype}:${row.label || ''}`),
    ['ticket_no', 'Column Break:', 'ticket_party', 'Section Break:', 'Section Break:choice.why.customer_several', 'c1',
      'Section Break:choice.why.item', 'c0']);
});

test('a question without a description joins the section before it instead of an empty heading', () => {
  const fields = load().fields([item, old], (row, index) => ({fieldname: `c${index}`}));
  same(fields.filter(row => row.fieldtype === 'Section Break').map(row => row.label || ''), ['', 'choice.why.item']);
});

test('the question name carries what, which line and how long; ERP calls the item a material', () => {
  const dialog = load();
  assert.equal(dialog.label(item), 'choice.ask.item · Ice · 16 × 11.00 · choice.scope.customer');
  assert.equal(dialog.label(item, {erp: true}), 'choice.ask.erp_item · Ice · 16 × 11.00 · choice.scope.customer');
  assert.equal(dialog.label(party), 'choice.ask.customer · choice.scope.batch');  // 对方名已在顶部
  assert.equal(dialog.label(old), '');
});

test('the original is a secondary action only when there is an address', () => {
  const dialog = load();
  const made = [];
  const fake = {set_secondary_action_label: label => made.push(label), set_secondary_action: () => made.push('action')};
  dialog.original(fake, [old]);
  same(made, []);
  dialog.original(fake, [item]);
  same(made, ['intake.nav.original', 'action']);
  dialog.original(fake, [old], '/files/x.jpg');
  assert.equal(made.length, 4);
});

test('the unit of a new item follows its item question and stands only when New is picked', () => {
  const dialog = load();
  const goods = {kind: 'item', subject: 's1', label: 'Box', context: {why: 'choice.why.item'}};
  const cash = {kind: 'payment', subject: 'p', context: {why: 'choice.why.payment'}};
  const unit = {kind: 'unit', subject: 's1', label: 'Box', when: {kind: 'item', subject: 's1', value: '__new__'}, context: {why: 'choice.why.unit'}};
  const needed = [goods, cash, unit];
  const order = dialog.fields(needed, one => ({fieldname: one.kind})).map(field => field.fieldname).filter(Boolean);
  same(order, ['item', 'unit', 'payment']);
  const shown = 'eval:doc.c0 === "__new__"';
  same(dialog.when(needed, unit, at => `c${at}`), {reqd: 0, depends_on: shown, mandatory_depends_on: shown});
  same(dialog.when(needed, goods, at => `c${at}`), {});
  assert.equal(dialog.applies(needed, unit, () => 'ICE01'), false);
  assert.equal(dialog.applies(needed, unit, () => '__new__'), true);
  same(dialog.when([unit], unit, at => `c${at}`), {});  // 物料早已定成新建：单独一题，照常必填
});
