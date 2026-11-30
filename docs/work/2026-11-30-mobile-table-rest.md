# 手机表格第二步：其余表格接同一套（11-30，分支 pearnly/mobile-table-rest，叠在 pearnly/mobile-table-columns 098b340d7 上）

第一步（43 个共用列表入口 + 盘点明细）见 `docs/work/2026-11-30-mobile-list-scroll.md`；口径不变：手机上与电脑同列同序、表格内容区（连表头）
左右滑、文本列换行不截断、数字 / 金额 / 日期 / 状态不换行；页面「…」菜单「Select Columns」勾显示 / 冻结并按人记住；不用长按、不做卡片、
不加额外效果；三个产品共用一套（`table-columns.js` + `p.table`）。主会话批准范围与顺序 A → E → C → B；不做 CC 引导卡、`/assistant` 里的表、
管理后台、可编辑的原生 Grid。只改显示，不碰取数、分页、权限、服务端。

## A. 其余 `p.table` 表格与直接 `new DataTable`
- 共用件 `p.table`（`pearnly_core/public/desk/product.js`）：手机宽度上**每一张** `p.table` 都走第一步的手机版式（`phone_layout`：列宽按内容、
  文本列最多约 7.5 字宽并折行、逐行高度、`fixed` 版式由表格自己横滑、表格高度随行数收短），不再只限带 `pick` 的表；只有给了 `pick` 的再挂
  「Select Columns」并按人记住。电脑宽度不变。`p.table_pick` 返回它那一项菜单（页面按视图显隐用）。
- 页面里的表（挂「Select Columns」、按人记住）：
  - ERP 公司页「存货差异」（`company.js`，scope `pearnly-company:stock-differences`，doctype ERP Company）；
  - ERP / Cowork 任务管理「表格」视图（`work.js`，scope `pearnly-work:table`，doctype ERP / Cowork Work Card；自定义字段列的键 = `field:<字段名>`；
    「Select Columns」只在表格视图显示，切到看板 / 我的任务 / 日历收起）。
- 只做横滑 + 换行、不挂选列、不记（弹窗或与页面主表同页的小表）：库存「查看」收发存弹窗（`stock-card.js`）、盘点「单品记录」弹窗与「各区进度」小表
  （ERP / Cowork `stocktake.js`；各区进度同页已有盘点明细的「Select Columns」，页面菜单一页只挂一项，所以不挂）、任务管理「已归档」弹窗三张表、
  Cowork 上传批次表（`intake-upload.js`，与上传页同页）、物料按台期初弹窗（`products.js`）、盘点录入的序列号表（`stocktake-entry.js`）。
- 「各区进度」小表手机上以前只留三列（去掉盘点人、`ratio` 版式）：改为与电脑同四列；盘点人一格补上转义。
- 两处直接 `new frappe.DataTable`（物料按台期初、盘点录入序列号）改走 `p.table`（同一套排序、列头菜单、手机版式），文本格转义。

## E. 报表（盘点差异看板）
- 不改代码：`query-report/ERP Stock Count Variance` 的 `onload` 直接跳到 `pearnly-stock-count/<单号>`（盘点工作台，`erp_stock_count_variance.js`
  「Historical bookmarks enter the same two-level workbench」），用户看到的就是第一步已接好「Select Columns」的盘点明细表，报表自己的表格不显示；
  「收发存汇总」在本仓不是 query-report（库存卡汇总是共用列表，第一步已覆盖）。

## ADR-007 登记（本步新增的自定义）
- 无新增自定义样式 / 手势：`p.table` 手机版式、选列对话框、冻结均沿用第一步已登记的做法；任务管理表格视图按视图显隐「Select Columns」用原生菜单项的 `hide` 类。

## 顺手修的第一步缺陷
- 手机上的 `p.table` 点列头排序后，虚拟列表把滚动区高度改回它自己算的数（实测 71px → 700px），横向滚动条掉到弹窗 / 一屏底下：
  `per_row_heights` 每次画行后按当次行高重新收短。流程判据补上「排序后滚动条仍贴最后一行」。

## A 验证（基线 0d410358e，本机实验栈 pearnly-mtr-lab，线上镜像 4b5dec8b）
- 新流程：`erp.work.table-scroll`、`cowork.work.table-scroll`（表格视图 + 已归档弹窗，电脑 + 手机）、`erp.table-dialogs-scroll`（收发存弹窗、盘点单品记录弹窗，电脑 + 手机），
  共用判据 `scripts/flows/desk_table_scroll.py`。判：列与电脑同名同序、表格横滑而页面不横滑、手机上行不重叠不截字（排序后也一样）、滚动条贴最后一行（排序前后）、
  页面表的选列 / 冻结即时生效并记住、恢复默认、表格视图以外「Select Columns」收起；弹窗表不冻结、不挂选列。
- 受影响回归 47 个流程（产品地图与共用件闸门列出的 + 新流程 + 盘点明细 / 库存列表 / 收发存 / Cowork 上传）：159/159 通过（两种宽度）。
- 全闸门：只红产品地图一项（第一步登记的两条 LIFF 相机行「没测到」，预期）；候选离线 LANE EXIT 0。
- 改前 / 改后截图（375 宽）：`~/pearnly-devtools/handoff-1130/tablerest/shots-a-before/`、`shots-a-after/`。
- 真机：三星 Chrome（adb 反向端口连实验栈）任务管理表格视图、库存列表、收发存弹窗、盘点明细（换行、排序、选择列）正常，截图 `tablerest/samsung/`；
  iPhone 17e 模拟器 iOS 27 Safari 任务管理表格视图：全列、表格中部左滑横滑、标题冻结、页面不动、菜单有「选择列」，截图 `tablerest/ios/`。
- 没测到：iPhone 上 LINE 内置浏览器（要真 iPhone）；公司页「存货差异」（要接了 Express 且有差异的公司，实验栈没有，靠共用 `p.table` 与表格视图同一接法）；
  物料按台期初弹窗、盘点录入序列号表、Cowork 上传批次表（只换成共用 `p.table`，未单独起流程）。

真机记录 | erp.scan.line.stocktake.liff-camera | 2026-12-01 | 4b16a5f51 | 三星 SM-A146P LINE | 通过 | 富菜单「盘点」→ LIFF 打开盘点单 → 开始盘点 → 相机授权 → 扫测试码认出物料 → 录数（集成分支 pearnly/train-1201 挂测试机1；与合入头只差测试工具提交 e12929446，产品代码相同）
真机记录 | cowork.scan.line.stocktake.liff-camera | 2026-12-01 | 4b16a5f51 | 三星 SM-A146P LINE | 通过 | 同 ERP（富菜单「库存盘点」）

## C. 只读明细（`transactions.js` 共用件）
- `p.trade.lines(t, {readonly: true})`（已提交的入 / 出 / 调拨 / 物料调整单查看、收银小票查看）不再给原生 Grid，给一个 HTML 格；
  弹窗打开后 `p.trade.show_lines(form)` 用共用 `p.table` 画只读表（等宿主挂进页面再建表，否则表格组件插样式表报 insertRule）。
- 列 = 原来那行的全部内容：物料（品名 · 分类特性 · 入出库带内部编码，同原格式）、仓库（按行选仓时）、数量、单位、单价 / 成本，销售类再加折扣、税率；
  原来点行展开才看到的单位、折扣、税率直接成列。电脑上按原生 `ratio` 版式 3 : 2 : 1 : 1 : 2 : 1 : 1（同原来明细表的栏宽比例）；手机走 `p.table` 手机版式。
- 可编辑的原生 Grid（新建 / 草稿的明细、收款发票表、批量编辑）不动。没有新文案。
- 验证：新流程 `erp.readonly-lines-scroll`（已提交入库单查看 + 收银小票，电脑 + 手机：同列同序、横滑、长名折行不截、排序、不是 Grid、不冻结）；
  受影响 17 个流程 61/61 通过；全闸门只红产品地图那一项（预期）；候选离线 LANE EXIT 0。截图：`tablerest/shots-c-before/`、`shots-c-after/`。
- 没测到：出库 / 调拨 / 物料调整的只读查看没单独起流程（同一个共用件、同一个调用点 `stock-entry.js`）。

## B. 自写 `<table>` 外加横滑容器
- 收发存二级明细页（`stock-card.js` 两层表头 11 列的 `p.ledger_table`，两处画表都包）与 Cowork 对账提问弹窗的证据表（`recon.js`）外面包原生 Bootstrap `.table-responsive`，
  表本身不改；手机上表格自己左右滑、页面不横滑，电脑铺满不变。Cowork 对账结果的明细表 / 汇总表本来就在自己的滚动区（`.pearnly-recon-scroll`），不动。
- 已知：收发存表头「数量 / 单价」在手机窄列里逐字折行（表本身没改，任务书口径只加容器）。
- 验证：新流程 `erp.stock-card.scroll`（两种宽度：包了容器、两行表头 11 列与合计在、页面不横滑、手机上表格能滑、电脑不出横滑）；
  受影响 8 个流程（收发存 3 + 对账 4 + 弹窗表）28/28；闸门只红产品地图那一项（预期）；候选 LANE EXIT 0。截图 `tablerest/shots-b-before/`、`shots-b-after/`。
- 没测到：对账提问弹窗的证据表（要造出对账提问，未单独起流程；对账 4 个流程回归通过）。

## code-review（medium，范围 801c9c6e4..7b8454440 即本步全部提交）
| 发现 | 真问题 | 修了 | 说明 |
|---|---|---|---|
| 4 | 4 | 4 | ① 刚打开的弹窗里马上画 `p.table`（按台期初弹窗）弹窗还没挂进页面，表格组件插样式表报 insertRule、表格空着 → `p.table` 先等宿主挂上（实验室浏览器复现并验证修好）；② `show_lines` 的有限等待并进 `p.table`；③ 只读明细没有单价 / 成本时显示 ฿0 → 留空；④ 公司页存货差异选列重画不拆旧表 → 先 destroy |
修后整条受影响回归见下。
- 修后整条（A + B + C 受影响的 65 个流程，新 / 旧数据 × 电脑 / 手机）：222/222 通过；全闸门只红产品地图那一项（两条 LIFF 相机行「没测到」，预期，真机步骤单 `~/pearnly-devtools/handoff-1130/手机表格-LIFF相机真机步骤.md`）；候选离线 LANE EXIT 0。
