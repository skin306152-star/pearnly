// 物料没定的行（服务端 pick_item，D-271）：物料栏空着、必须选，票面品名留在行上；选了物料也不改掉票面品名。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

const base = 'apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/';

function load(values, rows) {
  const handlers = {}, props = {};
  let shown = '';
  const chain = () => new Proxy(function () {}, {get: (_t, key) => (key === Symbol.toPrimitive ? () => '' : key === '0' ? {isConnected: true} : chain()), apply: () => chain()});
  const $input = {val: () => shown, is: () => true, trigger() {}, on(names, handler) { names.split(' ').forEach(name => { handlers[name.split('.')[0]] = handler; }); return $input; }};
  const control = {$input, $wrapper: [{isConnected: true}], input_area: {}, awesomplete: {evaluate() {}, close() {}}, input: {addEventListener() {}},
    set_data() {}, set_value: async value => { shown = value; }};
  const form = {fields_dict: {entry_choice: control, code: {}, barcode: {}}, get_value: key => values[key], set_df_property: (_name, key, value) => { props[key] = value; },
    set_value: async (key, value) => { values[key] = value; }, set_values: async more => { Object.assign(values, more); }};
  const calls = [];
  const p = {scan_doctypes: [], link_can_create: () => false, watch_master_control() {}, call: async (_method, args) => { calls.push(args); return rows; }};
  vm.runInNewContext(fs.readFileSync(base + 'entry-choice.js', 'utf8'), {frappe: {pearnly: p, utils: {debounce: call => call, icon: () => ''}}, __: text => text, $: chain(), document: {}, globalThis: {}});
  const choice = p.bind_entry_choice(form, {kind: 'product', context: 'purchase', reference: 'product', title: 'description', editable: true,
    on_select: async row => { values.description = row.product_name; }, on_clear: async () => {}});
  return {choice, values, props, calls, handlers, control, type: text => { shown = text; }, shown: () => shown};
}

test('an open line shows an empty, required item and keeps the printed name', async () => {
  const row = {name: 'PRD-2', product_name: 'Eraser', code: 'P-2'};
  const at = load({description: 'Nut', product: 'PRD-2', code: 'P-2', barcode: '885'}, [row]);
  await at.choice.show();
  assert.equal(at.shown(), 'Nut');
  await at.choice.ask();
  await at.choice.sync();
  assert.deepEqual([at.shown(), at.props.reqd, at.values.product, at.values.description], ['', 1, '', 'Nut']);
  assert.deepEqual([at.values.code, at.values.barcode], ['', '']);  // 原来那件的：留着的话手打原名提交又按它认回去
  await at.handlers.focus();
  assert.equal(at.calls.at(-1).txt, 'Nut');  // 下拉按票面品名列
  at.type('Eraser · P-2 · PRD-2');
  await at.choice.sync();
  assert.deepEqual([at.values.product, at.values.description, at.shown()], ['PRD-2', 'Nut', 'Eraser']);
});

test('typing the printed name again hands in no code of the item that was there', async () => {
  const at = load({description: 'Nut', product: 'PRD-2', code: 'P-2', barcode: '885'}, []);
  await at.choice.show();
  await at.choice.ask();
  at.type('Nut');
  await at.choice.sync();
  assert.deepEqual([at.values.product, at.values.description, at.values.code, at.values.barcode], ['', 'Nut', '', '']);
});

test('a line read from a ticket keeps the code printed on it', async () => {
  const at = load({description: 'Nut', product: '', code: 'PRINTED'}, []);
  await at.choice.show();
  await at.choice.ask();
  assert.equal(at.values.code, 'PRINTED');
});

test('a record-only line may go without an item', async () => {
  const at = load({description: 'Nut', product: 'PRD-2', code: 'P-2'}, []);
  await at.choice.show();
  await at.choice.ask({optional: true});
  await at.choice.sync();
  assert.deepEqual([at.shown(), at.props.reqd, at.values.product, at.values.description, at.values.code], ['Nut', undefined, '', 'Nut', '']);
});

test('any other line is as before: the name follows the item picked', async () => {
  const row = {name: 'PRD-2', product_name: 'Eraser', code: 'P-2'};
  const at = load({description: 'Nut', product: ''}, [row]);
  await at.choice.show();
  await at.handlers.focus();
  at.type('Eraser · P-2 · PRD-2');
  await at.choice.sync();
  assert.deepEqual([at.props.reqd, at.values.product, at.values.description], [undefined, 'PRD-2', 'Eraser']);
});

test('both forms ask on a line the server left open', () => {
  for (const [name, stock] of [['purchase', 'stock_in'], ['sales', 'stock_out']]) {
    const form = fs.readFileSync(`${base}${name}-form.js`, 'utf8');
    assert.ok(form.includes(`if (editable && values.pick_item && values.description) {line.asked = 1; await line.choice.ask({optional: !Number(line.form.get_value("${stock}"))});}`));
    assert.ok(form.includes('lines.push(line.asked && row.product ? {...row, item_chosen: 1} : row);'));
    assert.match(fs.readFileSync(`${base}${name}-fields.js`, 'utf8'), /u\.line_keys = [^;]*"item_chosen"\];/);
  }
});
