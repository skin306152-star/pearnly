// 列表的「能不能打开」（12-12）：走真实 list.js（同 test-desk-list-freeze 的假 BaseList / ListView）。
// - `can_open(row)` 回假的行，名称格是文字、不是链接（整行点了不开、也不该显示成能点；样式在 product.css 的 pearnly-row-static）；
// - 列给了 `open(row)` 的，能开的格子是原生链接（带列名与行名），打不开的照旧是文字；格子里的字照旧转义。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

// 列表用共用小模块 table-columns.js（选列 / 冻结 / 记忆），页面上它先于 list.js 加载（hooks app_include_js）
const source = ['table-columns.js', 'list.js'].map(name => fs.readFileSync(path.join(__dirname, '../apps/pearnly_core/pearnly_core/public/desk', name), 'utf8')).join('\n');
// list.js 跑在另一个 vm 上下文里：数组 / 对象原型不同，比之前先转成本上下文的普通值
const plain = v => (v === undefined ? v : JSON.parse(JSON.stringify(v)));
const chain = new Proxy(function () {}, { get: (target, key) => (key === 'length' ? 0 : chain), apply: () => chain });

function harness({ mobile = true, route = 'pearnly-inventory', store = {} } = {}) {
  const calls = [];
  const frappe = {
    pearnly: {}, ui: {}, meta: {}, boot: { pearnly_company: 'CO-A' }, route_options: null,
    is_mobile: () => mobile,
    get_route: () => [route], utils: { debounce: fn => fn }, router: { on: () => {} },
    model: { with_doctype: async () => {}, user_settings: { save: (doctype, key, value) => { store[`${doctype}|${key}`] = value; } } },
    get_user_settings: (doctype, key) => store[`${doctype}|${key}`],
    get_meta: () => ({ fields: [] }),
    views: {
      BaseList: class {
        constructor(options) { Object.assign(this, options); this.filters = []; }
        setup_main_section() {
          this.$frappe_list = chain; this.$result = chain; this.$paging_area = chain; this.$no_result = chain;
          this.filter_area = { get: () => this.filters, add: async () => {} };
        }
        freeze() {} prepare_data() {} toggle_result_area() {} get_no_result_message() { return ''; } reset_defaults() {}
        on_row_checked() {} get_checked_items() { return []; }
      },
      ListView: { prototype: {
        render_list() {}, apply_column_widths() {}, get_no_result_message() { return ''; }, setup_check_events() {},
        get_checked_items() { return []; }, clear_checked_items() {}, update_checkbox() {},
        // 原生手机分支的替身：手机上只出名称 + 一列小字；电脑出全部列
        get_left_html(doc) {
          calls.push(['left', frappe.is_mobile()]);
          return this.columns.map(col => this.get_column_html(col, doc, false)).join('|');
        },
        get_column_html(col, doc, show) { calls.push(['col', col.df.fieldname, show]); return `${col.df.fieldname}${show ? '' : ':hidden-xs'}`; },
      } },
    },
  };
  vm.runInNewContext(source, { frappe, window: {}, $: () => chain, __: v => v, setTimeout, clearTimeout, history: { state: null, replaceState() {} },
    location: { href: '/desk/' + route }, navigator: {}, getComputedStyle: () => ({}), document: { body: {}, createElement: tag => element(tag) } });
  return { frappe, p: frappe.pearnly, store, calls };
}

const COLUMNS = [{ fieldname: 'product_name' }, { fieldname: 'warehouse' }, { fieldname: 'balance' }, { fieldname: 'barcode' }];

async function open(h, extra = {}) {
  const menu = [];
  const page = { main: chain, wrapper: chain, page_form: chain, fields_dict: {}, add_menu_item: (label, fn) => menu.push(label) };
  const list = h.p.list({ page, doctype: 'ERP Product', columns: COLUMNS, load: async () => ({ items: [], total: 0 }), ...extra });
  list.resize_list = () => {};
  await list.ready;
  list.menu = menu;
  return list;
}


function element(tag) {
  const node = { tag, dataset: {}, children: [], className: '', textContent: '', title: '', href: '',
    appendChild(child) { node.children.push(child); return child; } };
  return node;
}

test('can_open 回假的行名称格不是链接，回真的是', async () => {
  const h = harness({ mobile: false });
  const list = await open(h, { selectable: false, on_open: () => {}, can_open: row => Boolean(row.open) });
  const openable = list.get_subject_element({ name: 'U-1', open: { doctype: 'ERP Sale', name: 'S-1' } }, 'VIN1');
  const shut = list.get_subject_element({ name: 'U-2', open: null }, 'VIN2');
  assert.equal(openable.children[0].tag, 'a');
  assert.equal(openable.children[0].dataset.productRow, 'U-1');
  assert.equal(shut.children[0].tag, 'span');
  assert.equal(shut.children[0].dataset.productRow, undefined);
});

test('没给 can_open 的列表照旧每行都是链接', async () => {
  const h = harness({ mobile: false });
  const list = await open(h, { selectable: false, on_open: () => {} });
  assert.equal(list.get_subject_element({ name: 'X' }, 'X').children[0].tag, 'a');
});

test('列的 open(row)：能开的格子是原生链接，打不开的是文字，字照旧转义', async () => {
  const h = harness({ mobile: false });
  h.p.escape = value => String(value ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/"/g, '&quot;');
  const columns = [{ fieldname: 'receipt_no' }, { fieldname: 'shift', open: row => (row.shift_open ? () => {} : null) }];
  const list = await open(h, { selectable: false, on_open: () => {}, columns });
  const format = list.settings.formatters.shift;
  const link = format('SH-<1>', {}, { name: 'SALE-1', shift: 'SH-<1>', shift_open: true });
  assert.match(link, /^<a href="#" class="ellipsis" data-pearnly-open="shift" data-pearnly-row="SALE-1"/);
  assert.ok(link.includes('SH-&lt;1>'));
  const text = format('SH-2', {}, { name: 'SALE-2', shift: 'SH-2', shift_open: false });
  assert.match(text, /^<span class="ellipsis"/);
  assert.equal(format('', {}, { name: 'SALE-3', shift: '', shift_open: true }).startsWith('<span'), true, '没有班次号不出链接');
});
