// 采购 / 销售网页表单的到期日算不算这张票的（12-23，D-01；规则见 docs/work/2026-12-22-ocr-b2.md 第 3.5 节）。
// 真页面提交看见的在流程 erp.purchase.due-date；这里跑「带不带 due_given」；换文件再识别在 test-form-printed-values.cjs。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const desk = 'apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/';
const read = name => fs.readFileSync(desk + name, 'utf8');

{
	const [, given] = read('purchase-form.js').match(/\.\.\.\((.+) \? \{due_given: 1\} : \{\}\)/);
	const sent = (doc, due, shown) => Boolean(new Function('doc', 'values', 'state', `return ${given};`)(doc, { due_date: due }, { due_shown: shown }));
	assert.equal(sent({ due_given: 1 }, '2027-01-14', '2027-01-14'), true, 'a document whose own due date was read');
	assert.equal(sent({}, '2026-12-23', '2026-12-23'), false, 'the form default');
	assert.equal(sent({}, '2027-01-14', '2026-12-23'), true, 'someone typed it');
	assert.equal(sent({}, '', '2026-12-23'), true, 'someone cleared it: the mark goes, nothing is sent');
	// 判不出的（任务记录写明）：填的恰好等于默认那天 → 当默认；旧单没有标记、「修改」时没动 → 当默认，动了就算
	assert.equal(sent({ due_date: '2026-12-30' }, '2026-12-30', '2026-12-30'), false, 'an old document amended without touching it');
	assert.equal(sent({ due_date: '2026-12-30' }, '2027-01-14', '2026-12-30'), true);
	// 识别之后按什么比：票面的到期日过了核对的比打开时的值（算给了的）；抄到但判为不合理的比它自己（没改过就不算）；没读到的回到打开时的值
	const [, shown] = read('purchase-form.js').match(/state\.due_shown = (result\.due_date && .+);\n/);
	const after = (result, value) => new Function('result', 'form', 'due_opened', `return ${shown};`)(result, { get_value: () => value }, '2026-12-23');
	assert.equal(after({ due_date: '2027-01-14', printed_due: '2027-01-14' }, '2027-01-14'), '2026-12-23');
	assert.equal(after({ due_date: '2028-01-14' }, '2028-01-14'), '2028-01-14');
	assert.equal(after({}, '2026-12-23'), '2026-12-23');
	console.log('form due date: ok');
}
