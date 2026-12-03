# 2026-12-03 收款金额正负号两处原有问题

来源：共享笔记「11-30 · CC 收款减项负号跟进（pearnly/collection-offset-followup a59690882）code-review 记下的原有问题」前两条。
分支 `pearnly/collection-sign-fixes`，基线 `origin/main` 5409d7603。没有新增、改动界面文案。

## 1. ERP 网页收款：发票行负数被静默丢掉

- 现象：「销售 → 收款」点开草稿，发票行（不是抵减单）填负数，保存时这一行被 `> 0` 过滤掉，不提示；新建弹窗把发票行的负数悄悄取绝对值。
  同类：草稿编辑弹窗多种方式（Express）的转账填负数（抵减大于发票、转账退给客户，原生 RE0000035，服务端 11-28 起已收）也被 `> 0` 丢掉，
  服务端再按「没说怎么退」改成退现金。新建弹窗 11-28 已改，编辑弹窗漏改。
- 原生记法与服务端：Express RE 的发票行没有负数；减项 / 定金是 ARRCPIT 抵减行（RECTYP 5 / 0），RCVAMT 记正数、单头净额 = 发票 − 抵减。
  服务端 `collection.contracts.check` 每张发票按 `money(allow_zero=False)` 收，负数回 `AMOUNT_INVALID`，网页接口经 `frappe.throw` 弹「请输入有效金额」，什么都不改。
- 修法：两个弹窗交回同一口径 `p.collection_invoices` / `p.collection_methods`（`public/desk/collection-new.js`）：抵减单按正数交；发票行照填的交（负数由服务端拒并说出那句）；
  空着 / 0 的不交；多种方式照填的交（负数转账退款照交，别的负数由服务端拒）。MR.ERP 单格（`methods.single`）仍只交正数，没动（见未验证项）。
- 验证：`node --test tests/test-erp-collection-sign.cjs`（跑真实的两个 desk 文件；修前第 1、3 条失败），
  `tests/test_erp_collection.py` `WebCreate.test_a_negative_invoice_row_is_refused_with_the_sentence_and_nothing_changes`（服务端口径）。

## 2. CC 引导：分摊题没带合计时合计不带正负号

- 现象：`frontend/assistant/src/lib/guide-run.ts` `splitTotal` 回退分支用 `sumMinor`，勾了抵减单（选项 `negative`）会加上而不是扣掉。
  全仓同类：服务端 `pearnly_core/assistant/guide/run.py` `_split_total`（选项函数没给 `total` 时引擎自己加）同样不带符号。
  收款引导服务端自己给 `total`（`collection/guide.py`），目前两处都不受影响；别的声明不给 total 就会错。
- 修法：页面回退改用 `signedSumMinor`（带上那一题的选项；已答的题按键找本卡同名题）；服务端 `_split_total` 按那一题此刻的选项（按码取）把 `negative` 的行减掉。
  分摊题自己的各行合计（`guide-inputs.tsx` 第 136 行、`splitRemainder`）是收款方式，本来只收正数，不改。
- 验证：`tests/test_cc_guide_run_ui.py`（splitTotal 带符号、抵过头为负、已答题；修前 700.00 ≠ 500.00 失败），
  `tests/test_cc_guide_run.py` `PageFieldTests.test_the_total_takes_off_rows_whose_option_is_negative`（修前 700.00 ≠ 501.00 失败）。

## 未验证项

- 没在实验栈 / 测试机上点过：网页收款草稿编辑填负数发票行看弹出那句、转账填负数退款保存；新建弹窗发票行填负数。
- 共用件 `assistant` 命中（`scripts/check-impact.py`）：只跑了离线用例，清单里的 manual 入口没实测。
- MR.ERP 单格方式（`methods.single`）填负数仍被 `> 0` 丢掉（两个弹窗一致，原有）：MR.ERP 净额为负本来写不进去（`collection.mrerp.prepare` 回 ONE_METHOD），
  放开要先核 MR.ERP 退款的原生记法，另排。
