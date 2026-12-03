# 带选列的表跨手机 / 电脑宽度时重画（12-03）

- 分支 `pearnly/small-table-redraw`，基线 origin/main 5409d7603。
- 来源：12-02 B 窗口交接。

## 现象

公司页「库存差异」表（`company.js` 用 `p.table_pick` 画的带选列表格）在手机宽度和电脑宽度之间切换（转屏、拖窗口）时不重画：排法与冻结列停在原来的宽度，刷新页面才好。

## 修法

改在共用层 `apps/pearnly_core/pearnly_core/public/desk/product.js`：

- `p.table` 画带选列的表时，按 scope 记下这次是按手机还是电脑画的。
- `p.table_pick` 每张表挂一个窗口宽度监听（事件名按 scope 命名，重建时先摘掉旧的再挂新的，防抖 250ms）；只有跨过 `frappe.is_mobile()` 那条线才重画（设置不变）。页面不在前台、表还没画过、没跨线都不动；盘点页自己原有的监听先画了（已按新宽度记过），这里不重复画。
- 所有带选列的表一起受益：ERP / Cowork 的公司页库存差异、盘点明细、工作台表格。

开发检查工作流（development.yml）加一步跑新测试。

## 测试

- `tests/test-table-pick-resize.cjs`：走真实 `product.js`，同宽度类不重画、跨到手机宽度重画、停在手机宽度不再重画、回到电脑宽度重画。
- 本地：`node tests/test-table-pick-resize.cjs` 通过；`node --check product.js`、`check-architecture.py`、`check-product-map.py` 通过。

## 共用件连带回归（待逐入口实测）

`python3 scripts/check-impact.py --markdown` 输出如下；结果列全部「待逐入口实测」，尚未在测试环境点过。

命中的共用件：`desk-shell`（产品外壳与页面注册（product.js；字段说明图标 field-help.js））、`upload-box`（上传框（FileUploader 精简、照片压缩））
只改到调用方的入口：`shared.sidebar-order`、`shared.user-menu`、`erp.company-menu`、`erp.stock-count.switch.posted-to-active`、`erp.stock-count.switch.active-to-posted`、`erp.purchase.detail.not-permitted`、`erp.sales.detail.not-permitted`、`cowork.stocktake.switch`、`shared.login`、`shared.upload.take-photo`、`shared.page-head-declared`、`shared.exports`、`shared.navigation`、`shared.upload.shrink-photo`、`shared.browser-text`

要实测的入口 70 个（每行填「通过 / 不通过 / 没测到（原因）」，不能用推断代替）：

| 入口 | 产品 | 位置 | 怎么点 | 预期 | 方式 | 结果 |
|---|---|---|---|---|---|---|
| `erp.page.home` | ERP | pearnly-home | 侧栏点「pearnly-home」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `erp.page.products` | ERP | pearnly-products | 侧栏点「pearnly-products」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `erp.page.inventory` | ERP | pearnly-inventory | 侧栏点「pearnly-inventory」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `erp.page.stock-in` | ERP | pearnly-stock-in | 侧栏点「pearnly-stock-in」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `erp.page.stock-out` | ERP | pearnly-stock-out | 侧栏点「pearnly-stock-out」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `erp.page.stock-transfer` | ERP | pearnly-stock-transfer | 侧栏点「pearnly-stock-transfer」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `erp.page.stock-adjust` | ERP | pearnly-stock-adjust | 侧栏点「pearnly-stock-adjust」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `erp.page.stock-card` | ERP | pearnly-stock-card | 侧栏点「pearnly-stock-card」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `erp.page.stock-count` | ERP | pearnly-stock-count | 侧栏点「pearnly-stock-count」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `erp.page.cashier` | ERP | pearnly-cashier | 侧栏点「pearnly-cashier」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `erp.page.company` | ERP | pearnly-company | 侧栏点「pearnly-company」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `erp.page.warehouses` | ERP | pearnly-warehouses | 侧栏点「pearnly-warehouses」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `erp.page.team` | ERP | pearnly-team | 侧栏点「pearnly-team」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `erp.page.purchase` | ERP | pearnly-purchase | 侧栏点「pearnly-purchase」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `erp.page.suppliers` | ERP | pearnly-suppliers | 侧栏点「pearnly-suppliers」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `erp.page.sales` | ERP | pearnly-sales | 侧栏点「pearnly-sales」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `erp.page.pos-receipts` | ERP | pearnly-pos-receipts | 侧栏点「pearnly-pos-receipts」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `erp.page.pos-shifts` | ERP | pearnly-pos-shifts | 侧栏点「pearnly-pos-shifts」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `erp.page.clients` | ERP | pearnly-clients | 侧栏点「pearnly-clients」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `erp.page.tasks` | ERP | pearnly-tasks | 侧栏点「pearnly-tasks」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `cowork.page.home` | Cowork | pearnly-home | 侧栏点「pearnly-home」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `cowork.page.intake` | Cowork | pearnly-intake | 侧栏点「pearnly-intake」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `cowork.page.recon-bank` | Cowork | pearnly-recon-bank | 侧栏点「pearnly-recon-bank」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `cowork.page.recon-income` | Cowork | pearnly-recon-income | 侧栏点「pearnly-recon-income」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `cowork.page.recon-vat` | Cowork | pearnly-recon-vat | 侧栏点「pearnly-recon-vat」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `cowork.page.stocktake` | Cowork | pearnly-stocktake | 侧栏点「pearnly-stocktake」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `cowork.page.work` | Cowork | pearnly-work | 侧栏点「pearnly-work」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `cowork.page.team` | Cowork | pearnly-team | 侧栏点「pearnly-team」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `dms.page.home` | DMS | pearnly-home | 侧栏点「pearnly-home」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `dms.page.connect` | DMS | pearnly-connect | 侧栏点「pearnly-connect」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `dms.page.records` | DMS | pearnly-records | 侧栏点「pearnly-records」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `dms.page.roster` | DMS | pearnly-roster | 侧栏点「pearnly-roster」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 待逐入口实测 |
| `erp.report.stock-count-variance` | ERP | 盘点差异报表 | /desk/query-report/ERP Stock Count Variance（没有页面内链接，直接输地址，选一份盘点作筛选） | 筛选框可用、出报表；不带筛选时框架会跳回盘点页（原生行为） | manual | 待逐入口实测 |
| `shared.sidebar-order` | 共用 | 侧栏标题菜单 | 任一产品页 → 侧栏标题 → 侧栏顺序 → 拖动、保存、放弃 | 顺序生效，子项不重复 | manual | 待逐入口实测 |
| `shared.user-menu` | 共用 | 左下角头像：账号区（ERP 公司 / 个人信息 / 团队管理；Cowork 个人信息 / 团队管理；DMS 个人信息） | 业务页（带列表筛选）→ 点左下角 → 落账号区第一项 → 账号区里切换几项 → 再点左下角；另：直接打开账号页 → 点左下角；账号区里点业务菜单 | 进去落第一项（ERP 公司）；再点回到进去前那一页、筛选还在，侧栏是业务菜单；切换账号项不丢原页；直接打开账号页再点回首页；点业务菜单照常进那一页（11-23） | offline | 待逐入口实测 |
| `erp.company-menu` | ERP | 侧栏标题 → 公司 | 任一 ERP 页 → 侧栏标题 → 公司；>10 家出搜索；切换 | 可滚动、能搜索（名称 / 税号）、同名带分店号，切换后刷新为该公司 | manual | 待逐入口实测 |
| `erp.detail.sales.draft` | ERP | pearnly-sales 详情（草稿销售单） | 列表里点开最新一张草稿的销售单 | 详情页 / 弹窗正常打开，按钮与菜单齐全（Submit），控制台无报错（10-26：只读库位格赋值报错打断整页，冒烟以前只开列表） | auto：doc_detail | 待逐入口实测 |
| `erp.detail.sales.submitted` | ERP | pearnly-sales 详情（已提交销售单） | 列表里点开最新一张已提交的销售单 | 详情页 / 弹窗正常打开，按钮与菜单齐全（作废 trade.void；11-28 起作废统一叫「作废」），控制台无报错（10-26：只读库位格赋值报错打断整页，冒烟以前只开列表） | auto：doc_detail | 待逐入口实测 |
| `erp.detail.sales.void` | ERP | pearnly-sales 详情（已作废销售单） | 列表里点开最新一张已作废的销售单 | 详情页 / 弹窗正常打开，按钮与菜单齐全（（只读，无操作按钮）），控制台无报错（10-26：只读库位格赋值报错打断整页，冒烟以前只开列表） | auto：doc_detail | 待逐入口实测 |
| `erp.detail.purchase.draft` | ERP | pearnly-purchase 详情（草稿采购单） | 列表里点开最新一张草稿的采购单 | 详情页 / 弹窗正常打开，按钮与菜单齐全（Submit），控制台无报错（10-26：只读库位格赋值报错打断整页，冒烟以前只开列表） | auto：doc_detail | 待逐入口实测 |
| `erp.detail.purchase.submitted` | ERP | pearnly-purchase 详情（已提交采购单） | 列表里点开最新一张已提交的采购单 | 详情页 / 弹窗正常打开，按钮与菜单齐全（Amend、作废 trade.void；11-28 起作废统一叫「作废」），控制台无报错（10-26：只读库位格赋值报错打断整页，冒烟以前只开列表） | auto：doc_detail | 待逐入口实测 |
| `erp.detail.purchase.void` | ERP | pearnly-purchase 详情（已作废采购单） | 列表里点开最新一张已作废的采购单 | 详情页 / 弹窗正常打开，按钮与菜单齐全（（只读，无操作按钮）），控制台无报错（10-26：只读库位格赋值报错打断整页，冒烟以前只开列表） | auto：doc_detail | 待逐入口实测 |
| `erp.detail.stock-in.submitted` | ERP | pearnly-stock-in 详情（已提交入库单） | 列表里点开最新一张已提交的入库单 | 详情页 / 弹窗正常打开，按钮与菜单齐全（Print），控制台无报错（10-26：只读库位格赋值报错打断整页，冒烟以前只开列表） | auto：doc_detail | 待逐入口实测 |
| `erp.detail.stock-out.void` | ERP | pearnly-stock-out 详情（已作废出库单） | 列表里点开最新一张已作废的出库单 | 详情页 / 弹窗正常打开，按钮与菜单齐全（Print），控制台无报错（10-26：只读库位格赋值报错打断整页，冒烟以前只开列表） | auto：doc_detail | 待逐入口实测 |
| `erp.stock-count.switch.posted-to-active` | ERP | 库存盘点详情：页内从已过账的一份切到进行中的一份 | 打开最新一份已过账的盘点 → 同一页里切到最新一份进行中的盘点 | 页头与「⋯」菜单只有进行中该有的（结束盘点），没有上一份留下的「导出」；控制台无报错（验收 10-27） | auto：record_switch | 待逐入口实测 |
| `erp.stock-count.switch.active-to-posted` | ERP | 库存盘点详情：页内从进行中的一份切到已过账的一份 | 打开最新一份进行中的盘点 → 同一页里切到最新一份已过账的盘点 | 页头与「⋯」菜单只有已过账该有的（导出），没有上一份留下的「结束盘点」；控制台无报错（验收 10-27） | auto：record_switch | 待逐入口实测 |
| `erp.purchase.detail.not-permitted` | ERP | 采购单详情：看不到别人单的采购岗打开同事的单 | 受限账号（只有采购岗）直接打开 /desk/pearnly-purchase/<别人建的单> | 框架原生无权限页（图 + 官方文案 + 回首页），不白屏，控制台无未捕获错误（验收 10-27） | auto：not_permitted | 待逐入口实测 |
| `erp.sales.detail.not-permitted` | ERP | 销售单详情：看不到别人单的销售岗打开同事的单 | 受限账号（只有销售岗）直接打开 /desk/pearnly-sales/<别人建的单> | 框架原生无权限页，不白屏，控制台无未捕获错误（验收 10-27） | auto：not_permitted | 待逐入口实测 |
| `cowork.stocktake.switch` | Cowork | Cowork 盘点详情：页内从一份切到另一份（进行中 ↔ 已结束） | 盘点 → 打开一份已结束的 → 同一页切到进行中的；再反过来 | 页头与「⋯」菜单只有当前这份状态该有的入口，没有上一份留下的；控制台无报错 | manual | 待逐入口实测 |
| `erp.page.collections` | ERP | pearnly-collections | 侧栏「销售 → 收款」：列表翻页、筛选、搜索、点开一笔看发票与凭证、导出；页头「新建」弹窗（公司、客户搜索、发票表格、方式）提交；点开草稿改并保存、撤回；打开 pearnly-collections/<记录> 与旧地址 pearnly-my-collections/<记录> | 收款岗位与管理员打开出内容（不是无权限页），新建提交即放行、草稿存好版本 +1、撤回后状态已撤回；只有销售岗位的是无权限页、接口 403；旧地址转到同一笔；控制台无报错 | auto：page | 待逐入口实测 |
| `shared.home.topup-proof` | 共用 | 首页 → 充值 → 上传凭证 | 首页账本 → 充值 → 上传转账凭证 | 只剩「我的设备 / 相机」，上传成功 | manual | 待逐入口实测 |
| `erp.products.image-upload` | ERP | 物料图片 | 物料新建 / 详情 → 图片上传 | 上传成功、显示缩略图 | manual | 待逐入口实测 |
| `erp.inventory.opening-upload` | ERP | 期初导入 | 库存 → 录入期初 → 上传模板 | 按当前公司认商品，导入成功 | manual | 待逐入口实测 |
| `erp.stock-count.upload` | ERP | 盘点上传 / 凭证照片 | 库存盘点 → 上传表；录入里拍凭证（电脑选图 / 拍照，手机 LINE 盘点页拍照） | 导入成功；凭证照片先压缩、存进统一原件层（本机只留登记）、挂到这条记录，最多 5 张；别人上传的文件挂不上 | manual | 待逐入口实测 |
| `erp.purchase.original-upload` | ERP | 采购新建上传原件识别 | 采购 → 新建 → 上传原件 | 识别后填表（付费识别，冒烟不跑真识别） | manual | 待逐入口实测 |
| `erp.sales.original-upload` | ERP | 销售新建上传原件识别 | 销售 → 新建 → 上传原件 | 同采购 | manual | 待逐入口实测 |
| `cowork.intake.upload` | Cowork | pearnly-intake/new 上传 | 录入 → 新建 → 上传图片 / PDF | 直传或经服务器上传成功、预览可缩放（付费识别冒烟不跑） | manual | 待逐入口实测 |
| `cowork.stocktake.upload` | Cowork | 盘点上传 / 凭证照片 | 库存盘点 → 上传表；录入里拍凭证 | 导入成功；凭证照片保存 | manual | 待逐入口实测 |
| `cowork.recon.upload` | Cowork | 对账上传两边文件 | 银行 / 收入 / 销项税对账 → 上传两边 | 上传成功、开始对账 | manual | 待逐入口实测 |
| `cowork.work.attachments` | Cowork | 任务管理附件 | 任务管理 → 卡片 → 附件上传 | 上传成功、可下载 | manual | 待逐入口实测 |
| `shared.upload.take-photo` | 共用 | 上传框「拍照」（电脑） | 任一上传框（物料图片、充值凭证、盘点凭证）→ 拍照 | 电脑上相机打不开时给第 3 步提示，不是通用报错 | manual | 待逐入口实测 |
| `erp.products.import-upload` | ERP | 物料 → Excel 导入 | 物料 → Excel 导入 → 选择文件（只收 .xlsx、≤5MB，本机文件、不给拍照）→ 导入 | 上传框正常、只收 xlsx，解析入库条数正确；下载模板正常 | manual | 待逐入口实测 |
| `erp.stock-in.attach` | ERP | 入库单附件（图片、PDF、拍照） | 入库 → 新建（弹窗或整页）→ 附件区「Attach」选图 / 拍照 / PDF → 提交；打开已提交的单再加一张；草稿删一张 | 照片先压缩、存进统一原件层，挂到单上能打开；已提交只能加不能删，作废的单不再加；每张单最多 10 个；别人上传的文件挂不上 | manual | 待逐入口实测 |
| `erp.stock-out.attach` | ERP | 出库单附件（图片、PDF、拍照） | 出库 → 新建（弹窗或整页）→ 附件区「Attach」选图 / 拍照 / PDF → 提交；打开已提交的单再加一张 | 同入库单附件；只有出库能力的岗位能往出库单挂 | manual | 待逐入口实测 |
| `shared.login` | 共用 | 登录 / 退出 / 改密码 | OIDC 登录、退出（不出确认页）、改密码；CC 对话页登录 | 登录跳回原页；退出直接回登录；改密码后别的会话失效 | manual | 待逐入口实测 |
| `shared.page-head-declared` | 共用 | 三产品所有产品页、个人页、ERP 盘点差异报表的页头（右上角按钮、菜单、下拉、图标）与框架路由 | 三产品各用租户管理员、普通员工、带 System Manager 的管理员、无岗位账号登录，逐页打开（自动冒烟的 page 探针每页都核）；直接输框架地址（/desk/contact、/desk/dashboard、/desk/file、/desk/report、/desk/workspace、/desk/user、别人的 /desk/user/<账号>、本产品各 DocType 原生列表）；按 Ctrl+K / Ctrl+G / Shift+/ / Shift+T / Shift+Ctrl+G；个人页改一项保存；在站点上给业务账号加 System Manager | 框架地址都换成产品首页（不渲染、不留回退），产品页、本人个人页、ERP 盘点差异报表照常打开；页头只有登记过的入口（data-pearnly-declared），个人页只有「保存」，不出原生「权限」「创建用户电子邮件」「密码」和「…」菜单；全局快捷键只有声明的 Ctrl+S；本人保存个人页角色不变；业务账号加 System Manager 被拒 | manual | 待逐入口实测 |
| `shared.exports` | 共用 | 首页账本导出 / 大数据量后台导出 / CC 附件 | 首页 → 账本 → 导出明细（三产品各一次）；大量导出等提示后自动下载；CC 对话附件下载 | 文件名正确、能打开；1 小时后过期 | manual | 待逐入口实测 |
| `shared.navigation` | 共用 | 侧栏与菜单（三产品） | 各产品侧栏分组 / 平铺项（ERP「任务管理」单独一项）、用户菜单、主档链接、个人排序、收银台页按公司显示、团队页菜单权限 | 与 main 相同 | manual | 待逐入口实测 |
| `shared.upload.shrink-photo` | 共用 | 上传大照片自动压缩 | Cowork 录入、ERP 采购 / 销售新建上传 >2400px 的手机照片 | 长边压到 2400、JPEG 0.92；PDF / 表格不动 | manual | 待逐入口实测 |
| `shared.browser-text` | 共用 | 共用外壳 | 任一页面 | 同上 | manual | 待逐入口实测 |
登记表完整：63 个共用件、225 个入口。

