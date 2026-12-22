// 销售单表单打开时「已付款」勾不勾（`desk/sales-form.js`）：存过的单按收款状态；还没存、但带着付款状态打开的（LINE 卡「编辑」）
// 照带来的；空白新单默认已付。12-22 三星真机：LINE 选「未付」，编辑页勾着「已付款」，直接提交会把未收款记成已收。
// 页面上真打开看见的在流程 erp.line.sales-several。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const source = fs.readFileSync('apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/sales-form.js', 'utf8');
const [, expression] = source.match(/const paid = (.+);/);
const paid = new Function('doc', `return ${expression};`);
assert.equal(paid({}), 1, 'a blank new document starts as paid');
assert.equal(paid({ is_paid: 0 }), 0, 'opened with Unpaid');
assert.equal(paid({ is_paid: '0' }), 0);
assert.equal(paid({ is_paid: 1 }), 1);
assert.equal(paid({ name: 'SAL-1', payment_status: 'paid' }), 1);
assert.equal(paid({ name: 'SAL-1', payment_status: 'unpaid', is_paid: 1 }), 0);
assert.equal(paid({ name: 'SAL-1', payment_status: 'partial' }), 0);
assert.ok(source.indexOf('is_paid: paid') > source.indexOf('Object.entries(doc)'), 'the decided value is the last one written');
console.log('sales form paid: ok');
