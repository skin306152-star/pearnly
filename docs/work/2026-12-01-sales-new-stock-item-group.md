# 2026-12-01 销售单「新建库存品」开始前问存货科目组

分支 `pearnly/sales-new-stock-item-group-09303b`，基线 origin/main `66ef1956a`。主会话 12-01 审定评估后施工。

## 现象与原因

12-01 部署后真机（testerp，LINE 销售）：发票含新物料 →「全部新建并出库」→ 出卡 → 保存约 28 秒后回「失败 · 请先为此账套选择存货科目组」。

共用判据 `express_rules/push/stock_acc_group.new_item_group` 判「这张有要新建的库存品」只认进货的库存行 `stock_item`；
销售的库存行是 `stock_sale`（`sales_mapper`），永远判成没有 → 不带组、不出题 → CC 桌面版按众数组建档，众数组不合格就在写账时停
（`STOCK_ACC_GROUP_UNFIT`）。出处 0c4891a39（11-19），线上原有，不是 12-01 那批的回归。

## 影响评估（短）

- 改法：`common` 增 `ITEM_MODE_STOCK_SALE`（与 `ITEM_MODE_STOCK` 并列）和 `STOCK_ITEM_MODES`；`new_item_group` 认两种；`sales_mapper`
  改从 `common` 导入常量（名字不变）；`common._STOCK_MODES`、`choices.apply_to_payload` 两处改用同一常量（行为不变）。
- 入口：ERP `prepare.new_stock_group`（LINE 销售开始前判定 `erp.line.postback.precheck`、CC 直写、网页提交、代录都经 `prepare`）；
  Cowork 推送 `service.prepare` / `_planned`（开始前判定 `precheck_source`、LINE 卡片保存 `card_save`）。全部调同一个 `new_item_group`，一处改全生效。
- 上下游：CC 桌面版销售侧已认载荷 `stock_acccod`（`sales_adapter` → `dbf_sales` → `stock_sale` 建档用它），不改 `companion/`，不发 CC 版。
- 文案：0 新增，沿用进货那套问法（同一题 `stock_group`、同一记法按账套记住）。
- 管钱底线：不变；只是开始前问 / 带组，不改写账规则与映射。
- 62 套离线回放：不需要（映射与写账规则不变）。
- 同类（按类）：全仓查只认一种库存 item_mode 的判断 → Cowork `push/native/completion.created_stock_count` 只数 `stock_item` 新建，
  单独一个提交改（见下）。进货 `mapper` 的 `ITEM_MODE_STOCK` 判断是进货专用，不动。

## Cowork 新建库存品计数（单独提交）

`created_stock_count` 在写账成功回执里数「这张新建了几件库存品」，加到连接上的库存品总数（`stock_effects.apply` → `catalog_fingerprint.stock_master_count`）。
- 改前：销售「新建并出库」建的库存品（回执 `line_modes` 里 `mode=stock_sale, created=true`）不计 → 零库存主档的账套第一次靠销售建了库存品后，
  服务端仍以为 0 件，零主档那一档（`resolve_stock_acc_group`）一直用到下一次心跳刷新总数才翻成「已有库存品」那一档。
- 改后：两种库存行的新建都计，零主档判断在这张写成功时当场翻，与进货一致。
- 单测：`tests/test_cowork_created_stock_count.py`（改前销售新建不计、改后计）；旧仓对照脚本 `scripts/cowork-ack-effects-source-parity.py` 登记这处有意变化。

## 验证

- 单测：共用层（`test_cowork_stock_acc_group_choice.SaleNewItemGroupTest`、`test_cowork_express_preflight`）、ERP prepare
  （`test_erp_write_precheck.NewStockGroup`、`test_erp_express_direct` 销售端到端含「记住后第二张不再问」）、Cowork 开始前判定
  （`test_cowork_push_fixed` 选择项视图销售变体）。旧代码下新增用例失败、新代码通过。
- 流程格 `cc.operator.stop-choice` 加销售变体（S1 销售 4 格）。
- 真机步骤单：`~/pearnly-devtools/handoff-1201/销售新建库存品-真机步骤.md`（LINE 销售必测，只用测试账套）。

## 证据（11c3f69f3）

- 本地全闸门 exit=0；候选三车道 offline / flow / snapshot 均 LANE EXIT 0（生产镜像 42503ce942f3；flow 7 组、snapshot 6 组），固定栈跑完 down -v 回读 0。
- GitHub Flows run 46607441306：5 条流程 6/6 通过，含 `cc.operator.stop-choice [new / desktop]`（含 S1 销售 4 格）、`erp.cc.operator.intake.sales`。
- code-review（medium）：发现 2，真问题 2（均为小问题），已修（a4425d9c0）。
