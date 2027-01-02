// 列表的「网格」视图与默认不显示的列（01-01，`card-grid.js` / `table-columns.js` / `list.js` / `product.css`）：不连站点。
// - 视图按「页面 × 手机 / 电脑」记，没选过、没有页面（嵌在表单里）是列表；
// - 列声明 optional 的默认隐藏，本人勾过（记在 shown）才显示；没有这类列的页面，读出来与以前一样；
// - 第一张卡不吃原生给表头的吸顶样式（一滚动就浮在别的卡上面，用户 01-01 截图）；网格里表头整条不显示。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const desk = path.join(__dirname, '../apps/pearnly_core/pearnly_core/public/desk');
const source = ['table-columns.js', 'card-grid.js'].map(name => fs.readFileSync(path.join(desk, name), 'utf8')).join('\n');
const plain = v => JSON.parse(JSON.stringify(v));
function load({ mobile = false, store = {} } = {}) {
  const frappe = { pearnly: {}, is_mobile: () => mobile, get_user_settings: (doctype, key) => store[key],
    model: { user_settings: { save: (doctype, key, value) => { store[key] = value; } } } };
  vm.runInNewContext(source, { frappe, __: v => v, window: {}, document: {} });
  return { p: frappe.pearnly, store };
}

test('视图：默认列表，按页面与手机 / 电脑各记各的', () => {
  const store = {};
  const grid = load({ store }).p.card_grid;
  assert.equal(grid.load('D', 'pearnly-inventory'), 'list');
  grid.save('D', 'pearnly-inventory', 'grid');
  assert.equal(grid.load('D', 'pearnly-inventory'), 'grid');
  assert.equal(grid.load('D', 'pearnly-products'), 'list');
  assert.deepEqual(plain(store), { 'pearnly-view:pearnly-inventory:desktop': { view: 'grid' } });
  assert.equal(load({ store }).p.card_grid.load('D', 'pearnly-inventory'), 'grid', '重新打开照记着的');
  assert.equal(load({ store, mobile: true }).p.card_grid.load('D', 'pearnly-inventory'), 'list', '手机另记');
  grid.save('D', '', 'grid');
  assert.equal(grid.load('D', ''), 'list');
});

test('默认不显示的列：勾过才显示；以前存的选择不带它也照样不显示', () => {
  const args = { doctype: 'D', scope: 's', fields: ['name', 'pic', 'qty'], subject: 'name' };
  const read = saved => plain(load({ store: saved ? { 'pearnly-columns:s:desktop': saved } : {} }).p.table_columns.load({ ...args, optional: ['pic'] }).hidden);
  assert.deepEqual(read(null), ['pic']);
  assert.deepEqual(read({ hidden: ['qty'], frozen: [] }), ['qty', 'pic']);
  assert.deepEqual(read({ hidden: [], frozen: [], shown: ['pic'] }), []);
  assert.deepEqual(plain(load().p.table_columns.load(args)), { hidden: [], frozen: [], header: false });
});

test('缩略图一律在本页看大图，不另开页面（D-303：LINE 内置浏览器另开是空白页）', () => {
  const app = path.join(__dirname, '../apps');
  for (const name of ['pearnly_core', 'pearnly_erp_portal', 'pearnly_cowork', 'pearnly_dms']) {
    const folder = path.join(app, name, name, 'public/desk');
    for (const file of fs.readdirSync(folder).filter(f => f.endsWith('.js'))) {
      assert.doesNotMatch(fs.readFileSync(path.join(folder, file), 'utf8'), /_blank[^;]*?\.append\(p\.photo\(/s, `${name}/${file}`);
    }
  }
});

test('样式：卡片不吸顶，网格里不留空表头条', () => {
  const css = fs.readFileSync(path.join(desk, 'product.css'), 'utf8');
  const card = css.slice(css.indexOf('.pearnly-card-grid > .pearnly-card {'));
  assert.match(card.slice(0, card.indexOf('}')), /position: static !important;/);
  assert.match(css, /\.pearnly-grid-view \.list-row-container:has\(> \.list-row-head\) \{\s*display: none;/);
});
