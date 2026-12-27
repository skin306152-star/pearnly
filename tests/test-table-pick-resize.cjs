// 带选列的表跨手机 / 电脑宽度要重画（12-02：公司页「库存差异」表转屏后排法与冻结停在原宽度，刷新才好）。
// 走真实 product.js 的 `p.table` / `p.table_pick`，假环境里只看窗口宽度变化时重画调了几次。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync('apps/pearnly_core/pearnly_core/public/desk/product.js', 'utf8');
let mobile = false;
const handlers = {};
// 最小的假节点：手机宽度时 `phone_layout` 用探针量格子（宽 50、高 40）
const node = () => ({
  className: '', innerHTML: '', style: { setProperty() {} }, children: [],
  appendChild(child) { this.children.push(child); return child; }, replaceChildren() { this.children = []; },
  getBoundingClientRect: () => ({ width: 50, height: 40 }), remove() {},
});
const host = { ...node(), isConnected: true, clientWidth: 360, classList: { toggle() {} }, querySelector: () => null };

function jq(target) {
  let text = '';
  return {
    0: target, on(name, fn) { if (target === 'window') handlers[name] = fn; return this; },
    off(name) { if (target === 'window') delete handlers[name]; return this; },
    is: () => true, empty() {}, append(html) { text += String(html); return this; }, html(html) { text = String(html); return this; },
    text: () => text.replace(/<[^>]*>/g, ''),
  };
}

const context = {
  frappe: {
    provide() {}, pearnly: {}, boot: { lang: 'en' }, re_route: {}, model: {},
    ui: { Sidebar: class {} }, breadcrumbs: { set_custom_breadcrumbs() {} },
    datetime: { str_to_user: value => value },
    require: async () => {}, is_mobile: () => mobile,
    utils: { debounce: fn => fn, escape_html: v => v, datatable: { get_translations: () => ({}) } },
    views: { QueryReport: { prototype: { get_no_result_message: () => '' } } },
  },
  window: { innerWidth: 1200, DataTable: class {
    constructor() { this.options = {}; this.bodyRenderer = { renderRows: rows => rows }; this.datamanager = { rowViewOrder: [] }; }
  } },
  document: { body: { classList: { add() {} } }, createElement: node },
  getComputedStyle: () => ({ paddingLeft: '0', paddingRight: '0' }),
  requestAnimationFrame: fn => fn(), locals: {},
  $: target => jq(target === context.window ? 'window' : target),
  __: key => key,
};
vm.runInNewContext(source, context);
const p = context.frappe.pearnly;
// 选列存取：全部显示、不冻结（只看重画）
p.table_columns = { load: () => ({ frozen: [] }), visible: fields => fields, room: () => 300, save() {}, open() {},
  text_width: () => 120, kind: () => 'text' };
// 没有数据行的报表没有表格对象：不抛错（D-166，带盘点单号打开旧的盘点差异地址，站点多记一条页面报错）；有表格时照样关掉冻结项
assert.equal(p.table_menu(null), null);
assert.equal(p.table_menu(undefined), undefined);
assert.equal(p.table_menu({ columnmanager: {} }).columnmanager.stickDropdownIndex, -1);
p.table_menu = table => table;

(async () => {
  const page = { add_menu_item: () => ({}), wrapper: {} };
  const pick = { doctype: 'ERP Company', scope: 'pearnly-company:stock-differences' };
  const columns = [{ key: 'code', name: 'Code' }, { key: 'name', name: 'Name' }];
  let draws = 0;
  const draw = async () => { draws += 1; return p.table(jq(host), columns, [['A1', 'Rice']], { pick }); };
  p.table_pick(page, pick, columns.map(c => ({ key: c.key, label: c.name })), draw);
  await draw();
  const resize = Object.keys(handlers).find(name => name.startsWith('resize.pearnlyTablePick'));
  assert.ok(resize, 'table_pick listens to window resize');
  handlers[resize]();
  await new Promise(r => setImmediate(r));
  assert.equal(draws, 1, 'same width class: no redraw');
  mobile = true;
  handlers[resize]();
  await new Promise(r => setImmediate(r));
  assert.equal(draws, 2, 'crossing to phone width redraws');
  handlers[resize]();
  await new Promise(r => setImmediate(r));
  assert.equal(draws, 2, 'staying on phone width does not redraw again');
  mobile = false;
  handlers[resize]();
  await new Promise(r => setImmediate(r));
  assert.equal(draws, 3, 'back to desktop width redraws');
  console.log('PASS a picked table is redrawn when the width crosses the phone line');
})().catch(error => { console.error(error); process.exit(1); });
