# 没有票号的票：各选各的对方档，采购照写 Express（2026-12-22）

分支 `pearnly/party-no-number-1222`，叠在 `pearnly/prod-errors-1222-9906dd` 上，归下一批。

## 一、同税号几个对方档：逐张问、各记各的

- 定因：答案的键是「方向｜税号｜票号｜名称」，没有票号的几张撞成一个键，第二张不出题，改一张其余跟着变。
- 修法：没有票号时用这张票自己的记录号作键（`choices.ticket_fields`）。Cowork 录入页、LINE、CC 直写与代录、只写金额的答案、ERP 无票号采购同一条路。有票号的不变。

## 二、采购的收据、简式税票、付款凭证没有票号也写账（行为变化）

- 原来：一律停在 `low_confidence:invoice_no_missing`。判级处取不到票种，全当完整税票要票号；11-12 覆盖表 D-5 已定「采购缺发票号不拒收、REFNUM 留空」，Cowork 服务端一直没跟上。
- 现在：这三种票照写，Express 的发票号栏（REFNUM）留空。完整税票、票种没读出来的、其他票种照旧要票号；缺供应商、缺金额照旧拦。
- 依据：原生赊购单 17%、现购单 50% 没有发票号（D-5 只读统计）；一套长期手工录入的测试账套，赊购无税 62%、含税 46% 留空，留空是人工的常见写法。
- 销售不放开：票面号就是写进 Express 的单号，电脑端没有它就拒收（`companion/src/companion/sales_adapter.py`）。要放开得改 CC 桌面版并发版。
- 自动推的重复分流：没有票号的改比同对方税号、同单据日期、同含税额，撞上就留给人。人推照旧不查不拦。

## 同类核对

- 判级只有 `express_rules/push/preflight._grade` 一处：Cowork 网页、LINE、CC 直写、CC 代录、定时任务共用，一起变。
- ERP：采购单自己有系统单号，写进 REFNUM 的是它；不受影响，原有写法，与 D-5「留空」不同。
- MR.ERP：票号是它导入的必填项，不动。
- 回读比对：没有推过票号就不比这一栏（`readback.diff`），不会误报。

## 检查

见流程 `cowork.party.no-number`、`tests/test_party_several_gate.py`、`tests/test_cowork_express_preflight.py`、`tests/test_cowork_da_tiers.py`、`tests/test_cowork_da_automation.py`。没有写进真的 Express（实验栈没有电脑来领），真机待测。
