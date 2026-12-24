// 采购 / 销售表单换一份文件再识别（`desk/transactions.js` 的 `forget_printed`）：票面写明的付款与到期日只有票面有时识别才给，上一张读出的
// 不留给下一张——留着会当成这一张票面写的记账、写进账本（12-23）；人改过的不动。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const desk = 'apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/';
const source = fs.readFileSync(desk + 'transactions.js', 'utf8');
const [code] = source.match(/p\.trade\.PRINTED_FIELDS = [\s\S]+?\n\t\};\n/);
const [keeps] = source.match(/p\.trade\.keeps_payment = .+;/);
const p = {trade: {}};
new Function('p', code + keeps)(p);

const FILLED = ['due_date', 'is_paid', 'payment_method'];
const open = values => ({values: {...values}, get_value(key) {return this.values[key];}, async set_values(next) {Object.assign(this.values, next);}});
const read = async (form, state, result, saved) => {
	await p.trade.forget_printed(form, state, result, saved);
	await form.set_values(Object.fromEntries(Object.entries(result).filter(([key]) => FILLED.includes(key) && !p.trade.keeps_payment(key, saved))));
};
const BLANK = {due_date: '2026-12-23', is_paid: 1, payment_method: 'cash'};
const CREDIT = {due_date: '2027-01-22', is_paid: 0};

(async () => {
	let form = open(BLANK), state = {};
	await read(form, state, CREDIT);
	assert.deepEqual(form.values, {...BLANK, ...CREDIT});
	await read(form, state, {});
	assert.deepEqual(form.values, BLANK, 'the next document says nothing: back to what the form had');
	await read(form, state, {is_paid: 1, payment_method: 'transfer'});
	await read(form, state, CREDIT);
	assert.deepEqual(form.values, {...CREDIT, payment_method: 'cash'}, 'the transfer of the previous one does not stay');
	form.values.due_date = '2027-02-01'; // 人改过
	await read(form, state, {});
	assert.deepEqual(form.values, {...BLANK, due_date: '2027-02-01'}, 'what a person changed stays');
	form = open({...BLANK, due_date: ''}); state = {}; // 销售表单的到期日没有默认
	await read(form, state, CREDIT);
	await read(form, state, {due_date: null});
	assert.equal(form.values.due_date, null);
	assert.equal(form.values.is_paid, 1);
	form = open({...BLANK, is_paid: 0}); state = {}; // 草稿：识别读出已付没回填，人自己勾了已付，再识别不退回未付（12-24 审查）
	await read(form, state, {is_paid: 1}, 'PD-1');
	assert.equal(form.values.is_paid, 0);
	form.values.is_paid = 1;
	await read(form, state, {}, 'PD-1');
	assert.equal(form.values.is_paid, 1, 'a payment kept on a draft is the person\'s, not the last reading\'s');
	for (const name of ['purchase-form.js', 'sales-form.js']) {
		const text = fs.readFileSync(desk + name, 'utf8');
		const at = text.indexOf('p.trade.forget_printed(form, state, result, doc.name');
		assert.ok(at > 0 && at < text.indexOf('Object.entries(result).filter', at), name + ': before the form is filled');
	}
	console.log('form printed values: ok');
})();
