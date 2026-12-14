# 搜索框字段统一 S3 客户 / 供应商（2026-12-14）

上游评估：`~/pearnly-devtools/评估-搜索框字段统一-1210.md`（已审定）；S1 / S2 记录 `docs/work/2026-12-12-search-unify-s1s2.md`。本记录 = S3 施工与验证记录。
基线：origin/main `a70570e4a`。分支 `pearnly/search-unify-s3-d26623`，工作树 `.claude/worktrees/search-unify-s3-d26623`。**未推送、未合入。**

## 一屏结论

- **一处定义**（沿用 S1 / S2 的 `masters/search_rules.py`，不另起一份）：
  - 客户：名称、账本编码、税号、电话（带不带横线都认）、简称、分店号、联系人、邮箱 + 记录号；
  - 供应商：名称、账本编码、税号、电话（同上）、分店号、分店名 + 记录号；
  - DocType `search_fields` 同步改成同一份（测试对照守住），原生 Link 框没被包的情况也认同一套；
  - 账套读回的对方档（不是 ERP 主档）另一份键 `LEDGER_PARTY`：编码、名称、核心名、税号、分店号、电话——读回行只有这几样，账套里没有简称、联系人、邮箱（有意不同）。
- **一处实现**：SQL 片段（`link_search.text_condition`）、`get_list` 的 `or_filters`（`link_search.or_filters`，本次补上电话按数字认）、账套读回行的内存比（`search_rules.ledger_party_matches`）。
- **入口**：11 处核过，8 处改、3 处已自动跟上（下表）。收银台客户框的「按名称、电话、邮箱搜」提示现在名实相符（补邮箱，不改文案）。
- **无新增 / 改动文案**；无新表、无外部调用。

## 入口表（施工前逐行与 main a70570e4a 核对）

| # | 入口 | 施工前 | 改动 | 结果 |
|---|---|---|---|---|
| C1 | 通用客户 / 供应商 Link 框（全部网页表单、记录页按客户 / 供应商筛、收款等），经 `link_query_wrap` → `link_search.search` | 名称、账本编码、税号、电话 | `search_rules.COLUMNS` 补列（自动跟上） | 见验证 |
| C2 | 收银台客户框（`pearnly-pos-adapter.js` 原生 Link 指向 ERP Customer，经同一个 `link_query_wrap`） | 同 C1，提示写「邮箱」但搜不到 | 随 C1 补上邮箱 | 见验证 |
| C3 | 采购 / 销售单的客户 / 供应商格（`selection.api_choices`），有公司 | 走 `link_search.rows` | 随 C1 | 见验证 |
| C4 | 同上，没公司打字 | 另一份：名称、编码、税号、记录号 like | 改走 `link_search.or_filters`；回车 / 扫码仍按名称、编码、税号、记录号完全相同 | 见验证 |
| C5 | 客户列表页、CC「列出客户」（`erp_parties`）、客户引导卡（都经 `customers.list_customers`） | 名称、简称、税号、编码、电话整串 like；不认记录号 / 分店 / 联系人 / 邮箱，电话不去横线，不拆多词 | 改走 `link_search.or_filters`（含电话数字名单） | 见验证 |
| C6 | 供应商列表页、CC「列出供应商」、供应商引导卡（都经 `suppliers.list_suppliers`） | 名称、税号、编码、电话；不认分店，电话不去横线 | 同 C5 | 见验证 |
| C7 | LINE 录单选客户 / 供应商（`line_flow._searchable` + `match`） | 库里按 `link_search` 找到后，`match` 又只按名称、编码、税号筛一遍，按电话找到的被筛掉 | `match` 收第 4 项「其余可搜的值」只认模糊命中；只有账本编码、税号整串相同才直接选上 | 见验证 |
| C8 | 收款选客户（ERP 账本档，`collection.service.customers` → `link_search.rows`） | 同 C1 | 随 C1 | 见验证 |
| C9 | 收款选客户（账套读回的客户表，`collection.service._hit`） | 编码、名称、核心名、税号、电话 | `ledger_party_matches`（补分店号；称谓前缀拆开同主档） | 见验证 |
| C10 | ERP 待处理 / 代录选账套里的对方（`express.precheck.search_rows`，代录收单记录经 `operator.intake_search` 同一条） | 只认编码、名称（整串） | `ledger_party_matches`（编码、名称、税号、分店号，多词不论先后）；回给卡片的仍只有编码、名称 | 见验证 |
| C11 | Cowork 待处理 / CC 选账套里的对方（`precheck_source.search`） | 只认编码、名称 | Cowork 自己声明 `PARTY_SEARCH_KEYS`（编码、名称、税号、分店号） | 见验证 |
| — | Vue 页 `frontend/src/pages/purchase/PurchasePage.vue` 的按供应商名筛（`purchasing/service.py:188`） | 只认名称 | 不改：这个页面没有挂路由，用户碰不到；Desk 采购记录页按供应商筛走 C1 | — |
| — | 收银小票 / 收款记录 / 销售记录按客户名搜单据 | — | 属 S4（单据），本批不动 | — |

## 同类核对

| 同类 | 查了什么 | 结论 |
|---|---|---|
| ERP 客户 / 供应商的全部搜索入口 | 全仓搜 `ERP Customer` / `ERP Supplier`、`link_search`、`list_customers` / `list_suppliers`、`customer_name` / `supplier_name` 上的 like | C1–C10 本次一起修；Vue 采购页无入口不改 |
| 账套读回的对方档（ERP 收款、ERP 待处理 / 代录、Cowork 待处理 / CC） | `reported_customers` / `reported_suppliers`、`book_match.parties` 的全部用法 | ERP 两处共用 `ledger_party_matches`；Cowork 一处自己声明（ADR-009 各产品各自声明）。读回行没有简称 / 联系人 / 邮箱，有意不同 |
| Cowork 其它选对方 | `companies/choices.name_parties`、`push/express/catalog_resolver` | 不是用户打字的搜索框（按识别结果认），不动 |
| DMS 客户名册 | `client_intake`、`snapshots/directory` | 不是 ERP 客户 / 供应商，评估已定「名册已齐」，不动 |
| 账套存货 / 科目选择（同一个 `search_rows`） | ERP / Cowork 的 `products` / `accounts` 分支 | 不在 S3 范围（S1 P13 定读回只有编码、名称），照旧 |
| 物料、仓库 | S1 / S2 已做 | `or_filters` 的电话名单只对 `PHONES` 里的客户 / 供应商生效，物料不受影响 |

## 「以前搜得到的现在还搜得到」

- 列表页（C5 / C6）原来是单列包含整串；现在多词按顺序、多认几列，只放宽（同 S1 论证，`test_master_search_rules.OneDefinition` 守）。唯一收紧同 S1：`%`、`_`、`\` 当字面量。
- 单据格没公司（C4）原来是名称 / 编码 / 税号 / 记录号 like 整串；现在是全部字段多词按序，只放宽。
- 账套对方（C9 / C10 / C11）原来整串包含或多词各自包含；现在每个词在任一键里出现（不论先后），只放宽。
- LINE（C7）准确命中口径不变（账本编码、税号整串相同）；模糊命中多认几列。

## 已知限制

- 列表页（`get_list` 路径）电话按数字认时先取一份名单，最多 50 条（`link_search.PHONE_MAX`）；打的数字很短、带横线的档超过 50 条时，名单外的只按原样格式命中。SQL 路径（选择框、单据格、LINE、收款）没有这个上限。
- 记录号也参与模糊比（同 S1）：LINE 里打「cust」会列出很多客户，按「多打几个字」收窄。

## 验证记录

证据分层：实现 + 离线 + 本机实验栈；**未部署、无真机、无业务验收**。

- 离线：`tests/test_master_search_rules.py`（新增 Parties：字段 = DocType、客户 / 供应商各字段命中、账套对方档）、`tests/test_erp_party_search.py`（新，进候选检查：
  列表 `or_filters` 带电话数字名单且范围同列表权限钩子、LINE 第 4 项只认模糊、单据格没公司走同一份、ERP / Cowork 选账套对方按税号分店）、
  `test_erp_large_lists`、`test_erp_collection*`、`test_line_search_and_loading`、`test_erp_write_precheck`、`test_cowork_write_precheck`、
  `test_erp_party_guide`、`test_erp_line_item_choice`、`test_express_operator_code_cc`、`integrations.test_line_intake` 等，在线上镜像
  （release-20261212-1649，`sha256:b27e0159…`）挂本分支源码跑，全部通过。
- 架构、无上限查询、文案（新增 0 · 改动 0）、共用件登记：通过。
- 候选离线（`cand-local.sh offline`，线上镜像 b27e0159 + 本分支源码）：提交 37259921b 上 120 组，LANE EXIT 0。之后的提交只改电话名单范围、列表模块改成用时导入、流程用例与记录，
  受影响的离线测试已重跑通过（见上）；最新提交 5de33432f 上重跑一遍：120 组，LANE EXIT 0。
- 本地全闸门（= development.yml，322 步）：第一轮 320 过；`test_erp_purchase_api.py`（假 frappe 导入供应商模块）已修（0d352f18c）；
  产品地图一项要两条真机记录，见下节，真机前保持红。第二轮（5de33432f，SKIP_NPM_CI）322 步 321 过，只剩这一项。
- 实验栈 pearnly-s3-flows（线上镜像 b27e0159 + 本分支源码）：
  - 新流程 `erp.search.parties`（926cd1236，新 / 旧数据 × 电脑 / 手机 4/4 通过）：客户 11 种搜法（名称一段、两个词、账本编码、税号一段、
    带横线电话、去横线电话、简称、分店号、联系人、邮箱、记录号）在 客户页搜索框 / 客户选择框 / 销售单客户格 / 收银台同款客户框（真打字看下拉）都搜到；
    供应商 9 种（另有分店名）在 供应商列表接口 / 供应商选择框 / 采购单供应商格都搜到；反例（词序倒过来、别人的电话）都搜不到。
  - 浏览器手点（实验栈管理员会话）：收银台同款客户框打邮箱 `pos_probe@probe`，下拉出那位客户（说明列「记录号, 电话」），请求走 `link_search.search` 且带当前公司。
  - LINE 选客户（`line_flow.find`，真库）：电话（不带 / 带横线）、简称、分店号、联系人、邮箱、名称一段、记录号都列出来、不直接选上；账本编码、税号整串直接选上；打不存在的不列。
  - 收款选客户（ERP 账本档，`link_search.rows(ledger_only)`，真库）：按邮箱、去横线电话、分店号都找到。
  - 账套对方（C9–C11）只有离线：实验栈没有 CC 桌面版上报的账套数据。
- 受影响流程（本机，`run.py --changed --base origin/main --jobs 2`，实验栈 pearnly-s3-flows，提交 5de33432f 的源码）：52 个流程 152 格，
  首轮 151/152（`cowork.cc.guide.mrerp-sales` 新数据 / 手机停在答题阶段，同一流程电脑宽度通过，与本批无关），`--rerun-failed` 补跑这一格通过 → **152/152**，3119 秒。未回写 GitHub 状态（分支还没推）。
- 没测到：真收银台页面上的客户框（用同款控件在客户页验的，控件、共用包装、接口都同一个）；LINE 真机、三星（见下节）；Cowork 账套对方的页面点击（离线覆盖）。

### 只能真机的行（12-14 由拼车窗口补验，两行通过）

产品地图按「改到它调用的接口（拿不准按整个文件）」命中两行只能真机的入口：`link_search.py`、`line_flow.py` 被它们调用。
本批对这两行的实际影响：LINE 按行追问里「选已有物料」打字（S1 物料搜索，本批没改物料字段）不变；LINE 选客户 / 供应商这一步多认电话、简称、分店等（C7）；
LINE 手机盘点相机完全不涉及（盘点只用 `text_condition`，本批没改）。

真机记录 | erp.line.postback.erp_item | 2026-12-14 | 0d352f18c | 三星 SM-A146P | 没测到：测试机 1 被别的窗口占用、测试机 2 不可用，真机要先向主会话排队 | 本批改到的是同一流程里选客户 / 供应商那一步（C7）；按行追问本身不变
真机记录 | erp.scan.line.stocktake.liff-camera | 2026-12-14 | 0d352f18c | 三星 SM-A146P | 没测到：同上 | 相机与盘点搜索不在本批改动内，只因 link_search.py 整个文件被它调用而命中
真机记录 | erp.line.postback.erp_item | 2026-12-14 | 900c57d4c | 三星 SM-A146P | 通过 | 拼车分支 pearnly/integration-verify-1214（含 900c57d4c）挂测试机 1 的 ERP 测试栈，记录见拼车工作树 docs/work/2026-12-14-integration-verify.md：ERP-TEST「销售录入」选客户，打 0815551214（客户存 081-555-1214）→ 找到 1 个、点选进下一题；打简称 IVSEARCH → 找到同一客户（测试客户 CUS-233150，测试栈新建）
真机记录 | erp.scan.line.stocktake.liff-camera | 2026-12-14 | 900c57d4c | 三星 SM-A146P | 通过 | 同一测试栈：LINE 菜单盘点 → LIFF 打开 → 仓库框打 02 收窄到 คลังขายส่ง → 新建盘点 → 连续盘点打编码 PN00090 找到物料并保存 → 扫码图标 → 原生授权「仅允许本次」→ 取景正常；测试机 1 全屏显示 PN00090 二维码，三星真相机对屏读出，直接进到物料 ซองน้ำตาล A4 ขยายข้าง（PN00090）的数量页

同一测试栈网页抽查：客户列表按电话数字、小写简称各 1/1；销售单客户框、收款客户框（账套读回，税号）正常。生产镜像 + 拼车源码离线容器里 test_erp_party_search（7）、test_erp_large_lists（3）等 5 个要 frappe 的单测通过（拼车记录 c05a0d67f）。
