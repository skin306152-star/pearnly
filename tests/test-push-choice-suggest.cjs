// 推送前「要人选的项」弹窗（public/desk/targets.js 的 express_choices_ready）：费用科目的建议排在清单最前、预选第一项，
// 但只有点「保存」才记下（科目建议 B + C，2026-10-15）。跑真实的 targets.js，框架与产品壳换成离线替身，不连站点。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

// 替身里跑出来的数组属于另一个 realm：按 JSON 比。
const same = (actual, expected) => assert.equal(JSON.stringify(actual), JSON.stringify(expected));

const source = fs.readFileSync('apps/pearnly_cowork/pearnly_cowork/public/desk/targets.js', 'utf8');
// 弹窗排法是共用层那一份（Cowork 与 ERP 同用，提问重做 12-17）：先在同一个替身里跑它
const shared = fs.readFileSync('apps/pearnly_core/pearnly_core/public/desk/choice-dialog.js', 'utf8');

// ``view`` 可以是几次回包的序列（答完一轮服务端再判出的后续题）：每查一次取下一个，取完停在最后一个
function load(view) {
  const views = Array.isArray(view) ? [...view] : [view];
  const calls = [];
  const dialogs = [];
  const p = {
    call: async (method, args, verb) => {
      calls.push({method, args, verb});
      return method.endsWith('.choices') ? (views.length > 1 ? views.shift() : views[0]) : {saved: 1};
    },
    dialog: (title, fields, label, action) => {
      const dialog = {title, fields, label, action, hidden: false, hide() { this.hidden = true; }};
      dialogs.push(dialog);
      return dialog;
    },
  };
  const frappe = {pearnly: p, show_alert() {}, msgprint() {}};
  const context = vm.createContext({frappe, __: String, console, setTimeout, window: {}, format_number: value => Number(value).toFixed(2)});
  vm.runInContext(shared, context);
  vm.runInContext(source, context);
  return {targets: p.intake_targets, calls, dialogs};
}

const ACCOUNTS = [{code: '1111-00', name: 'เงินสด'}, {code: '5310-01', name: 'ค่าไฟฟ้า'},
  {code: '5320-01', name: 'ค่าเครื่องเขียนแบบพิมพ์'}, {code: '5390-99', name: 'ค่าใช้จ่ายเบ็ดเตล็ด'}];
const SUGGESTED = [
  {code: '5320-01', name: 'ค่าเครื่องเขียนแบบพิมพ์', source: 'history', reason: 'Used on 3 documents'},
  {code: '5390-99', name: 'ค่าใช้จ่ายเบ็ดเตล็ด', source: 'name', reason: 'Account name matches'}];

// 每题的选项由服务端排好交来（建议在最前，`service.with_options`，顺序由 test_cowork_account_suggest 守）
const LISTED = [ACCOUNTS[2], ACCOUNTS[3], ACCOUNTS[0], ACCOUNTS[1]];

test('suggested accounts lead the list and the first is preselected, saved only on Save', async () => {
  const view = {needed: [{kind: 'account', subject: 'purchase|0105556012345', label: 'ศรีกรุง', suggested: SUGGESTED, options: LISTED},
    {kind: 'payment', subject: 'purchase|0105556012345', label: 'ศรีกรุง'}], options: {}};
  const {targets, calls, dialogs} = load(view);
  const ready = targets.express_choices_ready({name: 'C1'}, 'S:\\EXP69\\DN', 'H1');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(dialogs.length, 1);
  const [account, payment] = dialogs[0].fields;
  assert.equal(account.default, '5320-01');
  same(account.options.map(row => row.value), ['5320-01', '5390-99', '1111-00', '5310-01']);
  assert.equal(account.options[0].label, '5320-01 · ค่าเครื่องเขียนแบบพิมพ์');
  assert.equal(account.reqd, 1);
  assert.equal(payment.default, undefined);  // 别的项不预选
  assert.equal(calls[0].args.options, 'page');  // 长的由服务端按页给，不整张下发
  assert.equal(calls.filter(call => call.method.endsWith('save_choices')).length, 0);  // 还没点保存：什么都不记
  await dialogs[0].action({c0: '5320-01', c1: 'cash'});
  assert.equal(await ready, true);
  const saved = calls.find(call => call.method.endsWith('save_choices'));
  assert.equal(saved.verb, 'POST');
  same(JSON.parse(saved.args.items).map(item => [item.kind, item.value]), [['account', '5320-01'], ['payment', 'cash']]);
});

test('a value chosen before stays chosen and no suggestion means no preselection', async () => {
  const view = {needed: [{kind: 'account', subject: 'S', label: 'A', current: '5310-01', suggested: SUGGESTED, options: LISTED},
    {kind: 'account', subject: 'T', label: 'B', options: ACCOUNTS}], options: {}};
  const {targets, dialogs} = load(view);
  const ready = targets.express_choices_ready({name: 'C1'}, 'K', 'H1');
  await new Promise(resolve => setImmediate(resolve));
  const [first, second] = dialogs[0].fields;
  assert.equal(first.default, '5310-01');
  assert.equal(second.default, undefined);
  same(second.options.map(row => row.value), ACCOUNTS.map(row => row.code));
  dialogs[0].onhide();  // 关掉弹窗：这张票这次先不推
  assert.equal(await ready, false);
});

test('without a current value each question defaults to the server preselect, the same one as the precheck card (12-04)', async () => {
  const view = {needed: [
    {kind: 'party', subject: 'purchase|0105556012345|00000|x', label: 'X', current: '',
      options: [{code: 'S1', name: 'A'}, {code: 'S2', name: 'B'}], preselect: {value: 'S2', source: 'rule'}},
    {kind: 'account', subject: 'purchase|0105556012345', label: 'X', suggested: SUGGESTED,
      preselect: {value: '5320-01', source: 'suggested'}},
    {kind: 'account', subject: 'S', label: 'A', current: '5310-01', suggested: SUGGESTED,
      preselect: {value: '5320-01', source: 'suggested'}}], options: {accounts: ACCOUNTS}};
  const {targets, dialogs} = load(view);
  targets.express_choices_ready({name: 'C1'}, 'K', 'H1');
  await new Promise(resolve => setImmediate(resolve));
  const [party, account, chosen] = dialogs[0].fields;
  assert.equal(party.default, 'S2');
  assert.equal(account.default, '5320-01');  // 费用科目的预选就是第一条建议
  assert.equal(chosen.default, '5310-01');   // 写账规则给的当前值照旧优先
});

test('a unit the item does not have can be answered with one of its units or a typed conversion (12-23)', async () => {
  const unit = {kind: 'unit', subject: 'unit|sales|P1|โหล', label: 'Tea', current: '', existing: true,
    options: [{code: 'ชน', name: 'ชิ้น'}, {code: 'พค', name: 'แพ็ค × 7'}, {code: 'per', name: '1 ชิ้น = ? โหล', entry: {input: 'number', min_exclusive: '0'}},
      {code: 'factor', name: '1 โหล = ? ชิ้น', entry: {input: 'number', min_exclusive: '0'}}]};
  for (const [values, value] of [[{c0: 'factor', c0_number: 12}, 'factor:12'], [{c0: 'per', c0_number: 2}, 'per:2'], [{c0: 'พค'}, 'พค'], [{c0: 'factor'}, 'factor:']]) {
    const {targets, calls, dialogs} = load([{needed: [unit], options: {}}, {needed: [], options: {}}]);
    const ready = targets.express_choices_ready({name: 'C1'}, 'K', 'H1');
    await new Promise(resolve => setImmediate(resolve));
    const [pick, number] = dialogs[0].fields;
    same(pick.options.map(row => row.label), ['ชน · ชิ้น', 'พค · แพ็ค × 7', '1 ชิ้น = ? โหล', '1 โหล = ? ชิ้น']);
    assert.equal(pick.default, undefined);  // 不预选
    assert.equal(number.fieldtype, 'Float');
    assert.equal(number.depends_on, number.mandatory_depends_on);  // 选了「填换算」才出、才必填
    assert.match(number.depends_on, /\["per","factor"\]\.includes\(doc\.c0\)/);
    await dialogs[0].action(values);
    assert.equal(await ready, true);
    same(JSON.parse(calls.find(call => call.method.endsWith('save_choices')).args.items).map(item => item.value), [value]);
  }
});

test('the service input VAT basis is asked with its two fixed choices, not the chart (12-04)', async () => {
  const view = {needed: [{kind: 'service_vat', subject: 'purchase|0105556012345', label: 'X',
    options: [{code: 'accrual'}, {code: 'cash_basis'}], current: '', preselect: {value: 'accrual', source: 'rule'}}],
  options: {accounts: ACCOUNTS}};
  const {targets, dialogs} = load(view);
  targets.express_choices_ready({name: 'C1'}, 'K', 'H1');
  await new Promise(resolve => setImmediate(resolve));
  const [field] = dialogs[0].fields;
  same(field.options.map(row => row.value), ['accrual', 'cash_basis']);
  assert.equal(field.options[1].label, 'cowork.choice.cash_basis');
  assert.equal(field.default, 'accrual');
});

// 12-17 真机 A1：同税号两个供应商档选完，才判得出这家要问服务品进项税口径；原来保存后直接推，两张停成 `choice_needed:service_vat`，
// 要再点一次提交。现在答完一轮再查一遍，后续题同一次接着问完
const PARTY = {kind: 'party', subject: 'purchase|0107544000043', record_subject: 'purchase|0107544000043|doc:H1', label: 'HomePro',
  options: [{code: 'S1', name: 'A'}, {code: 'S2', name: 'B'}]};
const SERVICE_VAT = {kind: 'service_vat', subject: 'purchase|S2', label: 'HomePro'};
const field_values = dialog => dialog.fields.filter(field => /^c\d+$/.test(field.fieldname || '')).map(field => field.fieldname);

test('a question that only shows up after the first answers is asked in the same submit, then the push goes on', async () => {
  const {targets, calls, dialogs} = load([{needed: [PARTY], options: {}}, {needed: [SERVICE_VAT], options: {}}, {needed: [], options: {}}]);
  const ready = targets.express_choices_ready({name: 'C1'}, 'K', 'H1', '', {batch: new Map()});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(dialogs.length, 1);
  await dialogs[0].action({c0: 'S2'});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(dialogs.length, 2);  // 第二轮：服务品进项税口径
  same(field_values(dialogs[1]), ['c0']);
  same(dialogs[1].fields.find(field => field.fieldname === 'c0').options.map(row => row.value), ['accrual', 'cash_basis']);
  await dialogs[1].action({c0: 'cash_basis'});
  assert.equal(await ready, true);
  const saved = calls.filter(call => call.method.endsWith('save_choices')).map(call => JSON.parse(call.args.items).map(item => [item.kind, item.subject, item.value]));
  same(saved, [[['party', 'purchase|0107544000043|doc:H1', 'S2']], [['service_vat', 'purchase|S2', 'cash_basis']]]);
  assert.equal(calls.filter(call => call.method.endsWith('.choices')).length, 3);  // 每答完一轮再查一遍，没题了才交推送
});

test('closing the follow-up dialog leaves the ticket unpushed and marks it closed', async () => {
  let closed = false;
  const {targets, dialogs} = load([{needed: [PARTY], options: {}}, {needed: [SERVICE_VAT], options: {}}]);
  const ready = targets.express_choices_ready({name: 'C1'}, 'K', 'H1', '', {batch: new Map(), closed: () => { closed = true; }});
  await new Promise(resolve => setImmediate(resolve));
  await dialogs[0].action({c0: 'S1'});
  assert.equal(closed, false);  // 存下后收起不算关掉
  await new Promise(resolve => setImmediate(resolve));
  dialogs[1].onhide();
  assert.equal(await ready, false);
  assert.equal(closed, true);
});

test('a question the server returns again after it was answered is not asked twice in one submit', async () => {
  const {targets, dialogs} = load({needed: [SERVICE_VAT], options: {}});
  const ready = targets.express_choices_ready({name: 'C1'}, 'K', 'H1', '', {batch: new Map()});
  await new Promise(resolve => setImmediate(resolve));
  await dialogs[0].action({c0: 'accrual'});
  assert.equal(await ready, true);  // 没收下的交推送照常判（停成需人工、说原因），不在这里反复弹
  assert.equal(dialogs.length, 1);
});

test('a second ticket of the same batch reuses the counterparty answer and still gets its follow-up asked', async () => {
  const batch = new Map([['K|purchase|0107544000043', 'S2']]);
  const second = {...PARTY, record_subject: 'purchase|0107544000043|doc:H2'};
  const {targets, calls, dialogs} = load([{needed: [second], options: {}}, {needed: [SERVICE_VAT], options: {}}, {needed: [], options: {}}]);
  const ready = targets.express_choices_ready({name: 'C1'}, 'K', 'H2', '', {batch});
  await new Promise(resolve => setImmediate(resolve));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(dialogs.length, 1);  // 对方档照用这次答过的，不弹；服务税口径接着问
  same(dialogs[0].fields.find(field => field.fieldname === 'c0').options.map(row => row.value), ['accrual', 'cash_basis']);
  await dialogs[0].action({c0: 'accrual'});
  assert.equal(await ready, true);
  same(JSON.parse(calls.find(call => call.method.endsWith('save_choices')).args.items).map(item => item.value), ['S2']);
});

// 12-22：多仓账套一百多个仓、同税号很多对方档：长的不分哪种题都到服务端按页搜，不能只剩预选那几项；短的照旧全列
test('a long warehouse, department or party question is searched too, a short one lists every option', async () => {
  const kept = [{code: 'W001', name: 'หลัก'}];
  const {targets, dialogs} = load({needed: [
    {kind: 'location', subject: 'a', label: 'L', preselect: {value: 'W001'}, options: kept, choice_token: 'T'},
    {kind: 'party', subject: 'purchase|1', label: 'P', options: [{code: 'V1', name: 'A', branch: '00002'}, {code: '__new__', name: ''}], choice_token: 'T2'},
    {kind: 'department', subject: 'd', label: 'D', options: [{code: 'D1', name: 'x'}, {code: 'D2', name: 'y'}]}], options: {}});
  targets.express_choices_ready({name: 'C1'}, 'K', 'H1');
  await new Promise(resolve => setImmediate(resolve));
  const [place, party, department] = dialogs[0].fields;
  assert.equal(place.fieldtype, 'Autocomplete');
  assert.equal(typeof place.search_rows, 'function');
  assert.equal(place.default, 'W001');
  assert.equal(typeof party.search_rows, 'function');
  same(party.options.map(row => [row.value, row.label]), [['V1', 'V1 · A · 00002'], ['__new__', 'cowork.choice.new']]);
  assert.equal(department.fieldtype, 'Select');
  same(department.options.map(row => row.value), ['D1', 'D2']);
});
