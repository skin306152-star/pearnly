// 要人选的题的网页弹窗共用排法（pearnly_core/public/desk/choice-dialog.js，Cowork 与 ERP 同一份，提问重做 12-17）：
// 标题 = 描述句 / 几种时「这张票有 N 项」、按描述句分节（同税号几个对方档那一节排最前）、ERP 叫物料、没有原件不放按钮。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

// 替身里跑出来的数组属于另一个 realm：按 JSON 比
const same = (actual, expected) => assert.equal(JSON.stringify(actual), JSON.stringify(expected));

const source = fs.readFileSync('apps/pearnly_core/pearnly_core/public/desk/choice-dialog.js', 'utf8');

function load() {
  const p = {};
  const __ = (text, args) => (args ? `${text}(${args.join(',')})` : text);
  vm.runInNewContext(source, {frappe: {pearnly: p}, __, window: {open() {}}, format_number: value => Number(value).toFixed(2)});
  return p.choice_dialog;
}

const doc = {number: 'IV-1', party: 'Shop', direction: 'sales', original: '/o/1'};
const item = {kind: 'item', subject: 's|i', label: 'Ice', context: {doc, line: {qty: '16', price: '11'}, ask: 'item', scope: 'party',
  why: 'choice.why.item'}};
const party = {kind: 'party', subject: 's|p', record_subject: 's|p|IV-1', label: 'Shop',
  context: {doc, ask: 'customer', scope: 'batch', why: 'choice.why.customer_several'}};
const old = {kind: 'payment', subject: 's|pay', label: 'Shop'};

test('one description is the title; several get a count title and one section each, the several-records one first', () => {
  const dialog = load();
  assert.equal(dialog.title([item], 'Express'), 'choice.why.item');
  assert.equal(dialog.title([old], 'Express'), 'Express');
  assert.equal(dialog.title([item, party], 'Express'), 'choice.manyTitle(2)');
  const fields = dialog.fields([item, party], (row, index) => ({fieldname: `c${index}`}));
  same(fields.map(row => row.fieldname || `${row.fieldtype}:${row.label || ''}`),
    ['ticket_no', 'Column Break:', 'ticket_party', 'Section Break:', 'Section Break:choice.why.customer_several', 'c1',
      'Section Break:choice.why.item', 'c0']);
});

test('a question without a description joins the section before it instead of an empty heading', () => {
  const fields = load().fields([item, old], (row, index) => ({fieldname: `c${index}`}));
  same(fields.filter(row => row.fieldtype === 'Section Break').map(row => row.label || ''), ['', 'choice.why.item']);
});

test('the question name carries what, which line and how long; ERP calls the item a material', () => {
  const dialog = load();
  assert.equal(dialog.label(item), 'choice.ask.item · Ice · 16 × 11.00 · choice.scope.customer');
  assert.equal(dialog.label(item, {erp: true}), 'choice.ask.erp_item · Ice · 16 × 11.00 · choice.scope.customer');
  assert.equal(dialog.label(party), 'choice.ask.customer · choice.scope.batch');  // 对方名已在顶部
  assert.equal(dialog.label(old), '');
});

test('a question waiting for another one shows, and is collected, only once that one is answered so', () => {
  const dialog = load();
  const account = {kind: 'account', subject: 's|i', label: 'Ice', context: {doc, ask: 'account', scope: 'party', why: 'choice.why.account_line'},
    when: {kind: 'item', subject: 's|i', value: '__expense__'}};
  const needed = [item, account], name = at => `c${at}`;
  const when = 'eval:doc.c0 === "__expense__"';
  same(dialog.depends(needed, account, name), {reqd: 0, depends_on: when, mandatory_depends_on: when});
  same(dialog.depends(needed, item, name), {});
  same(dialog.depends([account], account, name), {});  // 等的那题不在这一轮：照常问
  assert.equal(dialog.title(needed, 'Express'), 'choice.why.item');  // 没轮到的不算进项数
  const asked = value => needed.map(row => dialog.asked(needed, row, at => [value, 'left over'][at]));
  same(asked('__new__'), [true, false]);
  same(asked('__expense__'), [true, true]);
  // 整单一题等全部物料题（12-22）：都答完、有一题记费用才出；没有 value 的都答完就出
  const second = {...item, subject: 's|j'}, whole = {...account, when: {kind: 'item', subjects: ['s|i', 's|j'], value: '__expense__'}};
  const three = [item, second, whole];
  assert.equal(dialog.depends(three, whole, name).depends_on,
    'eval:doc.c0 && doc.c1 && (doc.c0 === "__expense__" || doc.c1 === "__expense__")');
  const shown = (...values) => dialog.asked(three, whole, at => values[at]);
  same([shown('__expense__', ''), shown('__new__', '__expense__'), shown('__new__', 'P-1')], [false, true, false]);
  const any = {...whole, when: {kind: 'item', subjects: ['s|i', 's|j']}};
  assert.equal(dialog.depends([item, second, any], any, name).depends_on, 'eval:doc.c0 && doc.c1');
  same([['x', ''], ['x', 'y']].map(values => dialog.asked([item, second, any], any, at => values[at])), [false, true]);
  assert.equal(dialog.depends([second, any], any, name).depends_on, 'eval:doc.c0');
  // 节也跟着出：全是没轮到的题的那一节挂同样的条件，有直接问的题的节不挂
  const fields = dialog.fields(needed, (row, index) => [{fieldname: name(index), ...dialog.depends(needed, row, name)}]);
  same(fields.filter(row => row.fieldtype === 'Section Break' && row.label).map(row => [row.label, row.depends_on || '']),
    [['choice.why.item', ''], ['choice.why.account_line', 'eval:(doc.c0 === "__expense__")']]);
});

test('the original is a secondary action only when there is an address', () => {
  const dialog = load();
  const made = [];
  const fake = {set_secondary_action_label: label => made.push(label), set_secondary_action: () => made.push('action')};
  dialog.original(fake, [old]);
  same(made, []);
  dialog.original(fake, [item]);
  same(made, ['intake.nav.original', 'action']);
  dialog.original(fake, [old], '/files/x.jpg');
  assert.equal(made.length, 4);
});

// W8（12-22）：物料一选就在同一个弹窗里接着出仓库 / 科目题。替身只做弹窗用到的那几个官方方法，条件照真的按 doc 求值。
function live_dialog(fields, first = {}) {
  const values = {...first}, titles = [];
  const dialog = {display: true, titles, fields_dict: {}, sections_dict: {}, order: [],
    add_fields(more) {
      for (const df of more) {
        if (df.fieldtype === 'Section Break') { dialog.sections_dict[`s${dialog.order.length}`] = {df, head: {on: true, toggle(on) { this.on = on; }}}; dialog.order.push(df.label || ''); continue; }
        if (!df.fieldname) continue;
        dialog.fields_dict[df.fieldname] = {df, get value() { return values[df.fieldname]; }}; dialog.order.push(df.fieldname);
      }
    },
    get_value: name => dialog.typed?.[name] ?? (values[name] || ''),
    set_values: async more => { Object.assign(values, more); },
    set_title: title => titles.push(title),
    refresh_dependency() {}, refresh_sections() {},
    pick(name, value) { values[name] = value; dialog.fields_dict[name].df.onchange?.(); },
    heads: () => Object.values(dialog.sections_dict).filter(part => part.df.label).map(part => [part.df.label, part.head.on]),
    shown: () => Object.values(dialog.fields_dict).filter(({df}) => /^c/.test(df.fieldname)
      && (!df.depends_on || new Function('doc', `return ${df.depends_on.slice(5)}`)(values))).map(({df}) => df.fieldname)};
  dialog.add_fields(fields);
  return dialog;
}
const tick = () => new Promise(resolve => setImmediate(resolve));

function follow(answers, needed = [{...item, options: []}], first) {
  const shared = load(), asked = [], name = at => `c${at}`;
  const field = (row, index) => ({fieldname: name(index), default: row.current, ...shared.depends(needed, row, name)});
  const dialog = live_dialog(shared.fields(needed, field), first);
  const live = shared.follow(dialog, needed, {name, field, fallback: 'Express', fetch: async picked => { asked.push(JSON.stringify(picked)); return JSON.parse(JSON.stringify(await answers(picked))); }});  // 每次都是新回包
  return {shared, needed, dialog, live, asked};
}
const place = {kind: 'location', subject: 's|i', label: 'Ice', context: {doc, ask: 'location', scope: 'party', why: 'choice.why.location'}};
const account_of = more => ({kind: 'account', subject: 's', label: 'Shop', context: {doc, ask: 'account', scope: 'party', why: 'choice.why.account'}, ...more});

test('picking the item brings up its warehouse in the same dialog, and an expense puts it away for the account', async () => {
  const waiting = account_of({when: {kind: 'item', subject: 's|i', value: '__expense__'}});
  const {dialog, needed, asked, live, shared} = follow(picked => (picked[0].value === '__expense__' ? [item, account_of({})] : [item, place]), [{...item}, {...waiting}]);
  same([dialog.shown(), dialog.titles.at(-1), dialog.heads().map(([, on]) => on)], [['c0'], 'choice.why.item', [false, false]]);
  dialog.pick('c0', 'P-1'); await tick();
  same(asked, ['[{"kind":"item","subject":"s|i","value":"P-1"}]']);
  same(needed.map(row => [row.kind, Boolean(row.off)]), [['item', false], ['account', true], ['location', false]]);
  same([dialog.shown(), dialog.titles.at(-1)], [['c0', 'c2'], 'choice.manyTitle(2)']);
  assert.ok(dialog.heads().every(([, on]) => on));
  same(needed.map(row => shared.asked(needed, row, at => ['P-1', '', '30'][at])), [true, false, true]);  // 收答案也照此刻的题
  dialog.pick('c0', '__expense__'); await tick();
  same(dialog.shown(), ['c0', 'c1']);  // 字段没重建：仓库收起、科目直接出
  same(Object.keys(dialog.fields_dict).filter(name => /^c/.test(name)), ['c0', 'c1', 'c2']);
  dialog.pick('c0', ''); await tick();
  same([asked.length, dialog.shown(), dialog.titles.at(-1)], [2, ['c0'], 'choice.why.item']);  // 清空回到打开时的题，不再问服务端
  same(live.picked(), []);
});

test('saving waits for the check that is still running and stays open when it brought up a question', async () => {
  let release;
  const {dialog, live} = follow(() => new Promise(resolve => { release = () => resolve([item, place]); }));
  dialog.pick('c0', 'P-1');
  const settled = live.settled();
  release();
  assert.equal(await settled, true);
  assert.equal(await live.settled(), false);  // 补出来的题答完再点「保存」：照常存
});

test('an account that stops waiting counts as a new question, and an item brought up later is followed too', async () => {
  const waiting = account_of({when: {kind: 'item', subject: 's|i', value: '__expense__'}});
  const sold = follow(() => [item, account_of({})], [{...item}, waiting]);
  sold.dialog.pick('c0', 'SV');
  assert.equal(await sold.live.settled(), true);  // 已有非库存物料也要科目：刚露出来，不能带着空科目存
  same(sold.dialog.shown(), ['c0', 'c1']);
  const second = {...item, subject: 's|j'};
  const chain = follow(picked => [item, second, ...(picked.length > 1 ? [{...place, subject: 's|j'}] : [])]);
  chain.dialog.pick('c0', 'P-1'); await tick();
  chain.dialog.pick('c1', 'P-2'); await tick();
  same(chain.dialog.shown(), ['c0', 'c1', 'c2']);
});

test('a late answer for an item since changed is dropped, a failed check leaves the dialog as it was, and a preselected item is checked at once', async () => {
  const waits = [];
  const late = follow(picked => new Promise(resolve => waits.push(() => resolve(picked[0].value === 'P-1' ? [item, place] : [item]))));
  late.dialog.pick('c0', 'P-1'); late.dialog.pick('c0', 'S-1');
  waits[1](); await tick(); waits[0](); await tick();
  same(late.dialog.shown(), ['c0']);
  late.dialog.typed = {c0: 'P'};  // 正在打字、还没选定
  assert.equal(await late.live.settled(), false);
  assert.equal(late.asked.length, 2);
  const failed = follow(async () => { throw new Error('offline'); });
  failed.dialog.pick('c0', 'P-1');
  assert.equal(await failed.live.settled(), false);
  same(failed.dialog.shown(), ['c0']);
  const ready = follow(() => [item, {...place, current: '01'}], [{...item, current: 'P-1'}], {c0: 'P-1'});
  await tick();
  same([ready.dialog.shown(), ready.dialog.get_value('c1')], [['c0', 'c1'], '01']);
});

test('a dialog without an item question is left alone', async () => {
  const {live, asked, dialog} = follow(() => [], [{...old}]);
  same([await live.settled(), asked, dialog.titles], [false, [], []]);
});

test('the unit of a new item follows its item question and stands only when New is picked', async () => {
  const goods = {...item, options: []};
  const unit = {kind: 'unit', subject: goods.subject, label: 'Box', context: {doc, ask: 'unit', scope: 'party', why: 'choice.why.unit'}};
  const waiting = {...unit, when: {kind: 'item', subject: goods.subject, value: '__new__'}};
  const {dialog, needed, shared} = follow(picked => (picked[0].value === '__new__' ? [goods, unit] : [goods]), [{...goods}, {...waiting}]);
  same(dialog.shown(), ['c0']);
  dialog.pick('c0', '__new__'); await tick();
  same(dialog.shown(), ['c0', 'c1']);                                   // 重判回来不带条件的同一题：不再多出一道
  same(needed.map(row => row.kind), ['item', 'unit']);
  same(needed.map(row => shared.asked(needed, row, at => ['__new__', ''][at])), [true, true]);
  dialog.pick('c0', 'P-1'); await tick();
  same(dialog.shown(), ['c0']);
  same(needed.map(row => shared.asked(needed, row, at => ['P-1', ''][at])), [true, false]);
  dialog.pick('c0', '__new__'); await tick();
  same(dialog.shown(), ['c0', 'c1']);
});

test('an option that also takes a number brings one number field and hands both back together', () => {
  const dialog = load();
  const entry = {input: 'number', min_exclusive: '0'};
  const unit = {kind: 'unit', subject: 'u', options: [{code: 'BOX', name: 'กล่อง'}, {code: 'per', name: '1 กล่อง = ? ชิ้น', entry},
    {code: 'factor', name: '1 ชิ้น = ? กล่อง', entry}]};
  const [number] = dialog.entry(unit, 'c0');
  same([number.fieldtype, number.fieldname, number.depends_on, number.mandatory_depends_on],
    ['Float', 'c0_number', 'eval:["per","factor"].includes(doc.c0) && !window.cur_dialog?.fields_dict?.c0?.df?.hidden_due_to_dependency', 'eval:["per","factor"].includes(doc.c0) && !window.cur_dialog?.fields_dict?.c0?.df?.hidden_due_to_dependency']);
  same(dialog.entry(item, 'c0'), []);
  assert.equal(dialog.entered(unit, {c0: 'per', c0_number: 12}, 'c0'), 'per:12');
  assert.equal(dialog.entered(unit, {c0: 'BOX', c0_number: 12}, 'c0'), 'BOX');  // 改选了不用填的：填过的数不带
  assert.equal(dialog.entered(item, {c0: 'A1'}, 'c0'), 'A1');
});

test('an item recommended for its name does not claim Express history (D-290)', () => {
  const dialog = load();
  same(['name', true, undefined].map(hint => dialog.why({hint})), ['guide.why.same_name', 'guide.why.history', '']);
});
