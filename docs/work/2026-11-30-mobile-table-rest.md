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
