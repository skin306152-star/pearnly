# 库存单明细行的版面（2027-01-02）

来源：用户看着线上「新建入库单」弹窗的原话（经主会话）：「4功能都要整理下，那个库存卡是跟着单行物料走的，不是一个独立的在下面」「单位单位成本怎么是这样显示的呀，排序一下」「还有那个删除也是删单行嘛，应该跟着单行走嘛，全局都要整理下」。起点 `cbdca68fc4`，分支 `pearnly/stock-form-0102`。

## 做法

四种库存单（入库、出库、调拨、物料调整）的弹窗与完整页面共用一份行版面 `p.trade.lines_editor`（`transactions.js`），只改这一处：

| | 第一排 | 第二排 | 第三排 |
| --- | --- | --- | --- |
| 行上不选仓（只有一个仓的公司、调拨） | 物料、内部编码、名称或说明 | 数量、单位、单位成本 | 库存卡、（空）、删除 |
| 行上选仓（多仓） | 物料、内部编码、名称或说明 | 仓库、数量、单位 | 单位成本、库存卡、删除 |

- 一行物料里不画线（原生 `hide_border`），每行末尾收一条线，「添加明细」在所有行之后、线外面；「删除」在这一行右下角。手机叠成一列，顺序同上，「删除」靠左。
- 完整页面里原来标题、字段各缩进一层，收成一层。
- 只用原生分节、分栏和框架自带的工具类，没有新样式。

## 影响

字段含义、必填、计算、保存提交、文案、权限、存储都不变；没有迁移。量大：每行多两到三个分栏元素，没有新增请求。

同类：

| 处 | 结论 |
| --- | --- |
| 入库、出库、调拨、物料调整；弹窗、完整页面；盘点生成的调整单草稿 | 同一份行版面，一起改 |
| 采购单、销售单（`purchase-form.js`、`sales-form.js`） | 也是一条一段，各有自己的版面；这次用户说的是四种库存单，没动 |
| 录入期初（`stock-opening.js`） | 也是一条一段，「删除」在单独一节；这次没动 |
| 已提交的单、CC 引导卡 | 只读表、逐题问，没有行版面 |

## 检查（本机实验栈，2027-01-02，头 `749e2b5f3f`）

共用件 `erp-transactions` 的 31 个入口：自动 21 个全过；人工 10 个见下。受影响流程 36 条 104/104 格过，另补 11 条 36/36 格过。

| 人工入口 | 结果 | 怎么测的 |
| --- | --- | --- |
| `erp.stock-entry.stock-card` | 通过 | 同名流程，含这次版面的断言 |
| `erp.stock-in.item-scan`、`erp.stock-out.item-scan` | 通过 | 流程 `erp.stock-entry.scan`，手机宽度用假摄像头 |
| `erp.scan.pick-product` | 出库明细行通过；盘点、LINE 盘点、收银查码没测到 | 页面上两件撞码出候选、选中的填进行里；其余三处不经过这份行版面 |
| `erp.place.header` | 通过 | 流程 `erp.place.blank`、`erp.stock-out.new`、`erp.stock-transfer`、`erp.trade.line-stock` |
| `erp.products.new-dialog.opening` | 通过 | 流程 `erp.products.opening`、`erp.products.full-page-opening` |
| `erp.trade.line-stock` | 网页手动录入通过；上传识别、LINE 打开没测到 | 流程 `erp.trade.line-stock`、`erp.trade.line-stock-sales`；采购 / 销售行没改 |
| `erp.report.stock-count-variance` | 通过 | 流程 `erp.stocktake.report` |
| `erp.warehouses.express-new-hidden` | 入库单通过；采购、销售、出库、调拨与筛选里的仓库框没测到 | 接 Express、接 MR.ERP 的公司：仓库页没有「新建仓库」，入库行的仓库框打字没有新建项；没接账本的公司照旧有按钮 |
| `erp.inventory.opening.row-warehouse` | 手工录入通过；Excel 带仓库列导入没测到 | 两行（一行空着用表头仓、一行另选）预览、提交后各落各的仓；期初页没改 |

另点验：删中间一行只删那一行，段号接上，提交落库就是剩下两行；按台管理的物料不出库存卡，「删除」位置不变。

真机（三星，LINE 里打开；和物料弹窗库存卡合成一个头起的测试栈，含本分支头 `59118a427d`）：

真机记录 | erp.desk.pearnly-stock-in | 2027-01-02 | 59118a427dbd47037e7c412da4ddf21acd9b5d4c | 三星 SM-A146P · ERP-TEST · 测试机 1 | 通过 | LINE 富菜单进网页 → 入库 → 新建：一行一块，每行末尾一条线；真相机拍库存卡出缩略图；加到三行、删中间一行只少那一行；转整页两行都在，提交 IR2570-000002，读回两行、库存卡只在第一行；已作废
真机记录 | erp.desk.pearnly-stock-out | 2027-01-02 | 59118a427dbd47037e7c412da4ddf21acd9b5d4c | 三星 SM-A146P · ERP-TEST · 测试机 1 | 通过 | 同上进出库 → 新建：行版面同入库，没提交
真机记录 | erp.desk.pearnly-stock-transfer | 2027-01-02 | 59118a427dbd47037e7c412da4ddf21acd9b5d4c | 三星 SM-A146P · ERP-TEST · 测试机 1 | 通过 | 同上进调拨 → 新建：单头两个仓，行上没有仓库，没提交
真机记录 | erp.desk.pearnly-stock-adjust | 2027-01-02 | 59118a427dbd47037e7c412da4ddf21acd9b5d4c | 三星 SM-A146P · ERP-TEST · 测试机 1 | 通过 | 同上进物料调整 → 新建：行版面同入库，没提交
