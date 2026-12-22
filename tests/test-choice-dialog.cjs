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

test('a question waiting for another one shows, and is collected, only once that one is answered so', () => {
  const dialog = load();
  const account = {kind: 'account', subject: 's|i', label: 'Ice', context: {doc, ask: 'account', scope: 'party', why: 'choice.why.account_line'},
    when: {kind: 'item', subject: 's|i', value: '__expense__'}};
  const needed = [item, account], name = at => `c${at}`;
  const when = 'eval:doc.c0 === "__expense__"';
  same(dialog.depends(needed, account, name), {reqd: 0, depends_on: when, mandatory_depends_on: when});
  same(dialog.depends(needed, item, name), {});
  same(dialog.depends([account], account, name), {});  // 等的那题不在这一轮：照常问
  assert.equal(dialog.title(needed, 'Express'), 'choice.why.item');  // 没轮到的不算进项数
  const asked = value => needed.map(row => dialog.asked(needed, row, at => [value, 'left over'][at]));
  same(asked('__new__'), [true, false]);
  same(asked('__expense__'), [true, true]);
  // 整单一题等全部物料题（12-22）：都答完、有一题记费用才出；没有 value 的都答完就出
  const second = {...item, subject: 's|j'}, whole = {...account, when: {kind: 'item', subjects: ['s|i', 's|j'], value: '__expense__'}};
  const three = [item, second, whole];
  assert.equal(dialog.depends(three, whole, name).depends_on,
    'eval:doc.c0 && doc.c1 && (doc.c0 === "__expense__" || doc.c1 === "__expense__")');
  const shown = (...values) => dialog.asked(three, whole, at => values[at]);
  same([shown('__expense__', ''), shown('__new__', '__expense__'), shown('__new__', 'P-1')], [false, true, false]);
  const any = {...whole, when: {kind: 'item', subjects: ['s|i', 's|j']}};
  assert.equal(dialog.depends([item, second, any], any, name).depends_on, 'eval:doc.c0 && doc.c1');
  same([['x', ''], ['x', 'y']].map(values => dialog.asked([item, second, any], any, at => values[at])), [false, true]);
  assert.equal(dialog.depends([second, any], any, name).depends_on, 'eval:doc.c0');
  // 节也跟着出：全是没轮到的题的那一节挂同样的条件，有直接问的题的节不挂
  const fields = dialog.fields(needed, (row, index) => [{fieldname: name(index), ...dialog.depends(needed, row, name)}]);
  same(fields.filter(row => row.fieldtype === 'Section Break' && row.label).map(row => [row.label, row.depends_on || '']),
    [['choice.why.item', ''], ['choice.why.account_line', 'eval:(doc.c0 === "__expense__")']]);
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
