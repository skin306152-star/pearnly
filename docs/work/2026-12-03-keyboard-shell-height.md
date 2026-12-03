# 手机键盘收起后页头被遮（外壳高度跟随可见区）＋ CC 手机横屏键盘 —— 任务记录

主线总表第 10 条（12-03 并入窗口 6 的 #6「CC 手机横屏键盘」）。分支 `pearnly/keyboard-shell-height`，基线 origin/main 8cc7980d0。评估见同目录 `2026-12-03-keyboard-shell-height-评估.md`（主会话 12-03 审定）。

## 改动

| 提交 | 内容 |
|---|---|
| e9fdd7eff | `desk/keyboard.js` 第 5 条：触屏设备键盘没弹起时把 `innerHeight` 写进 `--pearnly-page-height`、根元素挂 `pearnly-page-fit`；`product.css` 让手机 Desk 的 `.main-section`、侧栏按它定高（框架原为 `100vh`）。收起时焦点还在格上跳过的拉回记 `pending`，焦点离开或可见区回整屏时再核。底稿之外修一处：再核后清 `pending`（否则之后回整屏会多开一次 1.5 秒拉回窗口，把人自己拉的文档拉回）。单测按 12-02 iPhone 录屏回放 + pending 两条。 |
| 57b19cf82 | `cc.keyboard` 流程加手机横屏（宽 800 走电脑布局、键盘后可见区 150）：首页与已有对话输入框整块可见、聚焦。 |
| 5ad745224 | review：双指放大时不重算外壳高（iOS innerHeight 随放大后的可见区变）；补单测（修前不过）。 |
| （本提交） | 12-03 iPhone 录屏后：打字的格（输入框、多行框）聚焦着而键盘已收起时照常滚回原处；「不滚等失焦」只留给下拉选择框与日期类（主会话 12-03 批，改 12-02 3f8f07c71 的规矩）。单测：收起不失焦滚回、录屏回放、切下一格不滚、选择器不滚与待核。 |
| （本提交） | 12-03 三星 LINE S3（窗口 5）：键盘开着时外壳仍锁在收键盘前的 731、可见区只剩 421，票面日期格被摆到贴顶分区导航底下。改为键盘弹起期间撤掉 `pearnly-page-fit`，外壳回到框架 `100vh`（安卓随键盘缩、iOS 不缩，与改之前一样），收起再按可见高套上。单测加安卓一条；`cowork.keyboard.intake` 加上方日期格 `date_raw` 探针（无头 Chrome 复现不出锁高，新旧都过，留作覆盖）。模拟器（仿 LINE 宿主）：弹键盘时类撤掉、外壳 748（= 框架 100vh）；失焦后 `sy0 doc714 shell714 hd0`。 |

无文案、无数据、无服务端改动。

## 12-03 iPhone 录屏（testcowork，Cowork 车 7da006c34 + 读数浮层，17:26）

- 只录到百度收起键那种收法；收起后焦点一直在备注格（页面时间 27.56 → 44.70）。
- 帧 12.5s 起到结束：`sy34 ih734 vv734@0 doc768/734 ms-34 hd-34 shell734 var734px`，页头被 LINE 标题栏挡住。外壳已跟到 734，但这台 LINE 平时就是 html 高 734、可见高 768（键盘前 16.35 已是 `ih768 doc768/734`），外壳缩后文档仍 768，模块按 12-02 规矩等失焦、一直不拉回。
- 结论：光靠外壳跟随不够，改为键盘收起即拉回（上表最后一行）。模拟器复现不了这种收法（本机 Xcode 无 Simulator.app，工具切不了软键盘），新代码在仿 LINE 宿主上普通聚焦 / 失焦读数：平时 `sy0 ih748 doc748 shell748 hd0`，失焦后 `sy0 doc714 shell714 hd0`；待用户复录两种收法。帧与截图 `~/pearnly-devtools/handoff-1203/keyboard-shell/frames1726/`。

## CC 手机横屏键盘（并入项）模拟器阶段：没复现（已被下文「三星 Chrome 真机复现，已修」取代）

- iOS 模拟器 iPhone 17 横屏、仿 LINE 宿主：键盘弹起后可见区约 50（`vv 50@216`），输入那一行在键盘上方、能打字；下面的公司条被键盘上方工具条盖住（系统控件）。
- 无头 Chrome 模拟安卓 resizes-content，宽 800：可见区 150 时首页输入框 29..74、已有对话 81..126，都整块在可见区内、聚焦着（`cc.keyboard` 新步骤，改前构建上即通过）。
- 模拟器 Safari 横屏带多标签时可见区只剩 4（标签栏 + 地址栏 + 键盘工具条），属 Safari 自身，不是外壳问题。
- 按「只修实际问题」不改 CC；横屏用例留在流程里防回退；三星真机横屏待借到三星时核一次。

## 模拟器读数（iPhone 17，iOS 27，本机实验栈 pearnly-kbshell-lab）

| 场景 | 读数 | 结论 |
|---|---|---|
| Safari 竖屏 采购新建页 | `doc 714/714 ih714 shell714 sb714 hd0`；`100vh`=754、`100dvh`=714 | 外壳=可见区。修前外壳 754，底部 40 压在 Safari 工具栏下（现在不压，同 CC 手机外壳） |
| 同上 手动录入 → 聚焦格 → 失焦 | 聚焦：`sy323 ih391 vv383@323 var714 kb`；失焦：`sy0 hd0 var714` | 键盘开着时外壳不改；收起页头在 |
| Safari 竖屏 库存列表 | `doc 714/714`，结果区 194+230 自滚、表头 194 | 列表正常（截图 l1） |
| 侧栏抽屉 | 抽屉 0+714，头像账号区在工具栏上方 | 正常（截图 sb） |
| 转横屏 库存列表 | `ih292 var292 shell292`；主区滚到底分页条下沿 292 | 转屏重取高，分页条可见（截图 rot、rot2） |

截图与日志：`~/pearnly-devtools/handoff-1203/keyboard-shell/`（p-*、l*、sb、rot*、cc*）。
「焦点留在格上收键盘」模拟器无法复现（要第三方输入法自带收起键），由单测回放 + 用户 iPhone 录屏验。

## 流程

- GitHub e9fdd7eff：`pearnly/flows` 13 条 17/17 通过（cowork.keyboard.intake、cowork.list.frozen.team、cowork.list.scroll.team ×2、dms.keyboard.editor、dms.list.frozen.roster、dms.list.scroll.roster、erp.keyboard.dialogs、erp.keyboard.line-stocktake、erp.list.frozen.home ×2、erp.list.frozen.inventory ×2、erp.list.frozen.units-dialog、erp.list.scroll.inventory、erp.list.scroll.products ×2）；Development checks、生产镜像候选检查通过。
- 本机：erp.keyboard.dialogs、cowork.keyboard.intake、erp.purchase.create（4 格）、cc.keyboard 全部通过。

## 9 类连带回归点

| # | 点 | 结果 |
|---|---|---|
| 1 | 手机整页列表、冻结表头 / 列 | 流程 list.frozen / list.scroll 全过；模拟器库存列表正常 |
| 2 | 弹窗与键盘 | 流程 erp.keyboard.dialogs、erp.list.frozen.units-dialog 过；真机待 |
| 3 | 盘点明细封顶高 | erp.stocktake.detail-scroll 本次未被选中跑，待补 |
| 4 | 表单页 sticky、Cowork 录入复核 | erp.purchase.create、cowork.keyboard.intake 过；模拟器采购新建页正常 |
| 5 | 侧栏抽屉、头像账号区 | 模拟器正常 |
| 6 | LIFF 独立页、扫码弹窗 | dms.keyboard.editor、erp.keyboard.line-stocktake 过；扫码弹窗待 testenv |
| 7 | 地址栏伸缩、转屏 | 转屏重取高正常；Safari 竖屏外壳不再高过可见区 |
| 8 | 安卓 resizes-content | 待三星真机 |
| 9 | 电脑不变、平板 | 流程桌面宽格通过（不挂类）；平板待 |

## 共用件连带回归清单（54 个入口，12-03 晚实测）

来源：ERP 车 testerp 自动冒烟（窗口 5，36b0a67ae，只读，通过 26 / 不通过 0 / 没测到 11，全表 `~/pearnly-devtools/train-1203/erp-smoke-shell.md`）；本机实验栈 pearnly-kbshell-lab 挂本分支冒烟（通过 41 / 不通过 0 / 没测到 13，`~/pearnly-devtools/handoff-1203/keyboard-shell/smoke-local.md`）；受限账号补跑、离线检查、三星与 iPhone 真机、iPhone 17 模拟器人工项。**没有不通过项。**

命中的共用件：`desk-shell`（产品外壳与页面注册（product.js；字段说明图标 field-help.js））、`phone-keyboard`（手机键盘不盖住正在填的格（Desk 页面与弹窗、LINE 独立页））
只改到调用方的入口：`shared.keyboard.erp-dialogs`、`shared.keyboard.cowork-intake`

要实测的入口 54 个（每行填「通过 / 不通过 / 没测到（原因）」，不能用推断代替）：

| 入口 | 产品 | 位置 | 怎么点 | 预期 | 方式 | 结果 |
|---|---|---|---|---|---|---|
| `erp.page.home` | ERP | pearnly-home | 侧栏点「pearnly-home」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | ERP 车 testerp：通过；本机实验栈：通过 |
| `erp.page.products` | ERP | pearnly-products | 侧栏点「pearnly-products」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | ERP 车 testerp：通过；本机实验栈：通过 |
| `erp.page.inventory` | ERP | pearnly-inventory | 侧栏点「pearnly-inventory」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | ERP 车 testerp：通过；本机实验栈：通过 |
| `erp.page.stock-in` | ERP | pearnly-stock-in | 侧栏点「pearnly-stock-in」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | ERP 车 testerp：通过；本机实验栈：通过 |
| `erp.page.stock-out` | ERP | pearnly-stock-out | 侧栏点「pearnly-stock-out」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | ERP 车 testerp：通过；本机实验栈：通过 |
| `erp.page.stock-transfer` | ERP | pearnly-stock-transfer | 侧栏点「pearnly-stock-transfer」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | ERP 车 testerp：通过；本机实验栈：通过 |
| `erp.page.stock-adjust` | ERP | pearnly-stock-adjust | 侧栏点「pearnly-stock-adjust」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | ERP 车 testerp：通过；本机实验栈：通过 |
| `erp.page.stock-card` | ERP | pearnly-stock-card | 侧栏点「pearnly-stock-card」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | ERP 车 testerp：通过；本机实验栈：通过 |
| `erp.page.stock-count` | ERP | pearnly-stock-count | 侧栏点「pearnly-stock-count」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | ERP 车 testerp：通过；本机实验栈：通过 |
| `erp.page.cashier` | ERP | pearnly-cashier | 侧栏点「pearnly-cashier」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | ERP 车 testerp：通过；本机实验栈：通过 |
| `erp.page.company` | ERP | pearnly-company | 侧栏点「pearnly-company」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | ERP 车 testerp：通过；本机实验栈：通过 |
| `erp.page.warehouses` | ERP | pearnly-warehouses | 侧栏点「pearnly-warehouses」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | ERP 车 testerp：通过；本机实验栈：通过 |
| `erp.page.team` | ERP | pearnly-team | 侧栏点「pearnly-team」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | ERP 车 testerp：通过；本机实验栈：通过 |
| `erp.page.purchase` | ERP | pearnly-purchase | 侧栏点「pearnly-purchase」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | ERP 车 testerp：通过；本机实验栈：通过 |
| `erp.page.suppliers` | ERP | pearnly-suppliers | 侧栏点「pearnly-suppliers」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | ERP 车 testerp：通过；本机实验栈：通过 |
| `erp.page.sales` | ERP | pearnly-sales | 侧栏点「pearnly-sales」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | ERP 车 testerp：通过；本机实验栈：通过 |
| `erp.page.pos-receipts` | ERP | pearnly-pos-receipts | 侧栏点「pearnly-pos-receipts」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | ERP 车 testerp：通过；本机实验栈：通过 |
| `erp.page.pos-shifts` | ERP | pearnly-pos-shifts | 侧栏点「pearnly-pos-shifts」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | ERP 车 testerp：通过；本机实验栈：通过 |
| `erp.page.clients` | ERP | pearnly-clients | 侧栏点「pearnly-clients」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | ERP 车 testerp：通过；本机实验栈：通过 |
| `erp.page.tasks` | ERP | pearnly-tasks | 侧栏点「pearnly-tasks」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | ERP 车 testerp：通过；本机实验栈：通过 |
| `cowork.page.home` | Cowork | pearnly-home | 侧栏点「pearnly-home」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 本机实验栈：通过 |
| `cowork.page.intake` | Cowork | pearnly-intake | 侧栏点「pearnly-intake」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 本机实验栈：通过 |
| `cowork.page.recon-bank` | Cowork | pearnly-recon-bank | 侧栏点「pearnly-recon-bank」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 本机实验栈：通过 |
| `cowork.page.recon-income` | Cowork | pearnly-recon-income | 侧栏点「pearnly-recon-income」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 本机实验栈：通过 |
| `cowork.page.recon-vat` | Cowork | pearnly-recon-vat | 侧栏点「pearnly-recon-vat」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 本机实验栈：通过 |
| `cowork.page.stocktake` | Cowork | pearnly-stocktake | 侧栏点「pearnly-stocktake」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 本机实验栈：通过 |
| `cowork.page.work` | Cowork | pearnly-work | 侧栏点「pearnly-work」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 本机实验栈：通过 |
| `cowork.page.team` | Cowork | pearnly-team | 侧栏点「pearnly-team」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 本机实验栈：通过 |
| `dms.page.home` | DMS | pearnly-home | 侧栏点「pearnly-home」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 本机实验栈：通过 |
| `dms.page.connect` | DMS | pearnly-connect | 侧栏点「pearnly-connect」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 本机实验栈：通过 |
| `dms.page.records` | DMS | pearnly-records | 侧栏点「pearnly-records」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 本机实验栈：通过 |
| `dms.page.roster` | DMS | pearnly-roster | 侧栏点「pearnly-roster」，页面里每个按钮 / 选择框 / 列表点一遍 | 有权限的员工打开出内容（不是无权限页），控制台无报错 | auto：page | 本机实验栈：通过 |
| `erp.report.stock-count-variance` | ERP | 盘点差异报表 | /desk/query-report/ERP Stock Count Variance（没有页面内链接，直接输地址，选一份盘点作筛选） | 筛选框可用、出报表；不带筛选时框架会跳回盘点页（原生行为） | manual | 部分通过：不带筛选打开跳回盘点页（原生），外壳 doc714/714、无报错；带筛选出报表没测到（本机实验栈无已过账盘点） |
| `shared.sidebar-order` | 共用 | 侧栏标题菜单 | 任一产品页 → 侧栏标题 → 侧栏顺序 → 拖动、保存、放弃 | 顺序生效，子项不重复 | manual | 部分通过：进入「侧栏排序」、「丢弃 / 保存」在工具栏上方可见、丢弃退出正常；拖动没测到（iPhone Safari 长按侧栏项弹出系统链接预览，拖不起来，与外壳无关、未在旧代码上对照） |
| `shared.user-menu` | 共用 | 左下角头像：账号区（ERP 公司 / 个人信息 / 团队管理；Cowork 个人信息 / 团队管理；DMS 个人信息） | 业务页（带列表筛选）→ 点左下角 → 落账号区第一项 → 账号区里切换几项 → 再点左下角；另：直接打开账号页 → 点左下角；账号区里点业务菜单 | 进去落第一项（ERP 公司）；再点回到进去前那一页、筛选还在，侧栏是业务菜单；切换账号项不丢原页；直接打开账号页再点回首页；点业务菜单照常进那一页（11-23） | offline | 通过（离线 tests/test-desk-user-menu.cjs 5/5） |
| `erp.company-menu` | ERP | 侧栏标题 → 公司 | 任一 ERP 页 → 侧栏标题 → 公司；>10 家出搜索；切换 | 可滚动、能搜索（名称 / 税号）、同名带分店号，切换后刷新为该公司 | manual | 通过（iPhone 17 模拟器 Safari 本机实验栈 erp-old：侧栏标题 → 公司 → 两家可选、当前打勾，切到另一家后刷新为该公司，外壳 doc714/714；截图 m-company1–3） |
| `erp.detail.sales.draft` | ERP | pearnly-sales 详情（草稿销售单） | 列表里点开最新一张草稿的销售单 | 详情页 / 弹窗正常打开，按钮与菜单齐全（Submit），控制台无报错（10-26：只读库位格赋值报错打断整页，冒烟以前只开列表） | auto：doc_detail | ERP 车 testerp：没测到（no draft ERP Sales Document）；本机实验栈：通过 |
| `erp.detail.sales.submitted` | ERP | pearnly-sales 详情（已提交销售单） | 列表里点开最新一张已提交的销售单 | 详情页 / 弹窗正常打开，按钮与菜单齐全（作废 trade.void；11-28 起作废统一叫「作废」），控制台无报错（10-26：只读库位格赋值报错打断整页，冒烟以前只开列表） | auto：doc_detail | ERP 车 testerp：通过；本机实验栈：通过 |
| `erp.detail.sales.void` | ERP | pearnly-sales 详情（已作废销售单） | 列表里点开最新一张已作废的销售单 | 详情页 / 弹窗正常打开，按钮与菜单齐全（（只读，无操作按钮）），控制台无报错（10-26：只读库位格赋值报错打断整页，冒烟以前只开列表） | auto：doc_detail | ERP 车 testerp：没测到（no void ERP Sales Document）；本机实验栈：通过 |
| `erp.detail.purchase.draft` | ERP | pearnly-purchase 详情（草稿采购单） | 列表里点开最新一张草稿的采购单 | 详情页 / 弹窗正常打开，按钮与菜单齐全（Submit），控制台无报错（10-26：只读库位格赋值报错打断整页，冒烟以前只开列表） | auto：doc_detail | ERP 车 testerp：没测到（no draft Purchase Document）；本机实验栈：通过 |
| `erp.detail.purchase.submitted` | ERP | pearnly-purchase 详情（已提交采购单） | 列表里点开最新一张已提交的采购单 | 详情页 / 弹窗正常打开，按钮与菜单齐全（Amend、作废 trade.void；11-28 起作废统一叫「作废」），控制台无报错（10-26：只读库位格赋值报错打断整页，冒烟以前只开列表） | auto：doc_detail | ERP 车 testerp：通过；本机实验栈：通过 |
| `erp.detail.purchase.void` | ERP | pearnly-purchase 详情（已作废采购单） | 列表里点开最新一张已作废的采购单 | 详情页 / 弹窗正常打开，按钮与菜单齐全（（只读，无操作按钮）），控制台无报错（10-26：只读库位格赋值报错打断整页，冒烟以前只开列表） | auto：doc_detail | ERP 车 testerp：没测到（no void Purchase Document）；本机实验栈：通过 |
| `erp.detail.stock-in.submitted` | ERP | pearnly-stock-in 详情（已提交入库单） | 列表里点开最新一张已提交的入库单 | 详情页 / 弹窗正常打开，按钮与菜单齐全（Print），控制台无报错（10-26：只读库位格赋值报错打断整页，冒烟以前只开列表） | auto：doc_detail | ERP 车 testerp：通过；本机实验栈：通过 |
| `erp.detail.stock-out.void` | ERP | pearnly-stock-out 详情（已作废出库单） | 列表里点开最新一张已作废的出库单 | 详情页 / 弹窗正常打开，按钮与菜单齐全（Print），控制台无报错（10-26：只读库位格赋值报错打断整页，冒烟以前只开列表） | auto：doc_detail | ERP 车 testerp：没测到（no void ERP Stock Entry on the first list page）；本机实验栈：通过 |
| `erp.stock-count.switch.posted-to-active` | ERP | 库存盘点详情：页内从已过账的一份切到进行中的一份 | 打开最新一份已过账的盘点 → 同一页里切到最新一份进行中的盘点 | 页头与「⋯」菜单只有进行中该有的（结束盘点），没有上一份留下的「导出」；控制台无报错（验收 10-27） | auto：record_switch | ERP 车 testerp：通过；本机实验栈：没测到（no Posted ERP Stock Count） |
| `erp.stock-count.switch.active-to-posted` | ERP | 库存盘点详情：页内从进行中的一份切到已过账的一份 | 打开最新一份进行中的盘点 → 同一页里切到最新一份已过账的盘点 | 页头与「⋯」菜单只有已过账该有的（导出），没有上一份留下的「结束盘点」；控制台无报错（验收 10-27） | auto：record_switch | ERP 车 testerp：通过；本机实验栈：没测到（no Posted ERP Stock Count） |
| `erp.purchase.detail.not-permitted` | ERP | 采购单详情：看不到别人单的采购岗打开同事的单 | 受限账号（只有采购岗）直接打开 /desk/pearnly-purchase/<别人建的单> | 框架原生无权限页（图 + 官方文案 + 回首页），不白屏，控制台无未捕获错误（验收 10-27） | auto：not_permitted | 通过（本机实验栈，受限账号 purchase@ / sales@erp.regression） |
| `erp.sales.detail.not-permitted` | ERP | 销售单详情：看不到别人单的销售岗打开同事的单 | 受限账号（只有销售岗）直接打开 /desk/pearnly-sales/<别人建的单> | 框架原生无权限页，不白屏，控制台无未捕获错误（验收 10-27） | auto：not_permitted | 通过（本机实验栈，受限账号 purchase@ / sales@erp.regression） |
| `cowork.stocktake.switch` | Cowork | Cowork 盘点详情：页内从一份切到另一份（进行中 ↔ 已结束） | 盘点 → 打开一份已结束的 → 同一页切到进行中的；再反过来 | 页头与「⋯」菜单只有当前这份状态该有的入口，没有上一份留下的；控制台无报错 | manual | 页面通过（窗口 5 testcowork 三星 LINE，cowork2/24–35）；控制台没测到（LINE 取不到）→ 上线后验证 |
| `erp.page.collections` | ERP | pearnly-collections | 侧栏「销售 → 收款」：列表翻页、筛选、搜索、点开一笔看发票与凭证、导出；页头「新建」弹窗（公司、客户搜索、发票表格、方式）提交；点开草稿改并保存、撤回；打开 pearnly-collections/<记录> 与旧地址 pearnly-my-collections/<记录> | 收款岗位与管理员打开出内容（不是无权限页），新建提交即放行、草稿存好版本 +1、撤回后状态已撤回；只有销售岗位的是无权限页、接口 403；旧地址转到同一笔；控制台无报错 | auto：page | ERP 车 testerp：通过；本机实验栈：通过 |
| `shared.keyboard.erp-dialogs` | ERP | 手机宽度的弹窗：物料「新建」、团队「添加用户」、入库「明细」 | 手机打开 ERP → 物料 → 新建 / 团队 → 添加用户 / 出入库 → 新建入库 → 明细行，逐个点最下面几格 | 键盘弹出后正在填的格在键盘与弹窗按钮栏之上，弹窗能继续上下滚；关掉键盘弹窗回到整屏 | manual | 通过（三星 S2，ERP 车；流程 erp.keyboard.dialogs 本机与 GitHub 通过） |
| `shared.keyboard.cowork-intake` | Cowork | pearnly-intake 录入复核（手机宽度） | 手机打开 Cowork → 录入 → 打开一张复核，点最下面的明细 / 备注格 | 正在填的格不被键盘和贴顶的分区导航盖住 | manual | 通过（三星 S3 LINE + Chrome、iPhone LINE 复录 18:01，Cowork 车） |
| `shared.keyboard.dms-editor` | DMS | LINE 订车编辑页（LIFF #/dms/editor） | LINE 里打开订车编辑页，点最下面几格；保存被拒时跳到出错那一格 | 正在填的格在键盘与贴底操作条（提示 + 保存）之上 | manual | 没测到真机（DMS 不在拼车）；流程 dms.keyboard.editor 本机与 GitHub 通过 |
| `shared.keyboard.erp-line-stocktake` | ERP | LINE 手机盘点 /stocktake | LINE → 盘点 → 扫到没有的码出新建商品各格，点最下面几格；数量 / 备注格 | 正在填的格在键盘之上 | manual | 通过（三星 S8 ERP LINE 盘点 LIFF，ERP 车） |

## 未覆盖（如实）与处理（主会话 12-03 定）

- `shared.keyboard.dms-editor`：DMS 不在拼车，没上真机（流程 dms.keyboard.editor 本机与 GitHub 通过）→ **上线后验证**（见下）。
- `cowork.stocktake.switch`：窗口 5 在 testcowork 补测（Cowork 新车 fa866533c 含 9008d9abd，三星 LINE「库存盘点」LIFF，同一页面经列表 已结束 → 进行中 → 已结束）：已结束只有状态点和「⋯」（导出、选择列），没有「开始盘点」；进行中有「开始盘点」，「⋯」= 结束盘点、选择列；切回已结束后没有上一份留下的「结束盘点」。**页面部分通过**（截图 `~/pearnly-devtools/train-1203/cowork2/24–35`）。LINE 内置浏览器取不到控制台 → 控制台无报错一项**上线后验证**。
- `shared.sidebar-order` 拖动：iPhone Safari 长按侧栏项弹出系统链接预览、拖不起来。已核实**改之前就这样**：在模拟器里撤掉外壳类、外壳回到 main 的 `100vh`（754）后长按同一项，同样弹预览（截图 `old-sidebar1`）。记已知问题，不在本分支修。另：旧外壳下排序模式的「丢弃 / 保存」被 Safari 工具栏压住一半（`old-sidebar0`），新外壳下完整露出（`m-sidebar1`）。
- `erp.report.stock-count-variance` 带筛选出报表：没测到（与本改动无关：报表页不碰键盘逻辑，外壳只改高度；不带筛选打开已测）。

## 上线后验证

- testdms 上用三星打开 LINE 订车编辑页（`#/dms/editor`），点最下面几格：格在键盘与贴底操作条之上；收起后页头在、底部不留白（12-02 起欠着的 DMS 编辑页键盘一并补）。
- `cowork.stocktake.switch` 控制台：电脑 Chrome 打开 testcowork 盘点，已结束 ↔ 进行中经列表互切，开发者工具控制台无报错（页面部分已在测试副本通过）。

## 12-03 iPhone 复录（18:01，testcowork Cowork 车 adab31261 含 38636d58b + 读数浮层）：通过

| 收法 | 页面时间 | 读数 | 页头 |
|---|---|---|---|
| 百度收起键收「票面日期」（光标留在格里） | 20.64 收起 / 23.66 | `sy0 ih734 shell734 var734px hd0` → 可见区回 768 后 `shell768 hd0`，焦点仍 TEXTAREA | 完整 |
| 同上第二次 | 34.20 收起 / 36.52 | `sy0 hd0`，焦点仍 TEXTAREA | 完整 |
| 系统键盘（English US）「物料」页签底部格，点「完成」 | 53.49 | `sy0 ih768 doc768/734 shell768 var768px hd0`，焦点 BODY | 完整 |

键盘开着时外壳为框架原样 `shell768`；iOS 弹键盘时整页上推（如 `sy95`）是系统行为，收起即回顶。帧 `~/pearnly-devtools/handoff-1203/keyboard-shell/frames1801/`。

## 12-03 三星 S3 复测（窗口 5，38636d58b）：通过

- LINE：键盘开着 `ih420 vv421 doc420/420 shell421 hd0`，票面日期格在分区导航下方、键盘上方；收起 `ih731 shell731 var731 hd0`。
- Chrome：键盘开着 `ih418 shell475`（框架 `100vh` 在 Chrome 按收起地址栏的大视口算，多 57 = 地址栏，与改之前一致），格子位置正确；收起 `ih729 shell729 var729 hd0`。
- 截图 `~/pearnly-devtools/train-1203/cowork2/03、04、08、09`。

## 12-03 CC 手机横屏键盘（并入项）：三星 Chrome 真机复现，已修

- 窗口 5 拼车 ERP 车 S7（三星 Chrome，testerp `/assistant` 横屏）：键盘弹出后可见区约 100，新对话首页输入框被推到顶上、上缘裁掉一截（占位字只露下半行），公司下巴完整可见。截图 `~/pearnly-devtools/train-1203/erp/35-S7-kbd.png`。
- 原因：宽 ≥ 768 走电脑布局，新对话首页底栏与问候一起居中、不贴底，下面还有下巴（公司、月份、分店），可见区 100 放不下。
- 修法（`frontend/assistant/src/globals.css`，只在 `width >= 768px` 且键盘弹出时生效，电脑不弹键盘不受影响）：底栏贴底、只留一小截；可见区比 `--cc-keyboard-short-h` 矮时快捷项与下巴先收起，键盘收起即回来（同手机竖屏「输入框优先」）。
- `cc.keyboard` 横屏可见高从 150 改成真机的 100：改前首页输入框 `top -13`（不过），改后 `45..90` 整块可见、聚焦，收起后快捷项回来；其余各条照过。
- 复测（窗口 5，ERP 新车 9c2ea374e 变基到 main 969ac4ca7、含 cac576ba2，`PEARNLY_TESTENV_LOCAL_SPA=1` live；读回 `/assistant` 样式含 `data-cc-keyboard-short`、`cc-composer-chin`）：三星 Chrome 横屏 e2eerp 新对话首页、已有对话，与 LINE 内置浏览器横屏，键盘弹出后输入框整块在键盘上方、能打字，收起后公司 / 月份那排回来。**通过，结案。** 截图 `~/pearnly-devtools/train-1203/erp/121–126`、`130–133`。

## 12-03 ERP 车（testerp，车头 36b0a67ae 含 38636d58b）三星与电脑：窗口 5

| 项 | 结果 |
|---|---|
| S1 采购新建手动录入（Chrome、LINE 各一遍） | 通过（截图 erp/54–57） |
| S2 弹窗最下面几格 | 通过 |
| S4 列表 / 冻结 | 通过 |
| S5 侧栏抽屉、头像区（含 LINE） | 通过 |
| S6 转屏 | 通过 |
| S7 CC 横屏 | 首轮不通过 → cac576ba2 修；复测通过（ERP 新车 9c2ea374e，三星 Chrome 与 LINE 各一遍，截图 erp/121–126、130–133） |
| S8 ERP LINE 盘点 LIFF 新建物料最下面格 | 通过（erp/44–45）；DMS 订车编辑页没测到（DMS 不在本车，流程 dms.keyboard.editor 本机与 GitHub 通过） |
| S9 扫码弹窗 | 通过 |
| D1 电脑不挂外壳类 | 通过 |

详情见共享笔记「拼车-1203-ERP车测试单.md」E13 行。
