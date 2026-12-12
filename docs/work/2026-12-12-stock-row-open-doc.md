# 库存流水整行点开单据（12-12 polymer）

- 分支 `pearnly/stock-row-open-doc-696614`，基线 `dabac649b`；评估：[2026-12-12-stock-row-open-doc-评估.md](2026-12-12-stock-row-open-doc-评估.md)（主会话 12-12 审定四点按建议）。
- 部署：不由本窗口执行，合入后交主会话当晚统一部署。

## 做了什么

| 入口 | 行为 | 实现 |
| --- | --- | --- |
| 库存页点行 → 流水弹窗（`p.stockLedger`） | 单据行整行可点（手形 + 框架悬停色），点任意格打开来源单据 | 表格组件行号 `data-row-index` 委托点击；第一格带可点记号供样式 |
| 收发存二级页明细（`p.ledger_table`） | 明细行整行可点（点、回车）；期初、合计行不可点 | `ledger_grid.opens` 与行对齐 |
| 物料 → 按台记录 | 已售 / 已出库的台整行打开出库那张单 | `api_list_units` 每行带 `open` |

- 服务端 `inventory/sources.py`：来源类型 → 单据（stock_entry / count → ERP Stock Entry；purchase → 采购单；ERP Sales Document → 销售单；sale / refund → 收银小票；void → 同一 ref_id 的原来源；opening / express_sync / serial_opening 不给）。能否打开：先判 DocType 读权限，再每类一次原生 `get_list`（走各自的 permission_query_conditions），读不到的不给目标。`card()` 每行加 `ref_type`、`open`，原字段不动。
- 前端统一入口 `p.open_source`（`stock-entry.js`）：出入库 / 调拨 / 调整 / 盘点调整单叠只读查看窗（`stock-entry.js` 的 `editor` 抽成 `entry_kit`，`p.stock_entry_view` 只读模式：不出提交、作废、删草稿、加附件，保留打印、Express），收银小票叠现有只读小票窗，采购单 / 销售单新标签按单号路由。
- **出入库查看窗标题旁显示状态**（主会话 12-12 定 B）：原生 `indicator-pill`（同 `page.set_indicator`），作废红、已提交蓝、草稿灰，字用列表状态列同一个词（`__(status)`），不新增词条、不加字段。**出入库 / 调拨 / 物料调整列表点开时也一起显示**（同一个查看窗、同一套口径）。
- 样式 `public/desk/stock.css`（只有 cursor 与 `var(--fg-hover-color)`）。无新增 / 改动文案（`check-copy.py --report`：无）。

## 验证

| 层 | 内容 | 结果 |
| --- | --- | --- |
| 单测 | `tests/test_erp_stock_sources.py`（10 类映射、作废回溯、非单据不给、无权限 / 无角色不给、分块有上限）、`tests/test-stock-open-source.cjs`（打开方式、只读查看窗无动作、收发存只有单据行可点）；`test_erp_stock_card_export` / `test_opening_report` 照过 | 通过 |
| 闸门 | check-architecture、check-unbounded-queries、check-copy、check-product-map、check-test-coverage、check-undefined-names、test_native_desk_contract | 通过 |
| 本机实验栈 | `pearnly-w6b`，线上同一镜像 `sha256:60a09ed2…`（release-20261211-0855）+ 本工作树实时源码；一件物料造齐 12 条流水：入库、出库、调拨、调整、盘点调整、作废原单 + 冲回、采购、销售、收银、Express 同步调整、无来源种子 | 见下 |
| 无头 Chrome 库存页（zh / en / ja / th，1280 宽与 390 手机宽） | 照真人点物料行 → 流水弹窗 → 每行点「数量」格：8 行叠查看窗（标题即该单单号、内容物料 / 仓 / 数量对、关掉回到流水弹窗）、采购 → `/desk/pearnly-purchase/PUR-…` 新标签、销售 → `/desk/pearnly-sales/SD-…` 新标签、收银 → 只读小票窗；Express 同步调整与种子行不可点、光标 auto；无页面异常、无漏翻键名 | 通过 |
| 无头 Chrome 收发存二级页（th 1280、en 390、zh 1280） | 同上 12 行，结果一致；合计行不可点 | 通过 |
| 状态标签（加 B 后重测 zh / en / ja / th、390 手机宽、收发存页、无权限账号） | 作废原单行与作废冲回行打开的查看窗标题旁都是红色「已作废 / 取消済み / ยกเลิกแล้ว / void」，其余出入库单蓝色「已提交」；入库列表点开作废单同样红色标签、已提交单蓝色 | 通过 |
| 权限路径 | 只有库存 / 收发存 / 出入库岗位的账号：采购、销售、收银 3 行不可点，其余照常，流水整张正常打开（code-review 发现并修掉「无采购角色时整张报错」） | 通过 |
| 没测到 | 按台记录弹窗只有单测（实验栈未开按台物料）；收发存期初行不可点只有单测（实验栈数据没有期初余额）；真机 / 生产未测（部署由主会话） | — |

## 英文露原值（主会话 12-12 要求本次一起修）

- 现象：页面拿原值当 msgid 翻（出入库列表状态列与查看窗状态标签 `__(status)`、流水「单据类型」`__(m.kind)`、采购 / 销售 / 出入库 Express 筛选 `__(value)`），术语表里这类行不带键、英文列就是原值，英文界面显示 `void`、`stock_in` 等。
- 修法：ERP 术语表 35 行改成带键（键 = 原值），英文列写正式叫法；中 / 泰 / 日原译文不变（翻译包回读：`void` 仍是 已作废 / ยกเลิกแล้ว / 取消済み）。`scripts/check-copy.py`：译文改动 35、拦截 0。
- 用词：状态照术语表已有的英文——草稿 Draft、已提交 Submitted、作废 **Voided**（主会话提的是 Frappe 的 Cancelled；本仓采购 / 销售列表与收银小票的作废英文都已是 Voided，按「同一个概念同一个词」用 Voided）、已完成 Completed；单据类型 Stock In / Stock Out / Purchase In / Sales Out / Transfer In / Transfer Out / Adjustment / Stock Count / Opening；另含付款方式、付款状态、客户类型、任务看板筛选（board / keyword / member / due）。
- 按类查过：采购、销售列表状态列走 `u.labels`（英文已是 Draft / Submitted / Voided / Unpaid / Partly Paid / Paid），收银小票与交班走 `trade.state.*`（已有英文），都不露原值。
- 守住：`tests/test_erp_raw_values_english.py`（ERP 状态与单据类型、Cowork 状态英文是译文，中日原译文不变；ERP 与 Cowork 两张术语表都不许再有英文列就是原值的行；原值键不补别名），已接进 Development checks。
- Cowork 同类（主会话 12-12：按类不分产品，单独一次提交）：26 行只补英文列——active Active、closed Closed、document Document、image Image、legacy Previous Version（「Legacy」被文案闸门当开发用语拦下）、pdf PDF、scan Scan、admitted Admitted、charged Charged、not_billable Not Billable、not_due Not Yet Billable、not_invoice Not an Invoice、recognized Recognized、recognizing Recognizing、saved Saved、excel Excel、physical_page Physical Page、logical_section Logical Section、account Account、client Client、held Pending Send、board Board、keyword Search cards、member Member、due Due，外加带键但英文仍是原值的 leased → Leased；词照 Cowork 已有英文（Recognized / Recognizing / Saved / Search cards / Member / Due / Board 都是现成的）。
- 生成脚本（`scripts/i18n-build.py`）：键就是原值的行不再按英文补别名行。否则会多出 `Image,图像` 这类行，在站点上盖掉 Frappe 自带同英文的中泰日译文。本分支 ERP 第一次提交带进的 6 条别名行已删。**两个产品的中 / 泰 / 日翻译包与 origin/main 逐字节一致**，只有英文包变化。check-copy：译文改动 61、拦截 0。

## 已知问题（原有，不在本次范围）

- 调拨单查看窗的调出 / 调入仓显示内部编号（如 WH-00066），原生调拨页点开同样如此。
- 流水「关联单据」列在 Express 同步调整行显示 `express_sync` 原值。
- 按台记录：在库的台在共享列表里同样显示成链接样式，点了无反应（共享列表没有按行开关，改它属共用件）。

## 同类排查（全仓「显示单号但点不开」，交主会话定，未扩大）

1. 收银小票列表「班次号」列（`pos-receipts.js:134`）：点行开的是小票，不能开班次；班次页也不收按号路由。
2. 物料新建 / 编辑弹窗「来由」（`products.js:129`）：显示「采购自动建 · PUR-…」等内部名，只读文字点不开。
3. 首页记录 · 充值「参考号」（`pearnly_core/.../home.js:165`）：本条记录自己的号，价值低。
