// 库存流水整行点开单据（12-12 polymer）：走真实 stock-entry.js + stock-card.js，假 Dialog / 表格。
// 断言：`p.open_source` 按单据类打开对的东西（出入库叠只读查看窗、小票叠只读小票、采购 / 销售新标签）；
// 只读查看窗不出提交 / 作废 / 删草稿 / 加附件；收发存明细只有带目标的行可点，期初行不可点。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const ENTRY = fs.readFileSync('apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/stock-entry.js', 'utf8');
const CARD = fs.readFileSync('apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/stock-card.js', 'utf8');

function element(tag = 'div') {
  const node = {
    tag, children: [], listeners: {}, className: '', tabIndex: -1, colSpan: 1, textContent: '',
    appendChild(child) { node.children.push(child); return child; },
    addEventListener(type, handler) { node.listeners[type] = handler; },
    addClass(name) { node.className = `${node.className} ${name}`.trim(); return node; },
    append(child) { node.children.push(child); return node; }, empty() { return node; }, find() { return node; },
    on() { return node; }, off() { return node; }, attr() { return node; }, css() { return node; },
    text(value) { node.textContent = value; return node; }, after(sibling) { node.sibling = sibling; return node; },
  };
  return node;
}

function boot({ doc = {}, can_write = true } = {}) {
  const opened = [], dialogs = [], receipts = [], calls = [], titled = [];
  const p = {
    shown_unknown: () => false,
    call: async (method, args) => { calls.push({ method, args }); return method.endsWith('api_get_stock_entry') ? doc : []; },
    dialog: (title, fields, label) => {
      const title_node = element();
      const dialog = { title, fields, label, title_node, $wrapper: { find: selector => (selector === '.modal-title' ? title_node : element()) },
        fields_dict: Object.fromEntries(fields.filter(f => f.fieldname).map(f => [f.fieldname, { df: f, $wrapper: element() }])) };
      dialogs.push(dialog);
      return dialog;
    },
    list: () => ({ ready: Promise.resolve(), $paging_area: { hide() {} }, destroy() {} }),
    place: { defaults: async () => ({}), titles: async rows => { titled.push(...rows.map(row => row && row.warehouse).filter(Boolean)); }, field: options => ({ fieldtype: 'Link', fieldname: options.fieldname || 'warehouse' }) },
    trade: {
      texts: async () => key => key,
      lines: () => ({ fieldtype: 'HTML', fieldname: 'lines' }),
      show_lines: async () => {},
      receipt_view: async (name, _t, actions) => { receipts.push({ name, actions }); },
    },
    department: { title: async () => {}, used: () => false, query: () => ({}), value: () => '', column: () => [], filter: () => [] },
    photo_draft: () => ({ held: () => false, hold() {}, clear() {}, during() {}, take: async () => null }),
    subroute: (root, ...parts) => '/desk/' + [root, ...parts].map(encodeURIComponent).join('/'),
    express_used: () => false, ledger_word: value => value, escape: value => String(value ?? ''),
    buddhist_date: value => value, plain_number: value => String(value), amount: value => String(value),
  };
  const context = {
    frappe: { pearnly: p, model: { can_write: () => can_write }, datetime: { get_today: () => '2026-12-12' },
      utils: { get_random: () => 'R' } },
    cur_page: { page: { page: {} } }, __: key => key, $: () => element(),
    document: { createElement: tag => element(tag) },
    window: { open: (url, target) => opened.push({ url, target }), getSelection: () => ({ toString: () => '' }) },
  };
  vm.runInNewContext(ENTRY, context);
  vm.runInNewContext(CARD, context);
  return { p, opened, dialogs, receipts, calls, titled };
}

(async () => {
  // 1) 采购单、销售单：新标签按单号路由打开，当前弹窗不动
  {
    const env = boot();
    await env.p.open_source({ doctype: 'Purchase Document', name: 'PUR 1' });
    await env.p.open_source({ doctype: 'ERP Sales Document', name: 'SD-1' });
    await env.p.open_source({ doctype: 'ERP Stock Count', name: 'STC-1' });  // 物料来由「盘点新建」（12-12）
    assert.deepEqual(env.opened.map(row => [row.url, row.target]),
      [['/desk/pearnly-purchase/PUR%201', '_blank'], ['/desk/pearnly-sales/SD-1', '_blank'],
        ['/desk/pearnly-stock-count/STC-1', '_blank']]);
    assert.equal(env.dialogs.length, 0);
    console.log('PASS purchase and sales documents open in a new tab by their own route');
  }

  // 2) 收银小票：叠只读小票查看窗，不给退货 / 作废
  {
    const env = boot();
    await env.p.open_source({ doctype: 'ERP Sale', name: 'SALE-1' });
    assert.equal(env.receipts.length, 1);
    assert.equal(env.receipts[0].name, 'SALE-1');
    assert.deepEqual(Object.keys(env.receipts[0].actions), []);
    assert.equal(env.opened.length, 0);
    console.log('PASS a receipt opens in the read-only receipt viewer');
  }

  // 3) 出入库单（已提交的调拨）：叠只读查看窗，即使有写权限也不出提交 / 作废 / 删除 / 加附件
  for (const status of ['submitted', 'void']) {
    const env = boot({ doc: { name: 'STE-9', doc_no: 'TF2569-000006', direction: 'transfer', status,
      posting_date: '2026-12-01', warehouse: 'W1', to_warehouse: 'W2', lines: [{ warehouse: 'W3' }] } });
    await env.p.open_source({ doctype: 'ERP Stock Entry', name: 'STE-9' });
    assert.equal(env.dialogs.length, 1);
    const dialog = env.dialogs[0];
    assert.equal(dialog.title, 'TF2569-000006');
    assert.equal(dialog.label, 'trade.close');
    const names = dialog.fields.map(field => field.fieldname);
    for (const action of ['void', 'delete_draft', 'attach']) assert.ok(!names.includes(action), `${status}: no ${action}`);
    assert.ok(names.includes('to_warehouse'), '调拨照调拨的样子看（方向按这张单自己的）');
    assert.ok(dialog.fields.filter(field => field.fieldname && !['print', 'express'].includes(field.fieldname)
      && field.fieldtype !== 'Button').every(field => field.read_only === 1 || field.fieldtype === 'HTML'
        || field.fieldtype === 'Section Break' || field.fieldtype === 'Column Break'), `${status}: 字段全只读`);
    assert.equal(env.calls.filter(call => call.method.endsWith('api_get_stock_entry')).length, 1, '单据只取一次');
    // 调出 / 调入仓与行上的仓先取显示名，只读格显示名称而不是 WH-xxxxx（12-12）
    assert.deepEqual([...env.titled].sort(), ['W1', 'W2', 'W3']);
    // 标题旁的原生状态标签（同 page.set_indicator）：作废红、已提交蓝，字用列表状态列同一个词
    const pill = dialog.title_node.sibling;
    assert.ok(pill.className.includes('indicator-pill'));
    assert.ok(pill.className.includes(status === 'void' ? 'red' : 'blue'));
    assert.equal(pill.children[0].textContent, status);
  }
  console.log('PASS a stock entry opens read-only over the current dialog without actions');

  // 4) 没有目标就什么都不开
  {
    const env = boot();
    await env.p.open_source(null);
    await env.p.open_source({ doctype: 'ERP Stock Opening', name: 'X' });
    assert.equal(env.opened.length + env.dialogs.length + env.receipts.length, 0);
    console.log('PASS rows without a target open nothing');
  }

  // 5) 收发存明细：带目标的行可点（手形记号 + 点 / 回车打开），期初行、不是单据的行不可点
  {
    const env = boot();
    const card = { date_from: '2026-12-01', opening: { qty: 5, unit_cost: 1, value: 5 }, closing: { qty: 6, value: 6 },
      rows: [
        { date: '2026-12-02', doc_no: 'TF2569-000006', qty: 1, bal_qty: 6, open: { doctype: 'Purchase Document', name: 'PUR-1' } },
        { date: '2026-12-03', doc_no: '', desc: 'express_sync', qty: 0, bal_qty: 6, open: null },
      ] };
    const grid = env.p.ledger_grid(key => key, card);
    assert.equal(grid.opens.length, grid.rows.length);
    assert.deepEqual([...grid.opens].map(target => target && target.name), [null, 'PUR-1', null]);
    const table = env.p.ledger_table(key => key, card);
    const body = table.children.find(child => child.tag === 'tbody');
    assert.deepEqual(body.children.map(row => row.className), ['', 'pearnly-open-row', '']);
    body.children[1].listeners.click({ type: 'click' });
    body.children[1].listeners.keydown({ type: 'keydown', key: 'Tab' });
    body.children[1].listeners.keydown({ type: 'keydown', key: 'Enter' });
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.equal(env.opened.length, 2);
    assert.ok(!body.children[0].listeners.click && !body.children[2].listeners.click);
    console.log('PASS only document rows in the stock card are clickable');
  }
})().catch(error => { console.error(error); process.exit(1); });
