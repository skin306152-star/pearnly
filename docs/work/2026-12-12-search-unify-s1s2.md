# 搜索框字段统一 S1 物料 / S2 仓库（2026-12-12）

上游评估：`~/pearnly-devtools/评估-搜索框字段统一-1210.md`（已审定，主线总表「下一批」第 2 项）。本记录 = 本次 S1/S2 影响评估 + 施工与验证记录。
基线：origin/main `dabac649b`。分支 `pearnly/search-unify-s1s2-906940`，工作树 `.claude/worktrees/search-unify-s1s2-906940`。

## 一屏结论

- **一处定义**：物料、仓库「打字能搜到哪些字段」都写在 `masters/search_rules.py`（纯逻辑，已有测试对照 DocType）：
  - 物料：名称、系统编码 code（P-…）、内部编码、Express 编码、条码、二维码内容、特性 —— 七列模糊（= DocType `search_fields`，测试守）；
    另加 记录号 name（模糊）、分类名（分类主档名称模糊）、售卖单位条码（完全相同）。
  - 仓库：仓库名、仓库编号 warehouse_code、Express 编码、记录号 name（模糊）。
  - 匹配口径一份：几个词按顺序都要有（同选择框现有口径）、`%` `_` 当字面量（现只有盘点两处转义，统一后全部转义）。
- **一处实现**：SQL 片段、`get_list` 的 `or_filters`、已取回小表的内存匹配三种写法都由同一份定义生成（`masters/link_search.py` 出前两种，`search_rules.matches` 出第三种），各入口只调用，不再各写字段名。
- **入口**：物料 13 处、仓库 6 处，全部改为引用（下表）。按码完全相同认物料（扫码）本来就最全，不动。
- **主会话 12-12 审定**：方案 1)–3) 照做；LINE 手机盘点输入框提示先换成现有词条 `stock.field.search`（见「文案清单」），
  属改已有文案，主会话去问用户，**用户同意前不登记 `copy-approved.tsv`**，不同意就退回原提示。

## 影响评估（模板各栏）

### 0. 需求与范围
- 原话（12-10）：「必须覆盖（所有产品，所有功能，这个搜索框非常重要，对应的功能，能搜到的条件最好覆盖完整）」。12-12 主会话定今天做 S1 物料、S2 仓库，每段所有入口一次做齐。
- 范围外：S3 客户 / 供应商、S4 单据 / 序列号、S5 防分叉检查（结构留好接口）；仓位（库位）不在 S2；排序规则不改；不加筛选器。

### 1. 复用
- 扩展现有 `masters/search_rules.py`（COLUMNS、words / pattern，有测试）与 `masters/link_search.py`（SQL 统一实现）；`products/codes.py` 的 `SEARCH_FIELDS`（12-10 盘点修复时建的临时口径）并入新定义后删掉。不新建框架。
- 定义放在 masters 而不放 products：products 已依赖 masters，反过来会成环。

### 2. Frappe 原生
- Link 框仍走原生 `search_link` + `get_query`（`link_search.search`）；列表走 `frappe.get_list` 的 `or_filters`（服务端分页）；分类名、售卖单位条码在 `get_list` 路径上先各查一次有上限的名单（分类 50、单位条码 20）再作 `in` 条件，SQL 路径用子查询。
- 浏览器端过滤只留已整份载入的盘点明细（本来如此）；仓库选项是一家公司的有界小表，内存匹配。
- `check-unbounded-queries.py` 基线只减不增。

### 3. 按类：入口清单

物料（ERP）：

| # | 入口 | 现在 | 改成 |
|---|---|---|---|
| P1 | 库存一览页、CC「库存一览」（`inventory/stock.py`） | 内存，缺 name；单词串整段包含 | `search_rules.matches`（含分类名、name）；单位条码完全相同照旧 |
| P2 | 物料列表、收银台商品搜索、CC「物料」、代录卡片 own_products、物料引导「要改哪件」（都经 `products/service._filters`） | 缺 name、单位条码 | 共用 `or_filters` |
| P3 | 通用 Link 物料框（出入库 / 调整 / 期初 / 收发存导出 / 库存卡物料格） | 缺分类名、单位条码 | `link_search` 物料加两项 |
| P4 | 采购 / 销售单据行物料格（`selection.api_choices`） | 有公司走 P3；无公司另一份 KINDS；回车按码 | 无公司走共用 `or_filters`；回车按码列取 `codes.FIELDS` |
| P5 | LINE 录单「选已有物料」唯一命中自动选上 | 只比 code / express_code / barcode | 比 `codes.FIELDS` 全部码 + 单位条码 |
| P6 | LINE / CC 出入库引导「物料与数量」（`stock_guide`） | 缺分类名、单位条码 | 共用 `or_filters` |
| P7 | 收发存 / 库存报表引导物料（`guide_card`、`guide_inventory`） | 原生 search_widget，缺分类、单位条码 | `get_list` + 共用 `or_filters`（仍按本人权限） |
| P8 | 盘点录入框、盘点引导「记数」（`count.search_count_products`） | 缺 attribute、分类、name、单位条码 | 共用 SQL 片段 |
| P9 | 盘点明细搜索框（浏览器） | `search_text` 缺分类外的单位条码、name | 服务端 `search_text` 由同一定义拼；前端多词按序 |
| P10 | LINE 手机盘点页 `/stocktake` | 只按码完全相同 | 按码查不到时按 P8 同一查询模糊找：一件直接打开、几件列出来点（现有候选列表），没有才出新建 |
| P11 | 扫码 / 按码认物料（`codes.candidates`） | 完全相同，全部码 + GTIN | 不动（已最全） |
| P12 | Cowork 盘点录入框 | 名称、编码、条码 | Cowork 自己声明一份（加分类、仓位），盘点明细已齐 |
| P13 | Express 账套存货大列表（写入前检查） | 读回只有 code、name | 不动：账套读回行只有这两项（施工时再核一次，核出有别的字段再补） |

仓库（ERP）：

| # | 入口 | 现在 | 改成 |
|---|---|---|---|
| W1 | 原生 Link 仓库格 | name + warehouse_code + express_code + 标题 | 不动；测试把 DocType `search_fields` 与定义对照守住 |
| W2 | LINE 录单选仓库（`line_flow._searchable`） | 名称、express_code | 加 warehouse_code、name |
| W3 | 盘点引导选仓（`inventory/guide.py`） | 只比显示文字 | `warehouses` 选项带全部可搜字段，用 `search_rules.matches` |
| W4 | 出入库引导 源仓 / 目的仓（`stock_guide`） | 只比「编号 · 名称」（有 Express 码时手填编号不显示也搜不到） | 同 W3 |
| W5 | 收发存报表引导选仓（`guide_card`） | 只比显示文字 | 同 W3 |
| W6 | 库存报表引导选仓（`guide_inventory`，经 W5） | 同 W5 | 随 W5 |

### 4. 上下游
- 只读匹配，不写数据、不改载荷；Express、CC 桌面版不受影响。盘点行快照不改（明细搜的是物料现在的字段）。

### 5. 隔离与权限
- 各入口原有公司范围、权限条件全部保留：SQL 片段只追加到原 where 里；`get_list` 路径仍按本人权限；分类名单、单位条码名单只用来缩小，不放宽范围（单位条码查到的父物料仍要过原入口的范围条件）。

### 6. 入口
- 网页电脑 / 窄屏、LINE（录单、手机盘点）、CC 引导卡都在表内；相机不改（扫码走 P11）。

### 7. 共用件与连带回归
- `check-impact.py` 输出：物料码 / 盘点 / 主档隔离 / 收银搜索 / LINE 手机盘点 等 40 余项（见本记录末「连带回归」）；按入口逐项记 通过 / 不通过 / 没测到（原因）。

### 8. 成本
- 无外部调用、无新表。物料 like 多两个子查询（分类按名称、单位条码等值，都走索引或小表）；在实验栈大租户样本上量查询耗时。

### 9. 删除、追溯：不涉及（只读搜索）。

### 10. 文案
- 无新增文案。待定一项：LINE 手机盘点输入框提示（见一屏结论）。

### 11. 验收
- 离线：`tests/test_master_search_rules.py` 扩充（定义 = DocType、matches、转义）、受影响模块的离线单测。
- 实验栈（线上同一份镜像，本分支源码）：造一件物料带 P- 编码、内部码 TC-…、条码、二维码、特性、分类、售卖单位条码；两个仓库「1A01-ลาดพร้าว71」式名称 + 手填编号 + Express 码。逐入口按 编码 / 内部码 / 条码 / 二维码 / 名称 / P- 编码 / 分类 / 特性 / 单位条码 / 多词 搜，断言命中；仓库按 名称 / 编号 / Express 码 / 记录号。Desk 入口用无头 Chrome（四语、窄屏）。
- LINE 手机盘点、收银台：接口 + 无头 Chrome 打开页面实测；真手机 LIFF 今天测不到（测试机不可用），记「没测到」。

### 12. 待问
- LINE 手机盘点输入框提示要不要换成「搜索名称或条码」（复用现有词条）。

## 文案清单（改已有文案；用户 12-12 经主会话同意，已登记 `scripts/i18n/copy-approved.tsv`）

| 位置 | 原来 | 改成 | 说明 |
|---|---|---|---|
| LINE 手机盘点页 `/stocktake` 输入框提示（`www/stocktake.html`） | `stock.mobile.codePlaceholder`：Code or barcode / 编码或条码 / รหัสหรือบาร์โค้ด / コード・バーコード | `stock.field.search`（库存页搜索框已在用）：Search name or barcode / 搜索名称或条码 / ค้นหาชื่อหรือบาร์โค้ด / 名前・バーコードで検索 | 现在点「查询」手打名称也能找到；复用现有词条，不新增译文 |

`check-copy.py --report`：新增 0 · 改动 0 · 删除 0 · 拦截 0（页面改引用另一条现有词条，词条本身不变）；第 5 节列出本条登记。

## 「多词按序」与转义有没有让原来搜得到的搜不到（主会话 12-12 (a)）

- 原来各入口的口径只有三种：单列包含整串（物料列表 / 引导 / 盘点录入等 `like %整串%`、库存一览内存比）、几列连成一串包含（盘点明细、
  仓库引导卡比显示的「编号 · 名称」）、已经是多词按序（选择框 `link_search`）。
- 多词按序对前两种只放宽不收紧：整串在某个值里出现 ⇒ 它的各个词按顺序也在；连成一串比的两处（盘点明细、仓库引导卡）照旧连成一串比
  （盘点明细把物料现在的字段也接进那一串；仓库另比显示文字）。测试：`test_master_search_rules.OneDefinition.test_what_a_whole_phrase_found_before_is_still_found`
  （逐个值的各个子串都要搜到，SQL ``like`` 串与内存比两种写法都核）、`test_erp_stock_count_search`（跨两格的整串照样搜到）。
- **唯一收紧**：打的 `%`、`_`、`\` 现在一律当字面量。以前除盘点两处外它们在 ``like`` 里是通配符（打「P_01」会连「P-01」一起搜到，
  打「%」等于全列）；这是有意改的，同盘点已有口径。`test_master_search_rules.OneDefinition.test_percent_and_underscore_are_taken_literally` 守。
- 采购 / 销售单据行物料框回车（按码）：以前按品名与七列（含特性）完全相同，现在按扫码认物料同一份（`codes.candidates`：全部码 + 售卖单位条码 + GTIN 写法）
  加品名完全相同。少了「特性完全相同」（特性不是码，回车按特性认物料本来就不对）；没公司时按码只认本地档（同扫码口径；没公司的账号不常见）。
- LINE 手机盘点：相机扫码仍只认完全相同的码（扫到半截码不把别的物料当成它）；只有点「查询」手打的字对不上码时才按名称等字段找。

## 已知限制

- `link_search.or_filters`（`get_list` 路径：物料列表、收银台、CC 物料、引导卡）按分类名找时先取命中的分类名单，最多 50 个分类
  （`CATEGORY_MAX`）；打的字同时命中 50 个以上分类时，名单外分类下的物料不按分类命中（名称 / 码仍照常命中）。SQL 路径（选择框、盘点录入）没有这个上限。
- LINE 手机盘点按名称找最多列 12 件（`line_mobile.TEXT_MATCHES`），再多请多打几个字。

- （已知问题，不在本分支修）`infrastructure/testenv/run.sh` 的 `copies_scheduler` 用宿主上的卷挂载点（`docker volume inspect` 的 Mountpoint）
  直接改副本 `site_config.json` 来暂停定时任务；在 Mac（colima）上卷在虚拟机里，宿主路径不存在，glob 找不到文件、**静默不暂停**。
  12-12 本机复刻测试环境时改成用一次性产品容器改并回读（`pause_scheduler=1`、`enable_scheduler=0`），且不起定时任务容器。

## 施工记录

一处定义（`apps/pearnly_erp_portal/pearnly_erp_portal/masters/search_rules.py`）：`COLUMNS`（物料 / 客户 / 供应商 / 仓库，= DocType `search_fields`，
测试对照）、`fields`（+ 记录号）、`row_fields`（物料 + 分类名）、`PRODUCT_CATEGORY`、`PRODUCT_UNIT_BARCODE`、`pattern`（多词按序 + 转义）、
`text_matches` / `row_matches`（内存比）。一处实现：`masters/link_search.py` 的 `text_condition`（SQL 片段，物料带分类名、单位条码子查询）与
`or_filters`（`get_list` 用，分类 / 单位条码先取有上限的名单）；仓库内存比 `inventory/warehouses.matching`。

| # | 入口 | 改动文件 |
|---|---|---|
| P1 | 库存一览 / CC 库存一览 | `inventory/stock.py`（`search_rules.row_matches`；删 `inventory/contracts.product_matches` 与旧 `SEARCH_FIELDS`） |
| P2 | 物料列表、收银台、CC 物料、代录 own_products、物料引导 | `products/service.py` `_filters` → `link_search.or_filters`（删 `SEARCH_FIELDS`、`categories.matching`） |
| P3 | 通用 Link 物料框 | `masters/link_search.py` `_conditions` → `text_condition` |
| P4 | 单据行物料格 | `masters/selection.py`（无公司打字 → `or_filters`；回车 → `codes.candidates` + 品名） |
| P5 | LINE 录单自动选 | `integrations/line_items.py` `_products`（准确命中 = `codes.candidates`） |
| P6 | 出入库引导物料 | `inventory/stock_guide.py` `_products` |
| P7 | 收发存 / 库存引导物料 | `inventory/guide_card.py`（`search_widget` → `get_list` + `or_filters`，按本人权限） |
| P8 | 盘点录入框、盘点引导记数 | `inventory/count.py` `count_products`（`search_count_products` 包它） |
| P9 | 盘点明细 | `inventory/count.py` `_with_specs` / `_row_found`；`public/desk/stocktake.js` `detail_found` |
| P10 | LINE 手机盘点 | `inventory/line_mobile.py`（`typed` 时按 `count_products` 找）；`www/stocktake.html` |
| P12 | Cowork 盘点录入 / 明细 | `apps/pearnly_cowork/pearnly_cowork/stocktake/counting.py` `SEARCH_FIELDS`；Cowork `public/desk/stocktake.js` |
| W2 | LINE 录单选仓 | `integrations/line_flow.py` `_searchable` |
| W3–W6 | 盘点 / 出入库 / 收发存 / 库存引导选仓 | `inventory/guide.py`、`inventory/stock_guide.py`、`inventory/guide_card.py`（`warehouses.matching`） |

登记：`scripts/impact/shared-parts.toml` 新共用件 `search-fields` + 入口 `erp.search.fields`；去掉 `stock_guide` 那条已不成立的 not_entries。
后续 S3（客户 / 供应商）直接往 `search_rules.COLUMNS` 补列、列表页改走 `or_filters` / `text_condition`；S5 防分叉检查拦新入口自写字段名。

## 验证记录

证据分层：实现 + 离线 + 本机实验栈；**未部署、无真机、无业务验收**。

- 离线：`test_master_search_rules`（含「以前整串能搜到的照样搜到」逐子串、% _ 字面量）、`test_erp_stock_count_search`（录入 SQL、明细、LINE 手打 / 扫码）、
  `test_erp_portal_access`、`test_erp_inventory_guide`、`test_erp_stock_card_guide`、`test_erp_stock_entry_guide`、`test_erp_line_item_choice`、
  `test_erp_express_direct`、`test_erp_stock_card_export`、`test_erp_collection` 通过；架构、无上限查询、未定义名、文案、共用件登记、产品地图（除真机三行，见下）通过。
  要 Frappe 的几项在线上镜像（`sha256:60a09ed2…`）一次性容器里挂本分支源码跑（同 `ci-candidate-checks.sh` 的 offline 写法）：
  `test_erp_stock_count_search`、`test_erp_portal_access`、`test_erp_line_item_choice`、`test_erp_express_direct` 全部 OK。
  本机按 development.yml 全跑：唯一与本次有关的不过是产品地图真机记录；助手前端几项因本机没装 `frontend/assistant` 依赖（esbuild）失败，与本次无关。
- 实验栈 pearnly-s12（线上镜像 release-20261211-0855 `ghcr.io/skin306152-star/pearnly/frappe@sha256:60a09ed23dbdbf7348174bff11da6bae0b6402e4cd11ee8f2bd82b7e60fa0e0f`，
  挂本分支源码：接口 160 项与浏览器在提交 `7e037d6c6` 的源码上跑；`fa0776477` 只加审查修正（选择框完全相同的内部码 / 二维码排前、无公司回车按码、
  库存一览单位条码查询加 parenttype），离线测试已重跑，2026-12-12）：
  - 接口逐入口（造物料：P- 编码、内部码 TC-…、条码、二维码、特性、分类、售卖单位条码；仓「1A01-…ลาดพร้าว71」+ 编号 2A01S + Express 码）：
    P1–P9 每个入口 11 种搜法命中、2 个反例（单位条码半截、词序倒过来）不命中；P4 回车按单位条码 / 内部码 / 系统编码认到；P5 内部码、单位条码唯一命中自动选上；
    P10 手打名称 / 分类名打开、相机扫名称不模糊找、扫单位条码认到；W2–W6 按仓名、名称里的编号、手填编号、Express 码、记录号命中，别的字不命中。共 160 项，全部通过。
  - 浏览器（盘点页真点）：明细搜索框 + 录入框选择框查询，13 种搜法在电脑宽度与 375 手机宽度全部符合；th / en / ja / zh 四语搜索框提示正确、搜索照常命中。
  - LINE 手机盘点页 `/stocktake`（实验栈假绑定）：提示显示「搜索名称或条码」；手打分类名直接打开那件；「natural oak」列两件候选、点选后打开对的那件；查不到照旧出「新建物料」。
  - 栈已 down，卷、网络、本机运行参数（`~/.config/pearnly-maclab-s12`、`~/.pearnly-maclab-s12`）都已删，回读 `pearnly-s12` 容器 / 卷 / 网络各 0。
- 流程用例 `erp.search.fields`（新）：页面步骤已在实验栈上手动跑通；推分支后由 GitHub 按影响范围跑全部相关流程。
- 没测到：
  - 物料列表页、通用 Link 框、引导卡的浏览器点击（服务端函数已在接口层逐项测；页面不变）；
  - 收银台真机、LINE 真机（测试机 1 / 2 今天不可用，本机未连三星）；
  - Cowork 盘点（改动只在录入查询字段与明细匹配；Cowork 栈今天没起，由流程 `cowork.stocktake.*` 在 GitHub 覆盖）。

真机记录 | erp.scan.line.stocktake.liff-camera | 2026-12-12 | 7e037d6c6 | 三星 SM-A146P | 没测到：测试机今天不可用、本机未连三星，LIFF 要部署到测试租户后才能测 | 改动只在盘点明细搜索框匹配，不碰相机
真机记录 | erp.scan.line.stocktake.liff-camera | 2026-12-12 | e0250de56 | 三星 SM-A146P | 通过 | 本机复刻测试环境（线上镜像 60a09ed2 + 本分支源码，testerp 经隧道切到本机）：ERP-TEST 富菜单「盘点」→ LIFF 打开复刻库的盘点「S12 真机搜索 1212」；明细搜索框按条码 8858868803828、按「apache 1*24」两词按序过滤正确；开始盘点 → 扫码 → LINE 原生相机授权弹出 → 仅允许本次 → 实时画面；三星后置镜头对着 Mac 屏幕全屏 Data Matrix「2856」→ 3 秒内读出，认出物料（内部编码 S12INT0001、条码 8858868803828），出数量格；未保存
真机记录 | cowork.scan.line.stocktake.liff-camera | 2026-12-12 | 7e037d6c6 | 三星 SM-A146P | 没测到：同上 | 改动只在 Cowork 盘点明细搜索框匹配，不碰相机
真机记录 | cowork.scan.line.stocktake.liff-camera | 2026-12-12 | e0250de56 | 三星 SM-A146P | 通过 | 本机复刻测试环境（testcowork 经隧道切到本机）：Cowork-test 富菜单「库存盘点」→ LIFF 打开复刻库的盘点「123」（含加的一行 2856 / S12 Cowork Natural Oak / 仓位 S12-A3 / 分类 S12Floor）；明细搜索框按仓位「s12-a3」、按「cowork oak」两词按序都只剩这一行；开始盘点 → 扫码 → LINE 原生相机授权 → 仅允许本次 → 三星对着 Mac 屏幕全屏 Data Matrix「2856」读出，认出这一行（账面 คลังสาขาบางนา / S12-A3 · 5），出数量格；未保存
真机记录 | erp.line.postback.erp_item | 2026-12-12 | 7e037d6c6 | 三星 SM-A146P | 没测到：同上，要真 LINE 官方号收图与付费识别 | 改动只在「选已有物料」打字后唯一命中自动选上的判定
真机记录 | erp.line.postback.erp_item | 2026-12-12 | e0250de56 | 三星 SM-A146P | 通过 | 本机复刻测试环境（testerp 经隧道切到本机；识别经一条临时 SSH 转发连甲骨文 claude-ocr，复刻栈临时挂线上 ocr.json，测完均撤）：ERP-TEST「采购录入」→ 上传识别 → 选公司 10 → 按票面识别 → 已付款 · 现金 → 发一张测试税票（一行新物料）→ 识别成功（一次）→「逐项选择」→「选已有物料」→ 打内部编码 S12INT0001 → 不列候选、直接选上进入下一问（收单记录回读该行 product=PRD-197819、decided）→ 仓库打记录号 WH-186791 直接认上 → 出卡片（仓库、物料行入库）→ 取消不保存；甲骨文上的这张测试原件已删（inspect 回 original_missing）

变基说明（12-12 晚）：上面三条「通过」记录里的 e0250de56 是变基前的提交；变基到 main 809c29595（窗口① 合入）后无冲突，产品代码内容不变，
对应提交为 cbc6bf500（实现）+ 42c441c54（审查修正）。变基带进来的改动（stock-card.js、inventory/report.py、stock-entry.js、英文译文）不碰这三行的入口。

本机流程（12-12 晚，用户 11-01 口径在本机跑）：`run.py --changed --base origin/main`，实验栈 pearnly-s12-flows（线上镜像 60a09ed2 + 本分支源码），
提交 0a43a41a7（基于 809c29595）、工作树干净：63 个流程 × new / old 数据 × 电脑 / 手机共 205 格，**205/205 通过**，用时 7914 秒；已回写 `pearnly/flows`。
跑完栈已 down，回读容器 / 卷 / 网络各 0。

第二次变基（12-12 晚）：推分支时 main 已到 704286951（走查 O2–O8 / F1：同名公司 / 供应商补分店号、单据里只能新建的物料权限、DMS 卡片词条）。
重叠文件 `line_flow.py`、`link_search.py`、`products/service.py` 自动合并：main 改的是列表名称与新建权限，本分支改的是搜索字段，互不改同一段；
`copy-approved.tsv` 冲突是两边各追加几行，两边全保留。变基后在新 HEAD 上重跑同名闸门（补上 main 新加的 `test_erp_create_in_form.py`）；
流程由推送后 GitHub 的 Flows 按影响范围在新提交上重跑并回写，本机上面那一轮是变基前的提交。

## 只能真机的三行：怎么测（测试机可用后）

前提：测试机能用；按 [测试环境](../development/test-environment.md) 把本分支挂到测试租户（`testenv.sh lab-start / live erp`、`live cowork`，切域名前按规矩先问主会话），
三星 SM-A146P 经 adb 接本机，只用 adb 直达链接打开测试官方号，核对聊天标题再操作（不在聊天列表按坐标点）。

| 行 | 步骤 | 通过 |
|---|---|---|
| `erp.scan.line.stocktake.liff-camera` | ERP-TEST 富菜单「盘点」→ LIFF 打开盘点页 → 打开一份进行中的盘点 → 开始盘点 → 相机弹 LINE 授权 → 扫测试码；关掉弹窗，在明细搜索框按系统编码、内部码、名称、单位条码各搜一次 | 相机有画面、认出商品；四种搜法都只剩那件 |
| `cowork.scan.line.stocktake.liff-camera` | Cowork 测试官方号富菜单「库存盘点」→ LIFF → 同上；明细搜索框按编码、名称、分类、仓位各搜一次 | 同上 |
| `erp.line.postback.erp_item` | ERP-TEST「ซื้อ」→ 上传一张含新物料行的票 →「逐项选择」→「选已有物料」→ 打一件物料的内部码（再试一次单位条码） | 唯一命中直接选上（不再列序号）；问完出卡片，该行是那件物料 |

三行各在本文件追加一条「真机记录 | 行 id | 日期 | 被测提交 SHA | 三星 SM-A146P | 通过 | 步骤与看到的」。

## 合入条件与交接保留

- **主会话 12-12 定（选项 A）**：S1 + S2 整体留在分支，不拆、今晚不进 main；测试机可用、上面三行真机通过并附记录后一起合入。
- 合入步骤：`git fetch` → 变基到最新 `origin/main`（冲突多半在 `scripts/impact/shared-parts.toml`、`tests/flows/registry.toml`）→ 本地跑同名闸门 → 推分支，
  等 Development checks 与 GitHub 上的 Flows（含新流程 `erp.search.fields`）通过 → 向主会话排队 → 快进 main、推送、回读远端 SHA。部署由主会话统一做。
- **交接保留登记**：
  - 分支 `pearnly/search-unify-s1s2-906940`（只在本地，未推远端），工作树 `/Users/skin/pearnly/.claude/worktrees/search-unify-s1s2-906940`；
  - 用途：S1 物料 / S2 仓库搜索字段统一的完整实现与证据；
  - 保留原因：三行只能真机的入口今天测不到（测试机 1 / 2 不可用、本机未连三星），闸门不放行进 main；
  - 解除条件：测试机可用，三行真机通过并附记录 → 按上面的步骤合入 main → 删工作树、本地分支、远端分支；
  - 下次复核：测试机恢复可用时（主线总表「下一批」第 2 项）。
- 实验栈资源：无保留（已全部清掉）。
