// 手机与电脑同一张表、冻结列（11-30 polymer 反馈；用户定：内容区左右滑动、长按任意列冻结、三个产品共用）。走真实 list.js，
// 假 BaseList / ListView / user_settings，不连站点：
// - 手机上行照电脑那样画全部列（原生 get_left_html 的手机分支不走、get_column_html 一律 show_in_mobile），调完把 frappe.is_mobile 还原；
// - 选列与冻结（页面菜单「Select Columns」，11-30 用户：不要长按）按「本人 × 页面 × 手机 / 电脑」记在 User Settings：
//   记隐藏的列（新加的列默认显示）、冻结的列；名称列总显示；隐藏的列不冻结；记着的列已不在本页就丢掉；
//   没记过时手机冻结名称列、电脑不冻结；本页只画显示的列（spec / columns 同序同下标）；表单里的列表不记、也不挂菜单。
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
    location: { href: '/desk/' + route }, navigator: {}, getComputedStyle: el => ({ minWidth: el?.style?.minWidth || el?.css_min }), document: { body: {} } });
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

test('手机上行照电脑画全部列，画完把 is_mobile 还原', async () => {
  const h = harness({ mobile: true });
  const list = await open(h);
  const html = list.get_left_html({ name: 'X' });
  assert.equal(html, 'product_name|warehouse|balance|barcode');
  assert.deepEqual(plain(h.calls.filter(c => c[0] === 'left')), [['left', false]], '原生画行时当作电脑（不走 mobile-layout）');
  assert.ok(h.calls.filter(c => c[0] === 'col').every(c => c[2] === true), '每格都 show_in_mobile');
  assert.equal(h.frappe.is_mobile(), true, '画完还原');
});

test('没记过：全部列显示；手机冻结名称列，电脑不冻结；页面菜单有「Select Columns」', async () => {
  const phone = await open(harness({ mobile: true }));
  assert.deepEqual(plain(phone.column_settings()), { hidden: [], frozen: ['product_name'], header: false });
  assert.deepEqual(plain(phone.spec.map(c => c.fieldname)), COLUMNS.map(c => c.fieldname));
  assert.deepEqual(plain(phone.menu), ['Select Columns']);
  assert.deepEqual(plain((await open(harness({ mobile: false }))).column_settings()), { hidden: [], frozen: [], header: false });
});

test('保存后本页只画显示的列，按「页面 × 手机 / 电脑」记住；名称列总在；隐藏的列不冻结；已不在本页的丢掉', async () => {
  const store = {};
  const phone = await open(harness({ mobile: true, store }));
  await phone.save_column_settings(['warehouse'], ['product_name', 'balance']);
  assert.deepEqual(plain(store['ERP Product|pearnly-columns:pearnly-inventory:phone']), { hidden: ['warehouse'], frozen: ['product_name', 'balance'], header: false });
  assert.deepEqual(plain(phone.spec.map(c => c.fieldname)), ['product_name', 'balance', 'barcode']);
  assert.deepEqual(plain(phone.columns.map(c => c.df.fieldname)), ['product_name', 'balance', 'barcode'], 'spec 与 columns 同序同下标');
  // 回来：取回；电脑那份、别的页面各自一份
  const back = await open(harness({ mobile: true, store }));
  assert.deepEqual(plain(back.spec.map(c => c.fieldname)), ['product_name', 'balance', 'barcode']);
  assert.deepEqual(plain(back.column_settings().frozen), ['product_name', 'balance']);
  assert.deepEqual(plain((await open(harness({ mobile: false, store }))).column_settings()), { hidden: [], frozen: [], header: false });
  assert.deepEqual(plain((await open(harness({ mobile: true, store, route: 'pearnly-products' }))).column_settings().frozen), ['product_name']);
  // 记着的东西不合规：名称列被记成隐藏、冻结了隐藏的列、本页已没有的列
  store['ERP Product|pearnly-columns:pearnly-inventory:phone'] = { hidden: ['product_name', 'gone', 'barcode'], frozen: ['barcode', 'gone2', 'balance'] };
  const odd = await open(harness({ mobile: true, store }));
  // 冻结只能从第一列起连着（12-01 真机：只冻后面一列时 sticky 停不到左边缘，整表一起滑）：记着的不连着就回到手机默认（冻名称）
  assert.deepEqual(plain(odd.column_settings()), { hidden: ['barcode'], frozen: ['product_name'], header: false });
  assert.deepEqual(plain(odd.spec.map(c => c.fieldname)), ['product_name', 'warehouse', 'balance']);
  // 只冻名称以外的一列（名称不冻）→ 回到默认；从第一列起连着的照旧
  store['ERP Product|pearnly-columns:pearnly-inventory:phone'] = { hidden: [], frozen: ['warehouse'] };
  assert.deepEqual(plain((await open(harness({ mobile: true, store }))).column_settings().frozen), ['product_name']);
  store['ERP Product|pearnly-columns:pearnly-inventory:phone'] = { hidden: [], frozen: ['product_name', 'warehouse'] };
  assert.deepEqual(plain((await open(harness({ mobile: true, store }))).column_settings().frozen), ['product_name', 'warehouse']);
  // 冻结表头（12-01）：存了就带回来，没存过默认不冻
  store['ERP Product|pearnly-columns:pearnly-inventory:phone'] = { hidden: [], frozen: ['product_name'], header: true };
  assert.equal((await open(harness({ mobile: true, store }))).column_settings().header, true);
  store['ERP Product|pearnly-columns:pearnly-inventory:phone'] = { hidden: [], frozen: [] };
  assert.deepEqual(plain((await open(harness({ mobile: true, store }))).column_settings().frozen), [], '自己选了全不冻，照旧不冻');
});

test('表单里的列表（container）：不挂菜单、不记', async () => {
  const store = {};
  const inner = await open(harness({ mobile: true, store }), { container: {} });
  assert.deepEqual(plain(inner.menu), []);
  await inner.save_column_settings(['warehouse'], []);
  assert.deepEqual(plain(store), {});
  assert.deepEqual(plain(inner.spec.map(c => c.fieldname)), ['product_name', 'balance', 'barcode']);
});

test('共用模块 stick：冻结的列按左边已冻结列的宽度和贴住（照 DataTable），不冻结的清掉，最后一列冻结列加分隔线', async () => {
  const h = harness({ mobile: true });
  const cell = name => ({ name, classList: { set: new Set(), add(c) { this.set.add(c); }, remove(...c) { c.forEach(x => this.set.delete(x)); } },
    style: { position: 'sticky', left: '9px' }, parentElement: null });
  const cells = { a: [cell('a'), cell('a')], b: [cell('b')], c: [cell('c')] };
  h.frappe.pearnly.table_columns.stick({ order: ['a', 'b', 'c'], frozen: ['c', 'a'], cells: n => cells[n], all: Object.values(cells).flat(),
    width_of: n => ({ a: 100, b: 50, c: 70 }[n]) });
  assert.deepEqual(cells.a.map(e => e.style.left), ['0px', '0px']);
  assert.equal(cells.c[0].style.left, '100px', 'c 左边已冻结的只有 a');
  assert.equal(cells.b[0].style.position, '', 'b 没冻结：清掉');
  assert.ok(cells.c[0].classList.set.has('pearnly-frozen-last') && !cells.a[0].classList.set.has('pearnly-frozen-last'));
});

test('共用模块 stick：冻结格底色写成「悬停 / 选中时可换的颜色变量，平时底色兜底」，平时底色按 base(el) 取（12-01 悬停行冻结格留白块）', async () => {
  const h = harness({ mobile: true });
  const cell = name => ({ name, classList: { set: new Set(), add(c) { this.set.add(c); }, remove(...c) { c.forEach(x => this.set.delete(x)); } },
    style: {}, parentElement: null });
  const cells = { a: [cell('a')] };
  h.frappe.pearnly.table_columns.stick({ order: ['a'], frozen: ['a'], cells: n => cells[n], all: cells.a,
    width_of: () => 100, base: () => 'rgb(1, 2, 3)' });
  assert.equal(cells.a[0].style.backgroundColor, 'var(--pearnly-frozen-fill, rgb(1, 2, 3))');
  assert.match(cells.a[0].style.boxShadow, /^1px 0 0 var\(--border-color\)/, '最后一列冻结列的分隔线');
});

test('共用模块 kind / room：手机上文本列换行、短列不换行（列声明 → 字段类型 → 本页的值）；冻结上限手机 40%、电脑 60%', async () => {
  const columns = harness({ mobile: true }).frappe.pearnly.table_columns;
  assert.equal(columns.kind({ declared: false, fieldtype: 'Data' }), 'short', '列声明优先');
  assert.equal(columns.kind({ declared: true, fieldtype: 'Int' }), 'text');
  assert.equal(columns.kind({ fieldtype: 'Link', values: ['1'] }), 'text', '字段类型其次');
  assert.equal(columns.kind({ fieldtype: 'Currency', values: ['abc'] }), 'short');
  assert.equal(columns.kind({ values: ['1,204', '-8', '', null, '2026-11-30', '฿ 12.50', '—'] }), 'short', '算出来的列看值：数字、金额、日期、空');
  assert.equal(columns.kind({ values: ['8', 'PK-PL-0012'] }), 'text');
  assert.equal(columns.room(500), 200);
  assert.equal(harness({ mobile: false }).frappe.pearnly.table_columns.room(500), 300);
});

test('电脑上日期时间列的最小宽度抬到放得下本页最宽的日期；别的列、列怎么分富余宽度都不动（12-23 首页扣费时间比格子宽几个像素）', async () => {
  const h = harness({ mobile: false });
  const list = await open(h);
  // 内容宽：放开宽度限制时量到 natural，平时是 shown；min：样式给的最小宽度（框架默认 150px）
  const cell = (natural, head = false, min = 'auto') => { const style = { cssText: 'flex: 1 1 120px', minWidth: '' };
    return { style, closest: () => (head ? {} : null), css_min: min, getBoundingClientRect: () => ({ width: style.maxWidth === 'none' ? natural : 90 }) }; };
  const cells = { at: [cell(300, true), cell(121.2), cell(127.6)], day: [cell(80, true), cell(70)], plain: [cell(400)], home: [cell(90, true, '150px'), cell(152.3, false, '150px')], none: [cell(10)] };
  list.spec = [{ fieldname: 'at', min_width: 94 }, { fieldname: 'day', min_width: 88 }, { fieldname: 'plain', min_width: 60 }, { fieldname: 'home' }, { fieldname: 'none' }];
  list.data = [{ at: '2026-12-22 23:34:10.123456', day: '2026-12-22', plain: '12', home: '2026-12-22 00:35:00', none: null }, { at: null, day: '2026-12-01', plain: '2026-12-22', home: '2026-12-22T00:36:00', none: '' }];
  list.$result = { find: selector => ({ toArray: () => cells[/data-fieldname="([^"]+)"/.exec(selector)[1]] }) };
  list.fit_date_columns();
  assert.deepEqual(cells.at.map(e => e.style.minWidth), ['128px', '128px', '128px'], '按各行最宽的内容，列头与各行一样宽；列头再长不算');
  assert.deepEqual(cells.day.map(e => e.style.minWidth), ['88px', '88px'], '比声明的窄：照声明的');
  assert.deepEqual(cells.home.map(e => e.style.minWidth), ['153px', '153px'], '没声明宽度的列：框架默认 150px 放不下');
  assert.deepEqual([cells.plain[0].style.minWidth, cells.none[0].style.minWidth], ['', ''], '不全是日期、整列空着：不动');
  assert.equal(cells.at[1].style.cssText, 'flex: 1 1 120px', '量完放回原来的宽');
  assert.deepEqual(plain(list.date_widths), { at: 128, day: 88, home: 153 });
});
