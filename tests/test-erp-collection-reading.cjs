// ERP 网页新建收款：选客户后电脑还在读这位客户的发票（服务端 refresh = reading）要接着取到读好为止，有上限；在下拉里点回
// 同一位客户要重取（12-14 线上实测 C：原来只取一次、一直空着；原生 Autocomplete 值没变不报 change，`listed` 判重也挡住）。
// 跑真实的 collection-new.js，框架换成离线替身，不连站点；计时器换成立即执行。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const desk = path.join(__dirname, '../apps/pearnly_erp_portal/pearnly_erp_portal/public/desk');
const API = 'pearnly_erp_portal.collection.api.';
const tick = () => new Promise(resolve => setImmediate(resolve));
const settle = async (n = 30) => { for (let i = 0; i < n; i++) await tick(); };

function boot(answers) {
  const calls = [];
  const delays = [];
  let dialog = null;
  class Control {
    constructor(df, owner) {
      this.df = df; this.owner = owner; this.value = df.default ?? '';
      const handlers = {};
      this.$input = {on: (name, fn) => { (handlers[name] ??= []).push(fn); }, fire: name => (handlers[name] || []).forEach(fn => fn())};
      if (df.fieldtype === 'Table') {
        this.grid = {refresh() {}, get_data: () => df.data, get_selected_children: () => (df.data || []).filter(row => row.__checked),
          wrapper: {on() {}}};
      }
      this.$wrapper = {toggle() {}, remove() {}};
    }
  }
  class Dialog {
    constructor(options) {
      this.options = options; this.display = false; this.fields_dict = {};
      for (const df of options.fields) if (df.fieldname) this.fields_dict[df.fieldname] = new Control(df, this);
      const events = {}, node = {};
      this.$wrapper = {0: node, addClass() {}, on(name, fn) { (events[name] ??= []).push(fn); return this; }};
      this.fire = name => (events[name] || []).forEach(fn => fn({target: node}));
      dialog = this;
    }
    // 同原生：淡入完（shown）`display` 才为真；`slow` 时一直不完，看还没完就回来的发票会不会被丢掉
    show() { if (!Dialog.slow) this.display = true; }
    hide() { this.display = false; this.fire('hide.bs.modal'); this.fire('hidden.bs.modal'); }
    async set_values(values) { for (const [name, value] of Object.entries(values)) this.set_value(name, value); }
    get_value(name) { return this.fields_dict[name].value; }
    // 同原生：值没变不报 change（base_control.validate_and_set_in_model）
    set_value(name, value) {
      const control = this.fields_dict[name];
      if (control.value === value) return;
      control.value = value;
      control.df.change?.();
    }
    set_df_property(name, key, value) { this.fields_dict[name].df[key] = value; }
    disable_primary_action() {} enable_primary_action() {}
    // 在下拉里点一位客户（同原生顺序）：awesomplete-selectcomplete 先同步触发 change，值变了 df.change 在微任务里才跑，再轮到页面挂的处理
    pick(name, value) {
      const control = this.fields_dict[name];
      const changed = control.value !== value;
      control.value = value;
      if (changed) queueMicrotask(() => control.df.change?.());
      control.$input.fire('awesomplete-selectcomplete');
    }
  }
  const p = {
    call: async (method, args) => {
      calls.push({method, args});
      if (method === API + 'api_collection_new_options') return args?.company ? {methods: {cash: true}} : {companies: [{value: 'CO-1', label: 'A'}]};
      if (method === API + 'api_collection_open_invoices') return answers.shift() ?? {items: [], refresh: 'ready'};
      return {};
    },
  };
  const frappe = {
    pearnly: p, boot: {pearnly_company: 'CO-1'}, is_mobile: () => false,
    ui: {Dialog, form: {make_control: ({df}) => new Control(df)}},
    dom: {freeze() {}, unfreeze() {}}, datetime: {get_today: () => '2026-12-14', str_to_obj: v => v},
    utils: {play_sound() {}}, show_alert() {},
  };
  const window = {pearnlyReported: () => error => { throw error; }};
  const context = {frappe, window, __: text => text, console, crypto: globalThis.crypto, Promise,
    setTimeout: (fn, ms) => { delays.push(ms || 0); setImmediate(fn); return 0; }};
  vm.runInNewContext(fs.readFileSync(path.join(desk, 'collection-new.js'), 'utf8'), context);
  const reads = () => calls.filter(row => row.method === API + 'api_collection_open_invoices');
  return {p, reads, delays, dialog: () => dialog, slow: () => { Dialog.slow = true; }};
}

const ROW = {docnum: 'IV0000051', doc_date: '2026-12-14', available: '160.50'};

test('读取中接着取，读好后列出发票并停下', async () => {
  const {p, reads, delays, dialog} = boot([{items: [], refresh: 'reading'}, {items: [], refresh: 'reading'},
    {items: [ROW], refresh: 'ready'}]);
  await p.collection_new();
  await settle();
  dialog().set_value('customer', 'C1');
  await settle();
  assert.equal(reads().length, 3);
  assert.deepEqual(dialog().fields_dict.invoices.df.data.map(row => [row.docnum, row.available]), [['IV0000051', 160.5]]);
  assert.deepEqual(delays.filter(ms => ms >= 3000), [3000, 5000]);   // 退避：3 秒、5 秒
  await settle();
  assert.equal(reads().length, 3);   // 读好就不再取
});

test('一直读不到：取到上限就停，不常驻轮询', async () => {
  const {p, reads, dialog} = boot(Array.from({length: 40}, () => ({items: [], refresh: 'reading'})));
  await p.collection_new();
  await settle();
  dialog().set_value('customer', 'C1');
  await settle(200);
  assert.equal(reads().length, 12);
});

test('电脑没连、要更新：不再取', async () => {
  for (const state of ['offline', 'outdated', 'ready']) {
    const {p, reads, dialog} = boot([{items: [], refresh: state}]);
    await p.collection_new();
    await settle();
    dialog().set_value('customer', 'C1');
    await settle();
    assert.equal(reads().length, 1, state);
  }
});

test('填回来的：发票比弹窗淡入先回来也要列出来，勾的、改过的金额都在', async () => {
  const {p, reads, dialog, slow} = boot([{items: [ROW, {...ROW, docnum: 'IV0000052'}], refresh: 'ready'}]);
  slow();
  const draft = {hold() {}, follow() {}, away: () => () => {}, clear() {}};
  await p.collection_new({draft, lost: {request: 'R1', company: 'CO-1', doc_date: '2026-12-14', customer: 'C1', vouchers: {}, filled: {},
    invoices: [{docnum: 'IV0000052', amount: 50, __checked: 1}]}});
  await settle();
  assert.equal(reads().length, 1);
  assert.deepEqual(dialog().fields_dict.invoices.df.data.map(row => [row.docnum, row.amount, row.__checked || 0]), [['IV0000051', 0, 0], ['IV0000052', 50, 1]]);
});

test('换了客户或关了弹窗：还在等的那一轮作废', async () => {
  const {p, reads, dialog} = boot([{items: [], refresh: 'reading'}, {items: [ROW], refresh: 'ready'}]);
  await p.collection_new();
  await settle();
  dialog().set_value('customer', 'C1');
  dialog().set_value('customer', 'C2');   // 第一轮还没回就换人
  await settle();
  assert.deepEqual(reads().map(row => row.args.customer), ['C1', 'C2']);
  const second = boot([{items: [], refresh: 'reading'}, {items: [ROW], refresh: 'ready'}]);
  await second.p.collection_new();
  await settle();
  second.dialog().set_value('customer', 'C1');
  await tick();
  second.dialog().hide();
  await settle();
  assert.equal(second.reads().length, 1);
});

test('下拉里点回同一位客户：重取；失焦报的 change 不重取、不冲掉已填的', async () => {
  const {p, reads, dialog} = boot([{items: [ROW], refresh: 'ready'}, {items: [ROW], refresh: 'ready'}]);
  await p.collection_new();
  await settle();
  const customer = dialog().fields_dict.customer;
  dialog().pick('customer', 'C1');   // 换人时 change 与 selectcomplete 一起来：只取一次
  await settle();
  assert.equal(reads().length, 1);
  dialog().fields_dict.invoices.df.data[0].amount = 100;
  customer.df.change();   // 失焦：同一位客户不重取
  await settle();
  assert.equal(reads().length, 1);
  assert.equal(dialog().fields_dict.invoices.df.data[0].amount, 100);
  dialog().pick('customer', 'C1');   // 点回同一位（原生不报 change）
  await settle();
  assert.equal(reads().length, 2);
  dialog().pick('customer', 'C2');   // 换别人：只取一次
  await settle();
  assert.deepEqual(reads().map(row => row.args.customer), ['C1', 'C1', 'C2']);
});

test('读取中先列出的快照行：再取到时已勾、已填的按单号留着', async () => {
  const {p, dialog} = boot([{items: [ROW], refresh: 'reading'}, {items: [ROW, {...ROW, docnum: 'IV0000052'}], refresh: 'ready'}]);
  const real = setImmediate;
  await p.collection_new();
  await settle();
  dialog().set_value('customer', 'C1');
  await new Promise(resolve => real(resolve));
  await tick(); await tick();
  const first = dialog().fields_dict.invoices.df.data[0];
  first.amount = 60; first.__checked = 1;
  await settle();
  const rows = dialog().fields_dict.invoices.df.data;
  assert.deepEqual(rows.map(row => [row.docnum, row.amount, !!row.__checked]), [['IV0000051', 60, true], ['IV0000052', 0, false]]);
});

test('读完只有一张未收的发票：先勾上、填未收余额；读取中、多张、抵减单不替人勾', async () => {
  const rows = async answers => {
    const {p, dialog} = boot(answers);
    await p.collection_new();
    await settle();
    dialog().set_value('customer', 'C1');
    await settle();
    return dialog().fields_dict.invoices.df.data.map(row => [row.docnum, row.amount, !!row.__checked]);
  };
  assert.deepEqual(await rows([{items: [ROW], refresh: 'ready'}]), [['IV0000051', 160.5, true]]);
  assert.deepEqual(await rows([{items: [ROW], refresh: 'reading'}, {items: [ROW], refresh: 'ready'}]), [['IV0000051', 160.5, true]]);
  assert.deepEqual(await rows([{items: [ROW], refresh: 'reading'}, {items: [ROW, {...ROW, docnum: 'IV0000052'}], refresh: 'ready'}]),
    [['IV0000051', 0, false], ['IV0000052', 0, false]]);
  assert.deepEqual(await rows([{items: [{...ROW, offset: true}], refresh: 'ready'}]), [['IV0000051', 0, false]]);
});
