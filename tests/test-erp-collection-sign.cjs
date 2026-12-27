// ERP 网页收款：交回服务端的发票行与方式带正负号（12-03，共享笔记「11-30 · CC 收款减项负号跟进」记下的原有问题）。
// 草稿编辑弹窗里发票行（不是抵减单）打了负数，原来按 `> 0` 过滤后静默丢掉、不提示；原生 Express RE 的发票行没有负数
// （减项 / 定金是 RECTYP 5 / 0 的抵减行，RCVAMT 记正数），服务端 `collection.contracts.money` 照码拒（「请输入有效金额」）。
// 现在照填的交回、由服务端拒并弹出那句；抵减单照旧按正数交（服务端按类型扣）；空着 / 0 的不交。
// 转账方式：抵减大于发票时可填负数退给客户（原生 RE0000035，服务端已收），编辑弹窗原来也按 `> 0` 丢掉，退款被悄悄改成退现金。
// 跑真实的 collection-new.js 与 collections.js，框架换成离线替身，不连站点。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const desk = path.join(__dirname, '../apps/pearnly_erp_portal/pearnly_erp_portal/public/desk');
const read = name => fs.readFileSync(path.join(desk, name), 'utf8');
const API = 'pearnly_erp_portal.collection.api.';

function boot(card, methods = {transfers: [{prefix: 'TR', name: 'Bank', code: '1112'}], cash: true}) {
  const calls = [];
  const dialogs = [];
  class Dialog {
    constructor(options) { this.options = options; this.$wrapper = {addClass() {}}; dialogs.push(this); }
    show() {} hide() {} disable_primary_action() {} enable_primary_action() {}
    set_secondary_action_label() {} set_secondary_action() {}
  }
  const p = {
    photo_draft: () => ({ away: () => () => {}, clear() {}, hold() {}, follow() {}, refresh() {}, take: async () => null }), form_draft: { values: () => ({}) },
    call: async (method, args) => {
      calls.push({method, args});
      if (method === API + 'api_collection') return {name: card.name, status: 'draft'};
      if (method === API + 'api_collection_card') return {card, methods, periods: [], staff: {}, available: {}};
      if (method === API + 'api_collection_collectors') return [];
      return {};
    },
    trade: {head_days: () => ({date_from: {get_value: () => ''}, date_to: {get_value: () => ''}})},
    money: value => String(value),
    breadcrumbs() {}, subroute: root => root,
    list: () => ({ready: Promise.resolve(), reload() {}, columns: []}),
    routed_page: ({render}) => async () => render([card.name], () => true),
    filter_values: () => ({}), filter_conditions: () => [],
  };
  const frappe = {
    pearnly: p, boot: {}, ui: {Dialog},
    realtime: {on() {}, off() {}},
    utils: {debounce: fn => fn, play_sound() {}, escape_html: text => text},
    is_mobile: () => false, show_alert() {}, get_route: () => [], datetime: {get_today: () => "2026-11-11", str_to_obj: (value) => value},
  };
  const window = {location: {pathname: '/desk/pearnly-collections', search: '', hash: ''}, history: {},
    pearnlyReported: () => error => { throw error; }};
  const context = {frappe, window, $: () => ({on() {}}), __: (text, args) => (args ? `${text} ${args.join(' ')}` : text), console, crypto: globalThis.crypto};
  vm.runInNewContext(read('collection-new.js'), context);
  vm.runInNewContext(read('collections.js'), context);
  const page = {set_title() {}, add_field: () => ({get_value: () => ''}), add_menu_item() {}, add_inner_button() {}, set_primary_action() {}};
  return {p, calls, dialogs, page};
}

const CARD = {name: 'COL-1', version: 3, customer: 'C1', customer_name: 'Cust', book: 'B', doc_date: '2026-12-03', cash: '0',
  salesman: '', department: '', methods: [],
  invoices: [{docnum: 'IV1', amount: '500', remaining: '500'}, {docnum: 'IV2', amount: '200', remaining: '200'},
    {docnum: 'SR1', amount: '300', remaining: '300', offset: true, rectyp: '5'}]};

async function save(values, card = CARD) {
  const {p, calls, dialogs, page} = boot(card);
  await p.collections(page, key => key, {});
  const dialog = dialogs.at(-1);
  await dialog.options.primary_action({doc_date: card.doc_date, salesman: '', department: '', ...values});
  const sent = calls.find(call => call.method === API + 'api_collection_save');
  assert.ok(sent, 'saved');
  return {invoices: JSON.parse(sent.args.invoices), methods: JSON.parse(sent.args.methods), cash: sent.args.cash};
}

test('草稿编辑：发票行打负数照填交回（由服务端拒并提示），不静默丢', async () => {
  const sent = await save({invoice_0: 500, invoice_1: -200, invoice_2: -300, cash: 0, method_0: 0});
  assert.deepEqual(sent.invoices, [{docnum: 'IV1', amount: 500}, {docnum: 'IV2', amount: -200}, {docnum: 'SR1', amount: 300}]);
});

test('草稿编辑：抵减单填正数或负数都按正数交；空着 / 0 的行不交', async () => {
  const sent = await save({invoice_0: 500, invoice_1: 0, invoice_2: 300, cash: 200, method_0: 0});
  assert.deepEqual(sent.invoices, [{docnum: 'IV1', amount: 500}, {docnum: 'SR1', amount: 300}]);
  assert.deepEqual(sent.methods, []);
  const blank = await save({invoice_0: 500, invoice_1: null, invoice_2: undefined, cash: 500});
  assert.deepEqual(blank.invoices, [{docnum: 'IV1', amount: 500}]);
});

test('草稿编辑：抵减大于发票时转账填负数退给客户（原生 RE0000035）照交，不被改成退现金', async () => {
  const sent = await save({invoice_0: 100, invoice_1: 0, invoice_2: -300, cash: 0, method_0: -200});
  assert.deepEqual(sent.invoices, [{docnum: 'IV1', amount: 100}, {docnum: 'SR1', amount: 300}]);
  assert.deepEqual(sent.methods.map(row => [row.prefix, row.amount]), [['TR', -200]]);
});

test('新建弹窗与草稿编辑同一套交回口径', () => {
  const {p} = boot(CARD);
  const plain = value => JSON.parse(JSON.stringify(value));  // 替身里的数组是另一个上下文的，比对前换成本上下文的
  assert.deepEqual(plain(p.collection_invoices([{docnum: 'IV1', amount: '-50'}, {docnum: 'SR1', amount: '-30', offset: true},
    {docnum: 'IV2', amount: ''}, {docnum: 'IV3', amount: 0}])),
  [{docnum: 'IV1', amount: -50}, {docnum: 'SR1', amount: 30}]);
  assert.deepEqual(plain(p.collection_methods([{prefix: 'TR', amount: -20}, {prefix: 'DS', amount: 0}, {prefix: 'T2', amount: 5}])),
    [{prefix: 'TR', amount: -20}, {prefix: 'T2', amount: 5}]);
  const created = read('collection-new.js');
  assert.match(created, /const invoices = p\.collection_invoices\(/);  // 新建弹窗提交也走它
});
