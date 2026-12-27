// 拍照时页面被回收也不丢单（D-159，`p.photo_draft`）：框开着才存、关掉就删；重载后取得回；过期、换公司、换人、别的标签页占着的不取。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/erp-originals.js'), 'utf8');

function store() {
  const values = {};
  Object.defineProperties(values, {
    getItem: {value: key => (key in values ? values[key] : null)},
    setItem: {value: (key, value) => { values[key] = String(value); }},
    removeItem: {value: key => { delete values[key]; }},
  });
  return values;
}

// 一个标签页：同一台手机的几页共用 `disk` 与 `locks`；`die()` = 被系统回收（锁由浏览器放开）
function tab(disk, locks, {user = 'a@x', company = 'CO-1', clock = {now: 1e12}} = {}) {
  const mine = [];
  const navigator = {locks: {
    request(name, _options, run) {
      if (locks.has(name)) return Promise.resolve(run(null));
      locks.add(name); mine.push(name);
      return Promise.resolve(run({name})).then(() => { locks.delete(name); });
    },
    query: async () => ({held: [...locks].map(name => ({name}))}),
  }};
  const frappe = {pearnly: {current_company: () => ({name: company})}, session: {user}};
  vm.runInNewContext(source, {frappe, navigator, localStorage: disk, Date: {now: () => clock.now}, setTimeout, $: () => ({})});
  return {draft: frappe.pearnly.photo_draft('in'), p: frappe.pearnly, die: () => mine.forEach(name => locks.delete(name))};
}

function uploader() {
  const closed = [];
  return {dialog: {$wrapper: {one: (event, run) => { assert.equal(event, 'hidden.bs.modal'); closed.push(run); }}}, close: () => closed.splice(0).forEach(run => run())};
}

const VALUES = {reason: 'r', lines: [{product: 'P', qty: 2, photo: 'F1'}], page_key: 'web:1'};
const settle = () => new Promise(resolve => setTimeout(resolve, 0));
const same = (got, want) => assert.deepEqual(JSON.parse(JSON.stringify(got)), want);

test('传完或取消，框一关就删', async () => {
  const disk = store(), locks = new Set(), page = tab(disk, locks), box = uploader();
  page.draft.during(box, () => VALUES);
  assert.equal(Object.keys(disk).length, 1);
  box.close(); await settle();
  assert.equal(Object.keys(disk).length, 0);
  assert.equal(locks.size, 0);
  assert.equal(await page.draft.take(), null);
});

test('框开着时页面没了，重载后取得回；交了就删', async () => {
  const disk = store(), locks = new Set(), page = tab(disk, locks);
  page.draft.during(uploader(), () => VALUES); page.die();
  const again = tab(disk, locks), got = await again.draft.take();
  same(got, VALUES);
  again.draft.hold(got); again.die();  // 填回来还没交又没了：还在
  const third = tab(disk, locks);
  same(await third.draft.take(), VALUES);
  third.draft.hold(VALUES); third.draft.clear();
  assert.equal(Object.keys(disk).length, 0);
});

test('别的标签页正在拍照：不当成丢了的单', async () => {
  const disk = store(), locks = new Set(), page = tab(disk, locks);
  page.draft.during(uploader(), () => VALUES);
  const other = tab(disk, locks);
  assert.equal(await other.draft.take(), null);
  other.draft.clear();  // 没占着的删不掉别人的
  assert.equal(Object.keys(disk).length, 1);
});

test('换公司、换人、过了一小时都不填，不越积越多', async () => {
  const disk = store(), locks = new Set(), clock = {now: 1e12};
  for (const lost of [{company: 'CO-2'}, {clock: {now: 1e12 + 3600e3}}]) {
    const page = tab(disk, locks); page.draft.hold(VALUES); page.die();
    assert.equal(await tab(disk, locks, lost).draft.take(), null);
    assert.equal(Object.keys(disk).length, 0);
  }
  const page = tab(disk, locks); page.draft.hold(VALUES); page.die();
  const other = tab(disk, locks, {user: 'b@x', clock});
  assert.equal(await other.draft.take(), null);
  clock.now += 3600e3 + 1;
  other.draft.hold(VALUES);  // 存自己的时候顺手清掉别人过期的
  assert.equal(Object.keys(disk).length, 1);
});

test('浏览器不让存：和没有这个功能一样', async () => {
  const full = {getItem: () => null, removeItem() {}, setItem() { throw new Error('QuotaExceededError'); }};
  const page = tab(full, new Set()), box = uploader();
  page.draft.during(box, () => VALUES);
  assert.equal(page.draft.held(), false);
  box.close();
  assert.equal(await page.draft.take(), null);
});

test('存着的那份跟着表单走：删了图再被回收，带回的是删过的；关掉之后不再存', async () => {
  const disk = store(), locks = new Set(), page = tab(disk, locks);
  let now = {...VALUES, attachments: ['F1', 'F2']};
  page.draft.hold(now); page.draft.follow(() => now);
  now = {...VALUES, attachments: ['F2']}; page.draft.refresh(); page.die();
  same((await tab(disk, locks).draft.take()).attachments, ['F2']);
  const other = tab(disk, locks); other.draft.hold(now); other.draft.follow(() => now); other.draft.clear(); other.draft.refresh();
  assert.equal(Object.keys(disk).length, 0);
});

test('别的标签页在另一家公司拍照：这边打开新建不删它的', async () => {
  const disk = store(), locks = new Set(), page = tab(disk, locks, {company: 'CO-B'});
  page.draft.during(uploader(), () => VALUES);
  assert.equal(await tab(disk, locks).draft.take(), null);
  assert.equal(Object.keys(disk).length, 1);
});

test('接上取值办法时不立刻再存：明细还没铺好', async () => {
  const disk = store(), locks = new Set(), page = tab(disk, locks);
  page.draft.hold(VALUES); page.draft.follow(() => ({lines: []})); page.die();
  same(await tab(disk, locks).draft.take(), VALUES);
});

test('不是这一页的不填、也不删', async () => {
  const disk = store(), locks = new Set(), page = tab(disk, locks);
  page.draft.hold({page: 'line/A'}); page.die();
  assert.equal(await tab(disk, locks).draft.take(values => values.page === 'new'), null);
  same(await tab(disk, locks).draft.take(values => values.page === 'line/A'), {page: 'line/A'});
});

test('采购、销售整页打包：空着的格、没勾的、读不懂的数都原样带着，只读与按钮不带', () => {
  const {p} = tab(store(), new Set());
  p.trade = {NUMBER_FIELDS: ['qty', 'discount']};
  const form = fields => { const dict = Object.fromEntries(Object.entries(fields).map(([name, [value, df = {}, typed]]) => [name,
    {df: {fieldname: name, fieldtype: 'Data', ...df}, get_value: () => value, $input: {val: () => typed ?? value}}]));
    return {fields_dict: dict, get_value: name => fields[name][0]}; };
  const state = {form: form({doc_no: ['A-1'], due_date: [null], is_paid: [0, {fieldtype: 'Check'}], system_no: ['PE1', {read_only: 1}], upload: ['', {fieldtype: 'Button'}], entry_choice: ['x']}),
    lines: [{form: form({description: ['d'], qty: [0, {fieldtype: 'Float', reqd: 1}, ''], vat_rate: [null, {fieldtype: 'Float'}, ''], wht_rate: [0, {fieldtype: 'Float'}, '0'],
      discount: [null, {fieldtype: 'Currency'}, ''], stock_in: [0, {fieldtype: 'Check'}]})}], attachments: [{file: 'F1'}],
    request_id: 'r1', entry_mode: 'manual', busy: true, follow_department: {state: () => ({department: 'D', from: 'W'})}};
  same(p.form_draft.pack(state, 'new', 'stock_in'), {page: 'new', doc: {doc_no: 'A-1', due_date: '', is_paid: 0, attachments: [{file: 'F1'}],
    lines: [{description: 'd', qty: null, vat_rate: null, wht_rate: 0, discount: '', stock_in: 0, item_type: 'service'}]}, kept: {request_id: 'r1', entry_mode: 'manual'}, followed: {department: 'D', from: 'W'}});
});

test('放回弹窗：默认值还在校验的那一格等它落定再放，空着的数字格放 null（成本不变成 0、改过的分类不变回去）', async () => {
  const {p} = tab(store(), new Set());
  const set = [], fields_dict = {category: {df: {fieldtype: 'Link'}, inside_change_event: true}, default_cost: {df: {fieldtype: 'Currency'}}, note: {df: {fieldtype: 'Data'}}};
  setTimeout(() => { set.push('校验完'); fields_dict.category.inside_change_event = false; }, 60);
  await p.form_draft.put({fields_dict, set_value: async (key, value) => { set.push([key, value]); }}, {category: 'B', default_cost: '', note: '', gone: 1});
  same(set, [['default_cost', null], ['note', ''], '校验完', ['category', 'B']]);  // 别的格不陪着等
});

test('放回弹窗：分类校验失败、一直没回来的都不卡住，单价照放，分类放回人选过的', async () => {
  for (const stuck of [true, false]) {  // 默认值的校验没回来；人选过的那个校验没回来
    const {p} = tab(store(), new Set()), set = [], shown = [];
    const category = {df: {fieldtype: 'Link'}, inside_change_event: stuck, set_input: value => shown.push(value)};
    await p.form_draft.put({fields_dict: {category, unit_price: {df: {fieldtype: 'Currency'}}},
      set_value: (key, value) => { set.push([key, value]); return key === 'category' ? new Promise(() => {}) : Promise.resolve(); }}, {category: 'B', unit_price: 99}, 60);
    same(set, stuck ? [['unit_price', 99]] : [['category', 'B'], ['unit_price', 99]]);
    same([category.value, category.inside_change_event, shown], ['B', false, ['B']]);
  }
});

test('服务端说的原因原样给人看，说不清的才用通用那句（D-164）', () => {
  const frappe = {pearnly: {}, session: {user: 'a@x'}, utils: {}}, said = text => ({_server_messages: JSON.stringify([JSON.stringify({message: text})])});
  vm.runInNewContext(source, {frappe, __: text => text, strip_html: text => text.replace(/<[^>]*>/g, '')});
  assert.equal(frappe.pearnly.erp_upload_failure(said('<b>This photo</b> could not be read')), 'This photo could not be read');
  for (const error of [undefined, {}, {_server_messages: 'oops'}, said('')]) assert.equal(frappe.pearnly.erp_upload_failure(error), 'Could not store this document');
});

test('点「摄像头」/ 选文件那一下就存，不等退到后台：整个浏览器被杀时，切走那一刻写的来不及落盘（D-183）', async () => {
  const run = () => { const timers = [], disk = store(), on = {}, page = {hidden: false, open: true, addEventListener: (name, fn) => { on[name] = fn; }, querySelector: () => (page.open ? {} : null)};
    const frappe = {pearnly: {current_company: () => ({name: 'CO-1'})}, session: {user: 'a@x'}};
    vm.runInNewContext(source, {frappe, navigator: {}, localStorage: disk, Date: {now: () => 1e12}, setTimeout: fn => { timers.push(fn); }, $: () => ({}), document: page, window: {addEventListener() {}}});
    const input = Object.assign(new EventTarget(), {type: 'file'});
    return {disk, page, input, later: () => timers.splice(0).forEach(fn => fn()), draft: frappe.pearnly.photo_draft('in'), click: (target = input) => on.click({target}), kept: () => Object.keys(disk).length,
      hide: hidden => { page.hidden = hidden; on.visibilitychange(); }}; };
  const one = run(); one.draft.away(() => VALUES);
  one.click({type: 'button'}); assert.equal(one.kept(), 0);           // 别的按钮不算
  one.click(); assert.equal(one.kept(), 1);                            // 还没切走就已经存下
  same(await tab(one.disk, new Set()).draft.take(), VALUES);           // 这时整个浏览器没了：下次填得回来
  one.hide(true); one.hide(false); one.input.dispatchEvent(new Event('change')); assert.equal(one.kept(), 0);  // 好好回来了就删
  one.click(); one.input.dispatchEvent(new Event('cancel')); assert.equal(one.kept(), 0);  // 没切走就取消（电脑、相机没开起来）也删
  one.click(); one.hide(true); one.hide(false); assert.equal(one.kept(), 1);  // 授权框一收、相机还没打开时页面会闪回来一下：文件框没给结果，先留着
  one.hide(true); one.later(); assert.equal(one.kept(), 1);            // 相机开着：到时候也不删
  one.hide(false); one.input.dispatchEvent(new Event('change')); assert.equal(one.kept(), 0);
  one.click(); one.hide(true); one.hide(false); one.later(); assert.equal(one.kept(), 0);  // 有的浏览器取消了不说：回来过一会儿还没结果就删
  one.click(); one.hide(true); one.hide(false); one.input.dispatchEvent(new Event('change')); one.click(); one.later();
  assert.equal(one.kept(), 1);                                         // 上一次留下的计时不动接着又点的这一次
  const slow = Object.assign(new EventTarget(), {type: 'file'}); one.click(slow);  // 相机开得慢又点一次：前一个框迟到的「取消」不动后一次
  one.input.dispatchEvent(new Event('cancel')); assert.equal(one.kept(), 1); slow.dispatchEvent(new Event('cancel')); assert.equal(one.kept(), 0); one.click();
  one.input.dispatchEvent(new Event('cancel')); one.page.open = false; one.click(); assert.equal(one.kept(), 0);  // 不是上传框里的
  const two = run(); let reason = 'first';                             // 库存、采购、销售：上传框一打开就存，点的那一下按此刻的值再存
  two.draft.hold(VALUES); two.draft.follow(() => ({...VALUES, reason})); reason = 'later';
  two.click(); same((await tab(two.disk, new Set()).draft.take()).reason, 'later');
  two.input.dispatchEvent(new Event('cancel')); assert.equal(two.kept(), 1);  // 上传框还开着：留到框关掉
});

test('弹窗登记的：上传框开着、退到后台才存，好好回来就删；没开上传框、弹窗已关的不存', async () => {
  const disk = store(), on = {}, page = {hidden: false, open: true, addEventListener: (name, run) => { on[name] = run; }, querySelector: () => (page.open ? {} : null)};
  const frappe = {pearnly: {current_company: () => ({name: 'CO-1'})}, session: {user: 'a@x'}};
  vm.runInNewContext(source, {frappe, navigator: {}, localStorage: disk, Date: {now: () => 1e12}, setTimeout, $: () => ({}), document: page, window: {addEventListener: (name, run) => { on[name] = run; }}});
  const draft = frappe.pearnly.photo_draft('in'), kept = () => Object.keys(disk).length;
  const hide = hidden => { page.hidden = hidden; on.visibilitychange(); };
  draft.away(() => VALUES);
  hide(true); assert.equal(kept(), 1); hide(false); assert.equal(kept(), 0);
  page.open = false; hide(true); assert.equal(kept(), 0); hide(false);
  page.open = true; on.pagehide(); assert.equal(kept(), 1); hide(false); assert.equal(kept(), 0);
  const first = draft.away(() => VALUES), second = draft.away(() => ({...VALUES, reason: 'page'}));  // 弹窗转整页：弹窗的关闭事件晚到
  first(); hide(true); assert.equal(kept(), 1); hide(false);
  second(); hide(true); assert.equal(kept(), 0); hide(false);
  draft.hold(VALUES); draft.follow(() => ({...VALUES, reason: 'later'})); hide(true); hide(false);  // 填回来的：来回切不删，存的是此刻的值
  assert.equal(kept(), 1); same((await tab(disk, new Set()).draft.take()).reason, 'later');
});

test('删附件：已经不在了当删成', async () => {
  const calls = [], run = found => { const frappe = {pearnly: {}, session: {user: 'a'}, db: {get_value: async () => ({message: found})}, call: async args => { calls.push(args.args.name); }};
    vm.runInNewContext(source, {frappe}); return frappe.pearnly.drop_upload('F1'); };
  await run({}); assert.deepEqual(calls, []); await run({name: 'F1'}); assert.deepEqual(calls, ['F1']);
});
