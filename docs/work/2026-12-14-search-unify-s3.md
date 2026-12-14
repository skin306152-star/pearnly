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

（施工中补）

### 只能真机的行（排队等主会话安排三星）

产品地图按「改到它调用的接口（拿不准按整个文件）」命中两行只能真机的入口：`link_search.py`、`line_flow.py` 被它们调用。
本批对这两行的实际影响：LINE 按行追问里「选已有物料」打字（S1 物料搜索，本批没改物料字段）不变；LINE 选客户 / 供应商这一步多认电话、简称、分店等（C7）；
LINE 手机盘点相机完全不涉及（盘点只用 `text_condition`，本批没改）。

真机记录 | erp.line.postback.erp_item | 2026-12-14 | 0d352f18c | 三星 SM-A146P | 没测到：测试机 1 被别的窗口占用、测试机 2 不可用，真机要先向主会话排队 | 本批改到的是同一流程里选客户 / 供应商那一步（C7）；按行追问本身不变
真机记录 | erp.scan.line.stocktake.liff-camera | 2026-12-14 | 0d352f18c | 三星 SM-A146P | 没测到：同上 | 相机与盘点搜索不在本批改动内，只因 link_search.py 整个文件被它调用而命中
