# CC 库存单引导卡：数量格不再标成「金额」（窗口 6，主线拼车 ERP 车 E14 发现）

分支 `pearnly/guide-qty-label`，叠在 `pearnly/cowork-ledger-labels` 之上（同改 guide-inputs.tsx，按顺序合）。

## 现象（12-03 拼车 ERP 车 E14，窗口 5）

CC 入库单卡片「物料」那一题，每行输入框标「金额」。按金额填 10，写进 69EXP\TEST 的是数量 10（PI0000002：PN00047 × 10，总值 100）。

## 查清

- **逻辑没错**：这一题每行填的就是数量（`inventory/stock_guide` 把它当 `qty` 交给 `create_entry`），单价是后面单独一题「单价」。PI0000002 写对了。
- **显示错**：这一题借用通用的「金额多选」输入（`guide-inputs.AmountsField`）：格子标「金额」（读屏标签）、提示值按两位小数金额格式、底下一行「合计」把不同物料的数量相加。
- 同类（都是数量）：ERP 出库 / 调拨 / 调整（增加、减少）/ 入库的物料题，ERP 与 Cowork 盘点的数量行。收款发票、分摊、单价是金额，不变。

## 改法

声明里数量题标 `qty: True`（`assistant.guide.declaration` 校验只许用在金额多选题），`guide.run` 题面带 `qty`，页面 `AmountsField` 按它：格子标「数量」、不出合计、提示值不按金额格式。各卡片照声明走，一处通用。

## 文案（用户 12-03 确认，原话「可以，就这样改」，经主会话转达）

| 位置 | 改前 | 改后 |
|---|---|---|
| 数量题每行输入框（读屏标签） | 金额 / จำนวนเงิน / Amount / 金額（`guide.amount`） | 数量 / จำนวน / Qty / 数量（沿用已有 `guide.qty`） |
| 数量题底下 | 「合计」一行 | 不显示 |
| 数量格提示值 | 按两位小数金额格式 | 原数 |

没有改哪条已有词条的文字（只是数量题换用已有词条），`check-copy.py` 报「改动 0」，`copy-approved.tsv` 无可登记的行；用户确认记在这里。

## 验证

- 单测：`test_cc_guide_run.PageFieldTests.test_a_qty_step_says_so_and_others_do_not`、`test_cc_guide_registry`（qty 只许金额多选）、`test_cc_guide_card.test_quantity_rows_are_labelled_quantity_without_a_total`（渲染：数量题标「数量」无合计，金额题照旧）。
- 真机：交窗口 5 拼车（CC 入库单 / 出库 / 调整 / 盘点卡：格子标「数量」、无合计；收款卡照旧「金额」+ 合计）。
