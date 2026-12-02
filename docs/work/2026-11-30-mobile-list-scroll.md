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

## 主会话看截图后的修正（11-30 晚，分支 pearnly/mobile-table-columns）
- 冻结列太宽：手机上冻结列合计上限改为滚动区 40%（电脑仍 60%，`table_columns.room`）。列表名称列固定 32vw、名称折两行（超出省略号）；
  `p.table` 带 `pick` 的表在手机上把冻结列按比例收进 40%，行高改为两行字（48px），冻结列折两行。375 宽右边一屏看到两到三列。
- 表头计数压列标题、表头与行不齐：手机上行 / 表头右区不再钉在右边（跟在最后一列后面）、行右区与表头同宽、行线左右留白挪到行上，与表头灰底对齐。
- 横向滚动条离表格远：列表结果区手机上改为「最多铺到分页之上、行少时随行收短」（`set_result_height`，并去掉原生 `.result` 的 200px 最小高）；
  `p.table` 手机上滚动区高 = 行数 × 行高（最多仍是框架的「屏高 − 260px」）。滚动条贴着最后一行。
- 冻结的列头比别的列头高一截、压住第一行（框架行高 35px、格子按表格行高画）：带选列的表列头随表头那行高。
- 流程断言补上：冻结列合计 ≤ 40%、计数不压列标题、表头与行同宽、滚动条贴着最后一行、冻结列头与其它列头同高。
- 截图（375 宽，12 件物料、两仓、带内部编码 / 条码、两件负库存；盘点中 / 已结束各一份）：`~/pearnly-devtools/handoff-1130/listscroll/shots-fix1/`。

## 手机上文本列换行（11-30 晚用户：「手机端太长的字段建议换行，这样能给出多一点位置显示其它字段」）
- 判类在共用模块（`table_columns.kind`）：列声明 `wrap: true / false` 优先；否则按 DocType 字段类型（Data / Link / Text 类 = 文本；Int / Float / Currency / Date / Select / Check 等 = 短列）；
  字段不在 DocType 里（页面算出来的列、`p.table` 的列）看本页的值：全是数字、金额、日期或空 = 短列，否则文本。不按列名写死。
- 手机宽度：文本列宽 = 本页最长内容，最多约 7.5 个字宽（`text_width`），放不下折行（`overflow-wrap: anywhere`，长编码也能折），不出省略号；短列按内容宽、不换行；
  名称列（冻结）完整折行（去掉前一版的两行省略）。表头与各行同一宽度。电脑宽度不变。
- 列表（`list.js` phone_column_widths）：行本来就随内容变高。
- `p.table`（`product.js` phone_layout）：表格组件的行是虚拟滚动（hyperlist）按行高绝对定位画的。hyperlist 本身支持逐行高度（行高给数组），
  表格组件只是把选项 `cellHeight` 原样交给它：手机上按与表格相同的结构（行 → 格 → 内容）量出每行高度，作为数组传入；排序 / 筛选后行序变了，
  只包这一张表实例的 `bodyRenderer.renderRows`，每次画行前按行序重排高度数组（不改组件原型、不改组件源码）。ADR-007 登记：原因 = 用户要长文本完整换行
  且不能让所有行按最高那行一起变高；验收范围 = 盘点明细（ERP / Cowork，盘点中 / 已结束）手机宽度的显示、排序、选列。
- 冻结列右边的列间距（原生列表 `margin-right`）用底色盖住，滑过去的列不再在缝里露出一截。
- 截图（加三件超长名称 / 编码的物料，375 宽）：`~/pearnly-devtools/handoff-1130/listscroll/shots-fix2/`（库存页改前 / 打开 / 右滑 / 选列 / 选完，盘点中与已结束同四张，盘点改前两张）。

## 不改（第二步评估）
管理后台（原生 Desk 列表，不用这个共用件）；表单 / 弹窗里的原生子表 Grid；其余 `p.table` 表格（收发存、工作台、公司页、上传）；单据详情明细；CC 引导卡表格；报表页（原生 DataTable，本来能滑能冻，核入口一致）。

## 验证（分支 pearnly/mobile-list-scroll，基于 main 97736a807）
- 单测：test-desk-list-freeze 5（手机照电脑画全部列、默认冻结、按页 × 手机 / 电脑记住、隐藏 / 冻结的规范化、表单内列表不记、共用模块 stick 偏移）；test-desk-list-memory 13；其余用 list.js 的 node 测试全过。
- 新流程 8 格全过：erp.list.scroll.inventory / products（手机 + 电脑）/ cowork.list.scroll.team（手机 + 电脑）/ dms.list.scroll.roster、erp.stocktake.detail-scroll / .ended（手机）。
- 改前截图（车头 97736a807，手机库存页）：`~/pearnly-devtools/handoff-1130/listscroll/shots-before/`；改后：`shots-after4/`。
- 真机：三星 Chrome（adb 反向端口 + 远程调试注入实验栈会话）物料 / 库存列表横滑、名称冻结、选择列对话框正常；iPhone 模拟器（iOS 27 Safari）物料列表全列、表格中部左滑横滑、名称冻结、页面不动、没有误进详情。iPhone 上 LINE 内置浏览器没测到（要真 iPhone）。
- 已知限制：行右区按钮很宽的页（DMS 名册）冻结列宽 + 按钮区宽 > 屏宽时，滑到最右名称被带出一小截；列都宽的页（Cowork 团队）手机上按 60% 只能冻名称。
- code-review medium：5 发现，修 3（电脑端照旧不收窄、隐藏排序列取消排序、测试会话清列设置），2 小问题不改（手机名称列 40% 截断、横竖屏换份要重建列表）。

真机记录 | erp.scan.line.stocktake.liff-camera | 2026-12-01 | 4b16a5f51 | 三星 SM-A146P LINE | 通过 | 富菜单「盘点」→ LIFF 打开盘点单 → 开始盘点 → 相机授权 → 扫测试码认出物料 → 录数（集成分支 pearnly/train-1201 挂测试机1；与合入头只差测试工具提交 e12929446，产品代码相同）
真机记录 | cowork.scan.line.stocktake.liff-camera | 2026-12-01 | 4b16a5f51 | 三星 SM-A146P LINE | 通过 | 同 ERP（富菜单「库存盘点」）

## 冻结列漏字（12-01，分支 pearnly/frozen-column-fix，基于 origin/main edd4c597d）
用户 12-01 中午 iPhone（LINE 内置浏览器、Chrome）与三星截图：横滑后后面列的泰文从冻结的第一列上下露出来；选中 / 悬停行冻结格只盖一块白；
首页扣费记录的日期压到第二列、表头压第一行、右边一条竖灰条。上一批真机没看出来：测试数据只有一行，多行截图拍的是盘点明细（p.table）。

**复现**（本机实验栈 pearnly-frozen-lab，ERP 库存 6 行三种行型 + 泰文上下标、首页扣费 10 条，无头 Chrome 375 / 412 / 电脑）：
- 漏字（证实）：手机段 `product.css` 把行设 `align-items: center`，左区里的格子按内容高居中；冻结格只有自身字高（实测 27px，行高 79px），
  上下透明带里露出后面换行列的字。表头左区原生上下内边距 5px，比定高 30px 的表头高 7px，冻结列头只有 27px。
- 悬停底色（证实）：`table-columns.js` stick() 把画表那一刻的行底色写死在格子上（白）；原生悬停 / 聚焦给 `.list-row-container` 换灰底，冻结格不跟。
- 日期叠字（证实）：手机折行规则只认 `.list-subject > a.level-item`（能点开的行）；首页扣费这类不能点开的列表名称格是 `span.level-item.ellipsis`
  （list.js get_subject_element），且原生 level-item 不收缩，日期按一整行宽撑出 32vw 的格子（字右缘 163 > 格右缘 143 > 第二列左缘 153）。
- 表头压第一行、竖灰条（推断）：手机上结果区「最多一屏高」，行多时结果区自己纵向滚动、表头在里面钉顶（原生），用户在表里滚过一点；竖条是这个内层滚动条。
  静止状态下实验栈不出现。处理方式报主会话定。

**做法（只改共用件，三产品全部共用列表一起生效）**
- `product.css`：行左区随整行高（`align-self: stretch`），冻结格在左区里撑满上下（负外边距盖住左区原生上下内边距）、字仍居中（flex 居中），
  格外的一截裁掉（`overflow-x: clip`）；表头左区去掉上下内边距，冻结列头正好表头那么高；悬停 / 聚焦行的冻结格取 `--highlight-color`（同原生整行）。
  名称折行规则从 `a.level-item` 放宽到名称格里的 `.level-item`（不含勾选框），并允许收缩（`flex-shrink: 1; min-width: 0`）。
- `table-columns.js` stick()：底色写成 `var(--pearnly-frozen-fill, 平时底色)`，列间距遮盖用同一个颜色；新增可选 `base(el)`。
- `list.js`：行的平时底色取结果区的（画表那一刻正悬停的行不会被记成灰），表头取表头的。
- 电脑：默认不冻结，改前改后截图逐像素一致；冻结后同样生效。

**验证（12-01，头 9086d6ab5）**
- 新流程：erp.list.frozen.inventory（手机 + 电脑）、erp.list.frozen.home（手机 + 电脑）、cowork.list.frozen.team、dms.list.frozen.roster、erp.list.frozen.units-dialog（手机）7/7 通过；换回 origin/main 的三个产品文件再跑，这 5 条全部不通过（电脑格在冻结后不通过）。erp.stocktake.detail-scroll / .ended 加遮挡断言，新旧都通过（p.table 是 DataTable，格子本来就撑满、底色不透明）。
- 受影响流程（run.py --changed）16 流程 26/26；全闸门 exit=0；候选 offline / snapshot / flow 三车道 LANE EXIT 0；单测 test-desk-list-freeze 7/7。
- 电脑默认宽度：改前改后截图逐像素一致。
- 真机：iPhone 17 模拟器（iOS 27）Safari 库存中间 / 最右、首页扣费最左 / 最右通过。三星 Chrome / LINE、iPhone LINE 见下方真机记录（待补）。
- 首页「表头压第一行 / 竖灰条」：确认是手机结果区自带纵向滚动（表头钉顶、内层滚动条）。主会话 12-01 定去掉：`list.js` set_result_height 手机上整页列表结果区随行长、跟页面一起滚（9cdd38ee8），横滑照旧，电脑与弹窗不变；流程 desk_list_frozen 断言手机上结果区内层可滚 ≤ 1px（换回旧写法时首页为 1306px，不通过）。

共用件连带回归（check-impact：desk-list 43 入口、desk-shell 50 入口，本机实验栈 scripts/smoke/run.py --target local --diff）：通过 41、不通过 1、没测到 10。

| 入口 | 产品 | 方式 | 结果 | 说明 |
| `erp.page.home` | ERP | auto：page | 通过 | 0.7 秒 |
| `erp.page.products` | ERP | auto：page | 通过 | 0.5 秒 |
| `erp.page.inventory` | ERP | auto：page | 通过 | 0.6 秒 |
| `erp.page.stock-in` | ERP | auto：page | 通过 | 0.5 秒 |
| `erp.page.stock-out` | ERP | auto：page | 通过 | 0.4 秒 |
| `erp.page.stock-transfer` | ERP | auto：page | 通过 | 0.5 秒 |
| `erp.page.stock-adjust` | ERP | auto：page | 通过 | 0.4 秒 |
| `erp.page.stock-card` | ERP | auto：page | 通过 | 0.5 秒 |
| `erp.page.stock-count` | ERP | auto：page | 通过 | 0.5 秒 |
| `erp.page.cashier` | ERP | auto：page | 通过 | 0.5 秒 |
| `erp.page.company` | ERP | auto：page | 通过 | 0.6 秒 |
| `erp.page.warehouses` | ERP | auto：page | 通过 | 0.5 秒 |
| `erp.page.team` | ERP | auto：page | 通过 | 0.7 秒 |
| `erp.page.purchase` | ERP | auto：page | 通过 | 0.6 秒 |
| `erp.page.suppliers` | ERP | auto：page | 通过 | 0.6 秒 |
| `erp.page.sales` | ERP | auto：page | 通过 | 0.7 秒 |
| `erp.page.pos-receipts` | ERP | auto：page | 通过 | 0.5 秒 |
| `erp.page.pos-shifts` | ERP | auto：page | 通过 | 0.5 秒 |
| `erp.page.clients` | ERP | auto：page | 通过 | 0.6 秒 |
| `erp.page.tasks` | ERP | auto：page | 通过 | 0.5 秒 |
| `cowork.page.home` | Cowork | auto：page | 通过 | 1.3 秒 |
| `cowork.page.intake` | Cowork | auto：page | 通过 | 0.6 秒 |
| `cowork.page.recon-bank` | Cowork | auto：page | 通过 | 0.9 秒 |
| `cowork.page.recon-income` | Cowork | auto：page | 通过 | 0.5 秒 |
| `cowork.page.recon-vat` | Cowork | auto：page | 通过 | 0.4 秒 |
| `cowork.page.stocktake` | Cowork | auto：page | 通过 | 0.5 秒 |
| `cowork.page.work` | Cowork | auto：page | 通过 | 0.4 秒 |
| `cowork.page.team` | Cowork | auto：page | 通过 | 0.4 秒 |
| `dms.page.home` | DMS | auto：page | 通过 | 1.4 秒 |
| `dms.page.connect` | DMS | auto：page | 通过 | 0.5 秒 |
| `dms.page.records` | DMS | auto：page | 通过 | 0.5 秒 |
| `dms.page.roster` | DMS | auto：page | 通过 | 0.5 秒 |
| `erp.report.stock-count-variance` | ERP | manual | 没测到 | manual：交验收窗口按清单实测 |
| `shared.sidebar-order` | 共用 | manual | 没测到 | manual：交验收窗口按清单实测 |
| `shared.user-menu` | 共用 | offline | 没测到 | offline：交验收窗口按清单实测 |
| `erp.company-menu` | ERP | manual | 没测到 | manual：交验收窗口按清单实测 |
| `erp.detail.sales.draft` | ERP | auto：doc_detail | 通过 |  |
| `erp.detail.sales.submitted` | ERP | auto：doc_detail | 通过 |  |
| `erp.detail.sales.void` | ERP | auto：doc_detail | 通过 |  |
| `erp.detail.purchase.draft` | ERP | auto：doc_detail | 通过 |  |
| `erp.detail.purchase.submitted` | ERP | auto：doc_detail | 通过 |  |
| `erp.detail.purchase.void` | ERP | auto：doc_detail | 通过 |  |
| `erp.detail.stock-in.submitted` | ERP | auto：doc_detail | 通过 |  |
| `erp.detail.stock-out.void` | ERP | auto：doc_detail | 通过 |  |
| `erp.stock-count.switch.posted-to-active` | ERP | auto：record_switch | 没测到 | no Posted ERP Stock Count |
| `erp.stock-count.switch.active-to-posted` | ERP | auto：record_switch | 没测到 | no Posted ERP Stock Count |
| `erp.purchase.detail.not-permitted` | ERP | auto：not_permitted | 没测到 | 没配受限账号 SMOKE_USER_ERP_LIMITED |
| `erp.sales.detail.not-permitted` | ERP | auto：not_permitted | 没测到 | 没配受限账号 SMOKE_USER_ERP_LIMITED |
| `cowork.stocktake.switch` | Cowork | manual | 没测到 | manual：交验收窗口按清单实测 |
| `erp.page.collections` | ERP | auto：page | 通过 | 0.5 秒 |
| `erp.report.stock-summary-qty-sort` | ERP | auto：api_time | 不通过 | {"ok": false, "why": "refuse: erp-old.regression.localhost is not a test tenant"} |
| `shared.keyboard.erp-dialogs` | ERP | manual | 没测到 | manual：交验收窗口按清单实测 |

上表唯一「不通过」是计时探针拒跑本机实验栈站点（只认测试租户，环境原因，与本改动无关）；「没测到」10 条是人工 / 离线入口与实验栈缺数据（无已过账盘点、没配受限账号），交验收窗口。

## 冻结列改选与冻结表头（12-01 晚，同分支）
**用户可见的变化**
1. 冻结只能是从第一列起连着的几列（同表格软件的冻结）：「选择列」里名称不勾时后面各列的冻结勾不上（置灰）；取消一列，它后面已勾的一起取消；
   以前存过「只冻仓库」这种不连着的设置，打开时回到默认（手机冻名称）。原因（证实）：sticky 的格子要滑到左边缘才停住，名称不冻时仓库起点 297px、
   整表最多滑 151px，永远到不了左边缘，真机上看起来什么都没冻。对话框前后截图：`~/pearnly-devtools/handoff-1201/冻结列漏字/选择列对话框/`。
2. 冻结表头（用户 12-01：「冻结后表头正常停在顶部，不影响左右滑动」「把列和表头合并一下，冻结这个标题改一下」）：手机上「选择列」的「冻结」组
   标题改为「冻结表头与列」（用户批准改，主会话 12-01 转达；新词条 msgid `Freeze header and column`，电脑端仍显示「冻结」），第一项「表头」
   （自己的词条 `Table header`，不沿用 Frappe 的 `Header`，以免改到打印格式页眉等处）；默认不勾，与冻结列同一处存、按人按页面记住。
   勾上后页面上下滚表头停在页头下沿，左右滑与之前一样（表头仍在横滑容器里），左上角冻结格两个方向都停。电脑端不出这项、行为不变。
3. 弹窗里的列表（物料「按台记录」）：手机上默认冻结表头（不出选项、不加入口，主会话定），表头原生钉在列表区顶上、滚动条不显示；电脑不变。
4. 盘点明细这类 `p.table`：手机上表格本来就封顶高度、自己上下滚，DataTable 的表头一直在表格顶上，「选择列」里不出「表头」这一项（组标题照旧「冻结」）。

**做法（方案 C，12-01 晚主会话定）**：勾了「表头」的手机整页列表，结果区就是唯一的滚动区（照原生：上下左右都在里面滚），
高度 `calc(100dvh - 结果区上方那一段 - 分页栏)`（地址栏伸缩、转屏、安卓键盘由浏览器跟着变；上方那一段只在画表时量一次，不挂监听），
分页与「加载更多」总在屏内、页面本身不滚；表头用 Frappe 原生给列表首行的 `position: sticky; top: 0`、冻结列 sticky left，两个方向都由浏览器合成，
**没有任何滚动监听**；滚动条不显示（`scrollbar-width: none` + `::-webkit-scrollbar`）、`overscroll-behavior: none`（不带页面滚，也不出安卓撞底拉伸；12-01 三星真机：拉伸回弹那 170ms 表头发白）；表头容器铺不透明底色。
不勾时保持随页面滚（9cdd38ee8 的样子）。弹窗里的列表本来就限高自滚，手机上补上表头 sticky。
先做过「按页面滚动量用脚本平移表头」（B），三星真机快甩时表头跟不上 2–9 帧、LINE 静止差 5px，整套删掉改 C；Chrome 390 与 iOS 模拟器 Safari 原型证据：
`~/pearnly-devtools/handoff-1201/冻结表头-评估证据/方案C-*`。上午用户报的「表头压住第一行」「右侧竖灰条」不回来：流程断言滚动为 0 时第一行完整露在表头下、
看不到列表区自己的滚动条。

**文案**：新增 2（`Freeze header and column` 冻结表头与列 / ตรึงหัวตารางและคอลัมน์ / 見出しと列を固定；`Table header` 表头 / หัวตาราง / 見出し），
check-copy 新增 2、改动 0、拦截 0；组标题改名属用户批准（12-01，主会话转达），记于此。

**真机清单（交真机窗口）**：名称不勾时后面勾不上、取消一列后面一起取消、旧设置回落默认；首页扣费 / 库存勾「表头」后列表区里上下滚、快甩表头不抖不掉、
中段横滑表头跟着走、左上角格停住、表头里不透下面的字、滚动为 0 时第一行不被表头压、看不到内层竖灰条、分页 / 加载更多可达、转屏与键盘弹出后仍可达；
按台记录弹窗默认冻结表头；盘点明细表格里下滚表头不动、选择列不出「表头」。

**候选车道**：flow / snapshot 两条车道只跑 DMS 服务端 Python 测试（dms-flow-lab-init、test-dms-native-flow / recovery / state-store、
sample-verify-dms-booking-flow、test-line-usage-redis；dms-snapshot-lab-init、test-dms-manual-native、test-dms-snapshot-queue / reads / store-native），
不开浏览器、不加载 pearnly_core desk 文件，本批前端改动不影响它们（12-01 晚主会话认可不为前端改动重跑）。

## 12-02 手机三处问题（用户 12-01 晚 iPhone LINE、12-02 三星；分支 `pearnly/mobile-three-fixes`，基线 587b7b06b）

1. **折行的长列头从冻结列头格上下漏出**（证实：本机实验栈泰语公司资料页 390 宽，改前表头 49–79、税号列头的字 45–83）：原生表头那行定高
   `--list-row-height`（30px），手机上文本列的列头按列宽折成两三行，字伸出表头；冻结列头格只有表头那么高，横滑后上下各露一截。
   修：手机上表头那行随字长高（`height: auto`，原生高度作最矮），右区随行；冻结列头格本来就撑满表头行（12-01 的 `align-self: stretch`）。改后表头 43px、字都在里面。
   流程（`desk_list_frozen.py`，五个包装页共用）：「长表头」步把一列文本列的列头换成必然折行的长泰文，勾冻结表头前、后各断言一次
   「各列头的字不出表头那行、冻结列头格从字最上沿到最下沿那一竖条取不到别的列头」；旧代码两条都不过。
2. **iOS 收起键盘后页头被顶上去、拉不回来**（证实：iOS 27 模拟器 iPhone 17，仿 LINE 的 WKWebView 宿主 `~/pearnly-devtools/ios-keyboard-sim/hostapp`
   与 Safari 都复现）：iOS 弹键盘时把文档往上推（scrollY 362 / 323）露出这一格，收起时没推回去，留 34px（App 内嵌）/ 40px（Safari），页头只露 15 / 9px。
   Desk 页面在框架一屏高的 `.main-section` 里滚，人怎么划都只滚它，文档那一截回不来。共用键盘模块没参与（拦截 `scrollBy` 实测 0 次）；
   12-01 那批只改列表样式，不是那批的回归，原来就有。三星没复现（安卓 `resizes-content` 整页变矮，不推文档）。
   修（共用 `desk/keyboard.js` 第 4 条）：弹键盘前记下文档滚到哪；收起后 1.5 秒内（含收起动画与 iOS 自己再挪那一下）文档不比一屏高、却不在原处的，滚回原处；
   文档本来就长的页面（网站页、LINE 独立页）不动。模拟器三种宿主（Safari、仿 LINE inset、键盘时缩矮网页）改后收键盘 scrollY 0、页头 0–49 完整。
   无头 Chrome 里文档滚不动、模拟不出这一截，流程断言不了：单测 `tests/test-desk-keyboard.cjs` 加 3 条（一屏页回原处、长文档页不动、没动过的不碰），旧代码第一条不过。
   键盘开着的那段时间 iOS 把整页推上去、页头在屏外，是系统行为（Safari 同），没改。
3. **横屏进列表再转竖屏，手机的列设置失效、保存存成全不勾**（读码证实 + 流程复现）：列表第一次读设置后一直用缓存，在电脑宽度读到的是电脑那份
   （不冻、不勾表头），转竖屏后仍套它，保存写进手机那份。修（`list.js`）：读设置时按此刻宽度的键核对，键变了重读；显示的列不同就按新的一份重画。
   流程：手机宽度存「冻结第一列 + 表头」→ 900 宽重新进页面 → 转回 412：冻结列、表头自滚都在，「选择列」照样勾着，原样保存后、再进一次都还在；旧代码不过。
   同类路径（主会话 12-02 要求）：不重进页面只改窗口宽度（电脑窗口拖窄拖宽、分屏）走同一处，流程覆盖「宽 → 窄 → 原样保存不丢 → 再宽」两个方向；
   「选择列」对话框开着时换宽度：对话框按打开时那一份出选项，保存也存进那一份（`table-columns.js` open 把打开时的 phone 交给 on_save，
   `list.js` / `p.table_pick` 照它存），此刻画的是另一份就不动；流程「手机宽度打开、取消表头 → 拖宽保存 → 电脑那份不变、拖窄回来表头已取消」，旧代码不过。
   盘点明细这类 `p.table`：每次画都现读设置，盘点页自己有宽度监听、跨宽度重画（原来就对），流程补「拖宽不冻、拖窄冻名称」作守护；
   公司页「库存差异」表没有宽度监听，跨宽度不重画（排法与冻结停在原宽度，设置不丢、刷新即好），记为后续。
   ② 补（主会话 12-02）：键盘收起时焦点还在要键盘 / 选择器的格上（切到下一格、键盘换成下拉选择器或日期滚轮）不滚，焦点离开这类格再核；
   在这类格之间切换时「弹键盘前的位置」不改。单测加 3 条（共 6 条）。

**真机清单**：见交接 `~/pearnly-devtools/handoff-1202/手机三处问题-交接.md`。
