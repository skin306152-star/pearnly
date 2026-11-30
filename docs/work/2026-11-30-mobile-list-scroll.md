# 手机列表横滑 + 冻结列（11-30，分支 pearnly/mobile-list-scroll，基于 train-1130）

## 起因与口径
- polymer 租户反馈：手机上库存列表每行只见名称 / 仓库 / 单位，看不到结存、内部编号、条码。
- 用户 11-30 定：不做两层卡片；按网页端真实效果，内容区可左右滑动，长按任意列冻结，三个产品所有列表共用。
- 主会话转用户默认口径：① 手机默认冻结「勾选框 + 名称」，电脑默认不冻结；② 可同时冻结多列，冻结列总宽超过结果区 60% 时新冻结的不生效；③ 按「本人 × 页面 × 手机 / 电脑」记在 User Settings。字号不变；红绿底色等新显示效果不做。
- 11-30 晚用户改口：不要长按（手机长按是复制、单击是排序）、不要过度设计；岳父要「客户自己选显示哪些列」。改为：列表页面菜单「Select Columns」→ 原生对话框里勾「显示」「冻结」，选列与冻结一次解决，不引入新手势；名称列总显示。
- 评估全文：`~/pearnly-devtools/handoff-1130/手机列表横滑-评估.md`（主会话已批）。

## 原因
产品列表（`pearnly_core/public/desk/list.js`）借原生 `frappe.views.ListView`（Frappe 16.33.0）的渲染：手机上非名称列加 `hidden-xs`（list_view.js:771 / :1026）、第 3/4 列挤进 `mobile-layout`（:855）、手机不量列宽（:1066）；我们的 `resize_list` 在手机把行最小宽度压成 100%。

## 做法（只改共用件 list.js / product.css）
- 手机照电脑画全部列：`get_left_html` 调原生时按电脑走（不进 mobile-layout）、`get_column_html` 一律 show_in_mobile；表头去掉列上的 `hidden-xs`；行最小宽度手机也按列宽算；结果区（原生本来 `overflow-x: auto`）横滑，表头同在其中，页头 / 筛选 / 分页不动；放开 `.result` 的 overflow（否则冻结的格子贴不到结果区）；手机上行仍是一行格子（原生把左区改成 block）。
- 选列与冻结：照原生报表 Report View 的选列（`report_view.js` Pick Columns：页面菜单一项 → 原生 Dialog + MultiCheck）。页面菜单「Select Columns」→ 两组 MultiCheck「Show」「Freeze」；名称列「显示」固定勾上不可取消；没显示的列不能冻结；冻结的列合计到结果区 60% 后其余冻结项置灰（原生 disabled，不写提示）；不做拖动排序（列顺序同电脑）。保存后本页只画显示的列、冻结的列 sticky。记 User Settings 键 `pearnly-columns:<路由>:<phone|desktop>`（记隐藏的列与冻结的列，新加的列默认显示）。表单里嵌的列表不挂菜单、不记。
- 冻结列：照原生 DataTable（frappe-datatable 1.20.7 `setColumnSticky` / `setStickyColumnStyle`）——`position: sticky`，left = 左边已冻结列宽度和，不挪列；最后一列冻结列右侧一条分隔线（同 `dt-cell--sticky-last`）。
- 单击列头排序、长按复制都不动。
- 文案：沿用 Frappe 自带「Select Columns」「Show」（补日文 列の選択 / 表示），新增「Freeze」（冻结 / ตรึง / 固定）。check-copy：新增 3、改动 0、拦截 0。

## ADR-007 登记（自定义部分）
- 自定义：冻结样式（sticky 偏移计算、分隔线）与「按人记住隐藏 / 冻结的列」；入口与对话框用原生页面菜单 + Dialog + MultiCheck。
- 原因：原生 ListView 没有按人选列（List Settings 是全站的、要管理员）也没有冻结列；原生 DataTable 有冻结但整页换成 DataTable 会改电脑端外观并重接 43 个入口的勾选、点行、行按钮、服务端分页、筛选，风险大。冻结算法照 DataTable 原样。
- 验收范围：desk-list 共用件 43 个入口手机 + 电脑；新流程 4 格；三星 + iOS 模拟器真机。

## 盘点明细表（11-30 用户：「这张表手机上肯定显示不全」）
- ERP 盘点单详情 `/desk/pearnly-stock-count/<单号>` 与 Cowork 盘点页的明细表是 `p.table`（原生 DataTable 包装，product.js），不是共用列表件。
  以前手机竖屏只留 4 列、横屏 6 列（09-26 / 10-15 口径），现在各档都给电脑那套 11 列与列宽，窄屏用 DataTable `fixed` 版式由表格自己横滑。
- `p.table` 新增可选 `pick: {doctype, scope}`：按 `table-columns.js` 的选择去掉隐藏列、冻结列用 DataTable 原生 `sticky`；`p.table_pick` 挂同一个「Select Columns」。
  记忆 scope：ERP `pearnly-stock-count:detail`、Cowork `pearnly-stocktake:detail`；手机默认冻结物料名称。盘点中与已结束同一张表。
- 录数在弹窗里（点物料名 / 扫码），表里没有输入格，冻结与横滑不挡输入、不抢焦点。LINE / LIFF 盘点是对话 + 扫码，没有这张表。

## 不改（第二步评估）
管理后台（原生 Desk 列表，不用这个共用件）；表单 / 弹窗里的原生子表 Grid；其余 `p.table` 表格（收发存、工作台、公司页、上传）；单据详情明细；CC 引导卡表格；报表页（原生 DataTable，本来能滑能冻，核入口一致）。

## 验证（分支 pearnly/mobile-list-scroll，基于 main 97736a807）
- 单测：test-desk-list-freeze 5（手机照电脑画全部列、默认冻结、按页 × 手机 / 电脑记住、隐藏 / 冻结的规范化、表单内列表不记、共用模块 stick 偏移）；test-desk-list-memory 13；其余用 list.js 的 node 测试全过。
- 新流程 8 格全过：erp.list.scroll.inventory / products（手机 + 电脑）/ cowork.list.scroll.team（手机 + 电脑）/ dms.list.scroll.roster、erp.stocktake.detail-scroll / .ended（手机）。
- 改前截图（车头 97736a807，手机库存页）：`~/pearnly-devtools/handoff-1130/listscroll/shots-before/`；改后：`shots-after4/`。
- 真机：三星 Chrome（adb 反向端口 + 远程调试注入实验栈会话）物料 / 库存列表横滑、名称冻结、选择列对话框正常；iPhone 模拟器（iOS 27 Safari）物料列表全列、表格中部左滑横滑、名称冻结、页面不动、没有误进详情。iPhone 上 LINE 内置浏览器没测到（要真 iPhone）。
- 已知限制：行右区按钮很宽的页（DMS 名册）冻结列宽 + 按钮区宽 > 屏宽时，滑到最右名称被带出一小截；列都宽的页（Cowork 团队）手机上按 60% 只能冻名称。
- code-review medium：5 发现，修 3（电脑端照旧不收窄、隐藏排序列取消排序、测试会话清列设置），2 小问题不改（手机名称列 40% 截断、横竖屏换份要重建列表）。

真机记录 | erp.scan.line.stocktake.liff-camera | 2026-11-30 | 636d9748a | — | 没测到：盘点页只改了明细表的列与选列，相机 / LIFF 未动；要进集成分支由拼车窗口安排三星 LINE 真机 | 富菜单「盘点」→ LIFF 打开盘点单 → 开始盘点 → 相机
真机记录 | cowork.scan.line.stocktake.liff-camera | 2026-11-30 | 636d9748a | — | 没测到：同上（Cowork 盘点页明细表），相机 / LIFF 未动 | 同 ERP
