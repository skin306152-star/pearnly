# 流水点开单据 · 五项补修（12-12 晚）

- 分支 `pearnly/ledger-open-followups`，基线 `809c29595`（上一批已合 main）。范围由主会话定（用户：顺手能修的当场修），不另写评估。
- 部署：不由本窗口执行，合入后交主会话。

## 五项

| # | 问题 | 做法 | 结果 |
| --- | --- | --- | --- |
| 1 | 收银小票列表「班次号」点不开 | 共用列表 `p.list` 的列加 `open(row)`：能开的格子是原生链接，点它只开这一格指向的东西、不开整行；交班记录的汇总弹窗抽成 `p.shift_view(name)` 共用（`pos-shifts.js`）。能否开由服务端给：`cashier.sales.list_sales` 每行 `shift_open` = 有看汇总的能力（cashier.read / shifts.read，同 `shifts.summary`）且读得到这个班次（`inventory.sources.readable`）。`shifts.summary` 的班次多带实点现金、交班时应有现金两格（差额与交班记录一致） | 已做 |
| 2 | 物料「来由」点不开 | 服务端 `products.get_product` 带 `origin_open`（`inventory.sources.origin_target`：采购 / 销售自动建 → 那张单，盘点新建 → 那份盘点；读不到的不给）；只读格用原生 `df.formatter` 画成链接（弹窗重画字段也还是链接），点开走 `p.open_source`（采购 / 销售 / 盘点新标签） | 已做 |
| 3 | 首页充值「参考号」 | **不做**：充值记录在控制面（首页列表经 `billing_www.records` 远程取回），租户站点里没有这张单、也没有查看窗；那一行已显示全部字段 | 主会话同意不做 |
| 4 | 调拨查看窗仓库显示 WH-xxxxx | 出入库 / 调拨 / 调整共用一个查看窗（`stock-entry.js` `editor`）：打开前先取单头调出 / 调入仓与行上仓的显示名（`p.place.titles`）。只读 Link 按标题缓存显示，没取过的显示编号——所以以前同一张单有时显示名、有时显示编号 | 已做 |
| 5 | 按台记录在库的台显示成能点 | 共用列表加按行 `can_open(row)`：回假的行名称格不是链接，行上不出手形与悬停底色（`product.css` 的 `pearnly-row-static`）；按台记录用 `can_open: row => Boolean(row.open)` | 已做 |

无新增 / 改动文案（`check-copy.py`：全 0）。

## 验证

| 层 | 内容 | 结果 |
| --- | --- | --- |
| 单测 | `tests/test-desk-list-open.cjs`（can_open 行不是链接、没给照旧、列 open 格子是带列名行名的原生链接且转义、没值不出链接）；`tests/test-stock-open-source.cjs`（查看窗打开前取调出 / 调入 / 行上仓显示名；盘点新标签）；`tests/test_erp_stock_sources.py`（来由映射、读不到不给、班次共用判断）；原有 test-desk-list-freeze / memory / filter 照过 | 通过 |
| 闸门 | 本地 development.yml 全量 0 失败；code-review medium 1 条（来由链接可能在字段重绘后退回文字）——实验栈确认属实，改用原生 `df.formatter` 后复测通过 | 通过 |
| 回归实验室 `pearnly-w6c-flows` | 线上同一镜像 `sha256:60a09ed2…` + 本工作树；站点 erp-old；无头 Chrome 照真人点 | 见下 |
| ① 班次号 | 有收银权限：班次号是链接、手形，点开「班次编号 SHIFT-…」汇总（笔数 1、现金 ฿20），小票不开；只有收银记录岗位：班次号是文字，点该格照旧开小票 | 通过（zh / th / en 390 宽） |
| ② 来由 | 有采购权限：链接，强制重画字段后仍是链接，点开新标签 `/desk/pearnly-purchase/PUR-…`、物料弹窗不关；无采购权限：文字 | 通过（zh / th 390 宽） |
| ④ 仓库名 | 调拨列表点开 TF 单：调出「主仓 / メイン倉庫」、调入仓名，整窗无 WH- 编号 | 通过（zh / ja 390 宽） |
| ⑤ 按台记录 | 已出库的台：链接、手形，点开出库单 IS…；在库的台：不是链接、光标 default、点了不开 | 通过（zh / ja / en 390 宽） |
| 没测到 | 悬停底色只核了类名与规则（无头点击核不到悬停态）；真机 / 生产未测 | — |

## 共用件连带回归（desk-list、desk-shell：`scripts/check-impact.py`，43 个入口）

回归实验室 `--target local --part desk-list`（Administrator），缺数据的作废单补造后重跑：通过 39、没测到 4。

| 入口 | 产品 | 方式 | 结果 | 说明 |
| --- | --- | --- | --- | --- |
| `erp.page.home` | ERP | auto：page | 通过 | 1.8 秒 |
| `erp.page.products` | ERP | auto：page | 通过 | 1.2 秒 |
| `erp.page.inventory` | ERP | auto：page | 通过 | 1.2 秒 |
| `erp.page.stock-in` | ERP | auto：page | 通过 | 0.4 秒 |
| `erp.page.stock-out` | ERP | auto：page | 通过 | 0.5 秒 |
| `erp.page.stock-transfer` | ERP | auto：page | 通过 | 0.5 秒 |
| `erp.page.stock-adjust` | ERP | auto：page | 通过 | 0.5 秒 |
| `erp.page.stock-card` | ERP | auto：page | 通过 | 0.6 秒 |
| `erp.page.stock-count` | ERP | auto：page | 通过 | 0.4 秒 |
| `erp.page.cashier` | ERP | auto：page | 通过 | 0.5 秒 |
| `erp.page.company` | ERP | auto：page | 通过 | 0.5 秒 |
| `erp.page.warehouses` | ERP | auto：page | 通过 | 0.5 秒 |
| `erp.page.team` | ERP | auto：page | 通过 | 0.6 秒 |
| `erp.page.purchase` | ERP | auto：page | 通过 | 0.7 秒 |
| `erp.page.suppliers` | ERP | auto：page | 通过 | 0.5 秒 |
| `erp.page.sales` | ERP | auto：page | 通过 | 0.5 秒 |
| `erp.page.pos-receipts` | ERP | auto：page | 通过 | 0.5 秒 |
| `erp.page.pos-shifts` | ERP | auto：page | 通过 | 0.5 秒 |
| `erp.page.clients` | ERP | auto：page | 通过 | 0.5 秒 |
| `erp.page.tasks` | ERP | auto：page | 通过 | 0.5 秒 |
| `cowork.page.home` | Cowork | auto：page | 通过 | 1.4 秒 |
| `cowork.page.intake` | Cowork | auto：page | 通过 | 0.5 秒 |
| `cowork.page.recon-bank` | Cowork | auto：page | 通过 | 0.9 秒 |
| `cowork.page.recon-income` | Cowork | auto：page | 通过 | 0.5 秒 |
| `cowork.page.recon-vat` | Cowork | auto：page | 通过 | 0.5 秒 |
| `cowork.page.stocktake` | Cowork | auto：page | 通过 | 0.5 秒 |
| `cowork.page.work` | Cowork | auto：page | 通过 | 0.5 秒 |
| `cowork.page.team` | Cowork | auto：page | 通过 | 0.5 秒 |
| `dms.page.home` | DMS | auto：page | 通过 | 1.2 秒 |
| `dms.page.connect` | DMS | auto：page | 通过 | 0.5 秒 |
| `dms.page.records` | DMS | auto：page | 通过 | 0.5 秒 |
| `dms.page.roster` | DMS | auto：page | 通过 | 0.5 秒 |
| `erp.report.stock-count-variance` | ERP | manual | 没测到 | manual：交验收窗口按清单实测 |
| `erp.report.stock-summary-qty-sort` | ERP | auto：api_time | 没测到 | {"ok": false, "why": "refuse: erp-old.regression.localhost is not a test tenant"} |（探针只认测试租户、拒绝实验室站点；纯服务端计时接口，不经共用列表）
| `erp.detail.sales.draft` | ERP | auto：doc_detail | 没测到 | no draft ERP Sales Document |
| `erp.detail.sales.submitted` | ERP | auto：doc_detail | 通过 |  |
| `erp.detail.sales.void` | ERP | auto：doc_detail | 通过 |  |
| `erp.detail.purchase.draft` | ERP | auto：doc_detail | 没测到 | no draft Purchase Document |
| `erp.detail.purchase.submitted` | ERP | auto：doc_detail | 通过 |  |
| `erp.detail.purchase.void` | ERP | auto：doc_detail | 通过 |  |
| `erp.detail.stock-in.submitted` | ERP | auto：doc_detail | 通过 |  |
| `erp.detail.stock-out.void` | ERP | auto：doc_detail | 通过 |  |
| `erp.page.collections` | ERP | auto：page | 通过 | 0.5 秒 |
