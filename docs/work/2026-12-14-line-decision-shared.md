# 直写 / 代录同一行判定共用（12-14 施工记录）

- 评估（已审定）：`~/pearnly-devtools/评估-直写代录同行判定共用-1210.md`；用户 12-10 定两项都按建议：
  ① 已定科目为准（直写、代录都用编码 = 科目码的物料）；② 费用科目改按「对方 × 品名」记。
- 分支 `pearnly/line-decision-shared-696112`，基线 `origin/main a70570e4a`（release-20261212-1649 记录）。随 CC 桌面版 1.12.28 发，服务端同批、先部署服务端。
- 状态：本地提交，**未推送、未合入、未部署**；测试机实测待测试机 1 让出（清单见第 7 节）。

## 1. 对照评估核对当前代码（1.12.27 之后）

| 评估里的位置 | 现在 | 结论 |
|---|---|---|
| `companion/express_operator/masters.py:_plan` 133–134 行把 `direct_account` 当 `non_stock_item`、按品名找 | 仍在（`mode not in STOCK_MODES → NON_STOCK_MODE`） | 本批改 |
| `companion/dbf_detail.py:resolve_line` / `_account_line`（直写：`direct_account` → `ensure_account_item`） | 同评估 | 改为经共用判定，行为不变（开了「按商品记增值税」的账套见 2.3） |
| `express_rules/push/choices.py:resolve` 费用科目段（按 `supplier_subject` 一个键） | 同评估（428–439 行） | 本批改 |
| `mapper.py` 选定科目 → 非库存行改直接科目行；`common.split_by_account` 已支持按行科目拆总账 | 同评估 | 复用 |
| 两产品收写成回执：ERP `express/push.py` 写成分支、Cowork `push/native/completion.success`（代录、直写同一处） | 已有 `written_new_party` 同调先例 | 照它加 `written_line_accounts` |

## 2. 改动点

### 2.1 ① 已定科目为准（CC 桌面版）
- `product_master.uses_account_item(account_dir, mode, account, exempt=…)`：**唯一判定**。`direct_account` 带科目 → 用编码 = 科目码的物料；
  否则按品名。直写 `dbf_detail.resolve_line` 与代录 `masters._plan` 都调它。
- 代录：已定科目的行计划成 `ACCOUNT_MODE`，建档走直写同一个 `ensure_account_item`（单位、品名兜底照传）；科目码是库存品 → 照直写整单交人
  （`ACCOUNT_CODE_IS_STOCK_ITEM`，以前代录会按品名另建一件服务品）。
- 没定科目的非库存行（评估 B 情形）：**不在本批**（任务书只含「已定科目」；B 要物料目录上报科目、直写总账改跟同名品，见第 8 节问题 1）。

### 2.2 ② 费用科目按「对方 × 品名」记（服务端共用写账规则）
- 读（`choices.resolve` → `_line_accounts`）：这一行记过的（键同存货对照 `item_subject`）> 这家对方记过的（`supplier_subject`）> 问。
  - 每条费用行都按行记过 → 不问，单据科目取第一行的；有一行没记过、对方也没记过 → 照旧按对方问一次（题目、键都不变，各入口不用改）。
  - 费用车道（进项税不可抵的小票 / 简易税票，映射器只出一行通用明细）不看按行记的，照旧按对方定 / 问（code-review 第 1 条）；
  - 任务默认（只管自己的票）定了不看按行记的；记的科目不在科目表里当没记过；公司规则低于账套记忆（同现有口径）。
- 映射（`choices.line_account_overrides`，`mapper` 调）：与单据科目不同的行写到行上 `account` → 直接科目行、总账按行拆；**全都相同时载荷一字不差**（单测锁住）。
- 记（`choices.written_line_accounts`）：CC 桌面版写成的进项（RR / HP），每条直接科目行实际记的科目 → 按行的键记下。两产品收回执同调
  （ERP `push.written_line_accounts`、Cowork `completion._written_line_accounts`），**直写、代录同一个回执、同一份记忆**。
  只记人定的 / 记过的（`account_source` ∈ remembered / chosen / choice）；任务默认、公司规则、Express 历史、科目映射、连接默认不记；
  费用车道（进项税不可抵，一行通用明细「ค่าใช้จ่าย」）不记；行上自带存货码的（ERP 前台）不记。
- ERP「这家的单记到某科目」（`api.remember_party_account`）：同时把这家对方按品名记过的改成同一个科目（人说的是整家对方）。
- 销项不变（收入科目按账套记一个）。

### 2.3 同类核对时一起改的：开了「按商品记增值税」的账套
回放发现（3.2）：这类账套里 Express 照物料主档的税码记这一行的税，代录 10-29 起按行的免税 / 应税找物料，直写却不看——同一行两边落不同物料。
按「两条路同一结果」一起改：`product_master.line_exempt(item, per_item_vat)` 一个取法，直写 `resolve_line` 与代录都传给 `uses_account_item` /
`find_item_code` / `ensure_item` / `ensure_account_item`。**没开这个设置的账套直写完全不变**。ISINFO 仍只读一次（`account_rules.detail_settings`
一次取主仓与这一项，`main_location` / `per_item_vat` 都走它；代录 `_per_item_vat` 改调同一个）。

## 3. 接缝与契约

- 服务端 ↔ CC 桌面版：载荷**不变**（`item_mode` / `account` / `items_account` / `code` / `vat_exempt` 原有键，按行 `account` 的直接科目行
  ERP 前台已在用），不升载荷版本。约定写进 `tests/test_companion_contract.py::LineDecisionSharedTest`：
  - 直接科目行的模式名两边同一个串（服务端 `common.ITEM_MODE_DIRECT`、`choices.DIRECT_ACCOUNT_MODE`、CC `product_master.DIRECT_ACCOUNT_MODE`）；
  - 直写 `resolve_line` 与代录 `_plan` 都经 `uses_account_item`（AST 核）。
- 旧版 CC（1.12.27 及以前）收到按行科目的载荷：直写照旧按行科目写（已支持），代录仍按品名找（即本批要修的老问题），不会写错科目。

## 4. 离线验证

| 项 | 结果 |
|---|---|
| companion 全量（`pytest companion/tests`） | 3114 通过、62 跳过 |
| 新增 `companion/tests/test_line_code_parity.py`（同一载荷两份账套，直写落码 = 代录落码；含开了「按商品记增值税」的 3 格） | 11 通过 |
| `companion/tests/test_operator_masters.py`（已定科目行改为科目码品） | 23 通过 |
| 新增 `tests/test_express_rules_line_account.py`（读、映射、写成后记，14 条）并登记进 Development checks | 通过 |
| `tests/test_companion_contract.py`（+2） | 158 通过 |
| ERP / Cowork 回执记下（`test_erp_write_precheck::LineAccountWritten`、`test_cowork_created_stock_count::WrittenLineAccounts`）、ERP 整家对方覆盖（`test_erp_express_direct::PartyAccount`） | 通过 |
| 同类回归：line_choice、cowork_express_choices、guided、write_precheck（两产品）、service_vat、push_fixed、da_automation、account_suggest、desktop_refusals_asked、erp_express_direct、cc_new_masters | 全部通过 |
| ADR-029 静态闸门（`test_express_matrix` / `test_read_layer` / `test_no_direct_table_scan`） | 28 通过 |
| `check-architecture` / `check-unbounded-queries` / `check-undefined-names` / `check-copy`（无文案改动） | 通过 |
| 本地全闸门 `gate.sh`（development.yml 全部步骤） | 通过（首轮循环查库闸门拦 2 处，`# loop-query` 注释改到调用行后过；前端两步在本工作树装依赖后重跑通过） |
| 候选离线 `cand-local.sh` | **未跑**：要先问主会话本机是否有空位 |

## 5. 离线回放（新旧写法逐行比）

脚本 `scripts/express-line-decision-replay.py`（新增）：每本账套取全部活的非库存品（每本最多 200 件），造三种行（A-other 已定另一个费用科目 /
A-own 已定它自己挂的科目 / B 没定科目），新旧两份 CC 代码各求直写落码与代录计划码，逐行归类。只在复制出的工作副本上跑，影子建档不写账套。

**本机能拿到的只有 10 本真账快照**（测试机 70EXP / 69EXP 的历次副本：69EXP_TEST、69EXP_NLTTEST、70EXP\test 几个时点、T9GIS 等），
**62 套 / 101 本全量在测试机上，今天没跑**（见第 7 节第 1 项）。

结果（`unexpected = 0`）：

| 账套 | 按商品记增值税 | 物料 | 四值相同 | expected | direct_aligned | unexpected |
|---|---|---|---|---|---|---|
| hd69test2（69EXP\TEST2 一时点） | 开 | 33 | 34 | 53 | 12 | 0 |
| svb | 关 | 110 | 153 | 173 | 0 | 0 |
| acct（stock-parity 回放账套） | 开 | 189 | 187 | 302 | 78 | 0 |
| hd70after1（70EXP\test 一时点） | 关 | 109 | 152 | 171 | 0 | 0 |
| nbase | 开 | 189 | 187 | 302 | 78 | 0 |
| 69EXP_NLTTEST | 关 | 189 | 189 | 378 | 0 | 0 |
| hd69test（69EXP\TEST 一时点） | 关 | 36 | 38 | 70 | 0 | 0 |
| T9GIS（70EXP T 账套副本） | 关 | 200 | 200 | 400 | 0 | 0 |
| 69EXP_TEST | 关 | 44 | 51 | 81 | 0 | 0 |
| hd70final（70EXP\test 一时点） | 关 | 109 | 152 | 171 | 0 | 0 |
| **合计** | | | **1343** | **2101** | **168** | **0** |

差异逐类解释：
- `expected` 2101（A-other 1126、A-own 975）：全是已定科目的行。旧代录按品名落到同名服务品，新代录与直写一样落到科目码品——**本批要的变化**。
  A-own 也变：即使同名品挂的就是同一个科目，码也从同名品改成科目码品（总账科目不变，明细物料码变），与直写一致。
- `direct_aligned` 168：只在三本开了「按商品记增值税」的账套。164 行是免税物料造的已定科目行（A-other / A-own 各 82）：科目码品不是免税的，
  旧直写落科目码品、新直写与代录一样落同名免税品；4 行是没定科目的应税行（B），同名物料有免税 / 应税两件，旧直写取第一件（免税的）、
  新直写与代录一样取应税的——**第 2.3 节的同类修复，原有不一致**。没开这个设置的 7 本直写 0 变化。
- 没有一行新代码两条路仍不同；没有一行是直写变了却不在上面两类里。

## 6. 同类核对

| 写路 / 题 | 结论 |
|---|---|
| 单据类型 | 采购 RR / HP：本批（①②）。销售 IV / HS：① 同一个落码函数（`dbf_sales` → `write_stcrd_detail` → `resolve_line`；代录 `_plan` 不分方向）；② 不涉及（收入科目按账套记一个）。退货 SR、收银日汇总 HS：照码 / 科目码品，已一致。出入库 OU / PI / JU / TK、调拨 RL：只有库存品按码，不涉及。收款 RE：不涉及 |
| 行类型 | 已定科目行：本批①。没明细补的那一行：已一致（同 `ensure_account_item`）。库存行：已一致（同 `find_stock_item_code` / `ensure_stock_item`）。ERP 前台带码行：已一致（照码）。没定科目的非库存行（B）：未改，见第 8 节问题 1 |
| ERP / Cowork | 读写同一个共用 `choices`（resolve / line_account_overrides / written_line_accounts）；回执两产品同调 |
| 网页 / LINE / CC 引导 / 对话 / 定时 / 文件夹 / 自动推 | 全部经共用写账规则产出载荷，入口不改；问的题、键不变（仍按对方一题），只是按行记过的不再问 |
| 直写 / 代录 | 落码同一个判定（`uses_account_item` + `line_exempt`）；记忆同一个回执处理 |
| 本地 / 云端 Express | 云端 CC 是同一份 companion 代码（`CC-Cloud.zip` 同一提交打包），同一判定；云端实测未做 |
| MR.ERP | 有意不同（另一套主档与写路），不改 |
| ERP 收单卡「ERP 物料」+ Express「物料」两题并一题、ERP 收单按物料记仓（评估 F 情形与第 15 节） | **不在本任务书范围**，未做（见第 8 节问题 2） |

## 7. 测试机实测清单（测试机 1 让出后）

账套：70EXP\test、69EXP\TEST（可写测试账套）；先登记占用表。每格读回 STCRD 明细码、GLJNLIT 科目、STMAS 新建行。

1. **62 套 / 101 本全量回放**：`scripts/express-line-decision-replay.py --old <origin/main companion/src> --new <本分支 companion/src>`，预期
   `unexpected = 0`；`expected` = 已定科目的行代录改用科目码品；`direct_aligned` 只出现在开了「按商品记增值税」的账套。
2. 只读读回 12-05 的 HP0000318（代录）/ HP691205-001（直写）STCRD、GLJNLIT，定实当时 PN00030 挂的科目与 51-03-01-00 的差。
3. 同一张费用票（账套有同名服务品、科目已定 51-03-01-00）直写一张、代录一张 → 两张 STCRD 物料码都是 51-03-01-00、GL 同科目；代录不新建同名服务品。
4. 科目码是库存品编码的账套（造一件）→ 直写、代录都整单交人 `ACCOUNT_CODE_IS_STOCK_ITEM`，代录不开 Express。
5. 同一供应商两张票：第 1 张「ค่าขนส่ง」答 53-01 写成；第 2 张「ค่าซ่อม」改选 53-02 写成；第 3 张两行都有 → 不问，GL 按行拆 53-01 / 53-02，
   直写、代录各一张结果相同（ERP、Cowork 各走一次）。
6. 开了「按商品记增值税」的账套（69EXP\TEST2 / NLTTEST 副本）：免税费用行、科目已定 → 直写与代录同一件免税服务品；应税行 → 科目码品。
7. 库存票直写 / 代录各一张 → 与 1.12.27 相同。
7b. 开了「按商品记增值税」的账套直写**销货**一张（同名服务品免税 / 应税各一件、这一行应税）→ 落应税那件；离线回放只造了进项行，销项这一变化只有单测。
7c. **已知限制（主会话 12-14 定本批不改）**：Cowork 公司页「记住的选择」里按行记下的费用科目行，标签是对方名（与这家对方那一条同名），
    看不出是哪个品名。
9. ③ 没定科目跟同名物料：CC 1.12.28 读回后（目录带 account / income），混行单里一行费用行、品名同 Express 里一件挂 53-xx 的服务品、对方没记科目 →
   直写、代录各一张：STCRD 都是那件服务品的码，GLJNLIT 借方按行拆到 53-xx；销货一张同理（贷方收入科目）。旧版 CC（目录不带科目）照今天写。
10. ④ ERP 收单卡：一张新物料票（多仓公司）在 CC 引导 / 代录开始卡上答「新建并入库」→ 同一张卡上不再出账本那边的「物料」题；下一张同对方同品名
   不再问任何物料题。LINE 按行追问答「全部新建」→ 同样。
11. ⑤ ERP 收单记仓：同一对方同一品名第一张选 WH-2 提交 → 第二张 LINE / 开始卡不再问仓、进 WH-2；同票两行记过不同仓 → 照问；纯服务（都定成只记账）不问仓。
12. 「按商品记增值税」账套：进货（第 6 项）、销货（7b）各一格，直写与代录物料码相同。
13–17. 问题 D（同一物料，ERP 物料单位 แพค、票面 รีม）：引导直写 / 代录 / LINE 复核卡保存 / LINE「编辑」进网页 各一张 → 都写成、ERP 入库按 แพค
   数量照原样、Express 读回同单位同数量；网页手录同物料、人在单位框里选一个物料没有的单位（若能选到）→ 照旧拦。
8. ADR-029 覆盖矩阵受影响的格（`purchase` / `sales` × small / b62 / nlt68 / multi_wh / biga_*，`operator_prepare`）按发版门槛跑，绑定本分支源码树哈希。

## 8. 要主会话定的

1. 评估「要定 1」后半（没定科目时同名品为准、直写总账也跟同名品挂的科目）：任务书只列了「已定科目」，本批没做；要做需 CC 物料目录上报科目 +
   服务端按它定行科目，约 1 小时写代码。做不做、放不放这一批？
2. 评估里的 ERP 收单卡两题并一题、ERP 收单按物料记仓（F 情形、第 15 节）：不在任务书里，本批没做。
3. 回放发现原有不一致（与本批同类、已一并修）：开了「按商品记增值税」的账套，同名物料有免税 / 应税两件时直写取第一件、代录取对税码的那件。
   本批直写改成与代录相同（没开这个设置的账套直写不变）。请确认可以随本批上。

## 9. code-review（medium）

4 条：① 费用车道票被第一行按行科目整张定下 → 已修（`_expense_lane_now`，加单测）；② Cowork 写成回执记按行科目时超长归类键会让 `record`
抛错、拖垮成功回执 → 已修（跳过超长键）；③ 直写销项在开了「按商品记增值税」的账套也随之变化、回放没覆盖 → 写进第 7 节 7b；
④ 公司页按行科目行只显示对方名 → 未改（标签换成「对方 · 品名」会被公司页当对方名出借给别的行），写进 7c。

## 10. 共用件影响（`scripts/check-impact.py`）

命中 express-rules（21 个入口）、cc-dbf-write（9 个入口）。真机实测要点 `cc.desktop.write`、`cc.desktop.operator`、`cowork.express.push`、
`erp.cc.write`（第 7 节 3–7）；`cowork.companies`（公司页「记住的选择」会多出按行记的费用科目行，标签是对方名）人工看一眼；
其余入口未改到、由离线单测锁住。

## 12. 第二轮（主会话 12-14 答复后追加，同一分支）

主会话定：要定 1 后半、评估 ④ ⑤ 都在本批做；「按商品记增值税」账套直写改成看税码随本批上；公司页标签不改。

### 12.1 ③ 没定科目时同名物料为准（评估第 13 节 ③）
- CC 桌面版物料目录加非库存品挂的科目：`account`（ISACC.ACCNUM01 成本 / 费用）、`income`（ACCNUM03 收入），两个上报口同一个函数
  （定时目录 `catalog_probe.with_accounts`、整套主档 `express_masters._products_with_accounts`）。旧版不带 → 服务端照今天的口径。
- 服务端：`report_rules.PRODUCT_CATALOG_KEYS` 收这两键（Cowork `connections.reports`、ERP `express.facts` 净化时留下）；回执新建行仍只带三键，
  下一次读回补科目。
- 判定（`choices.catalog_line_accounts`，进项 `mapper`、销项 `sales_mapper` 同调）：单据科目没定（`account_source = config_default`）、不是费用车道时，
  非库存行的同名物料（规范品名）挂的科目只有一个 → 写到行上，**行仍是非库存行**（CC 直写、代录都按品名落那件物料，总账按行拆到它的科目，
  与 Express 里人手录这件物料一致）。定了科目的照「已定科目为准」；同名几件科目不一的、目录没带科目的不动。
- 契约：`LineDecisionSharedTest::test_the_catalog_accounts_the_desktop_reports_are_kept_by_the_server`。
- 已知范围（code-review 第二轮）：共用写账规则对服务类进项仍先问「费用科目」，所以这一条实际只在不出题、落连接默认科目的路径上起作用
  （混行单的费用行、销项没记收入科目时）。要不要「每行都有同名物料科目就不问费用科目」是产品取舍，**请主会话定**。

### 12.2 ④ ERP 收单卡两题并一题、答一次两份都写
- `line_items.remember_express_items`（LINE 按行追问 `_set_rows` 与开始前卡片 `operator.apply_intake_answers` 同调）：「ERP 物料」答了，
  同一行的 Express 存货对照记忆一并写上（键同共用写账规则 `item_subject`）：只记账 → 记费用、新建并入库 / 出库 → 新建、选已有物料 → 它挂的
  Express 码（没挂码的不写，账本照问对应哪件）。写入计划交来的预选（`remember` 为假）不记（同付款）。
- 同一张卡：还在问「ERP 物料」的行，账本那边同一行的「物料」题先不出（`operator.same_line_once`，按品名认同一行）；答完下一轮按记忆定，不再问。
- 没加、没改文案（沿用现有题面与固定选项）。

### 12.3 ⑤ ERP 收单按物料记仓
- `ERP Line Item Memory` 加 `warehouse`（DocType 随源码，原生迁移）；提交成功时入库 / 出库行记下这一行的仓（`line_memory.learn`），服务行不记。
- 定仓：LINE `_place` 顺序「这一批选过的 > 这几条入库行都记过的同一个仓 > 单仓」；开始前卡片答完行后同样先用记过的仓（`line_items.place`）。
  多仓、没记过、各行不同 → 照问，不推荐默认仓（用户 12-04）。
- **与评估原文的差异，请主会话定**：评估说「推荐只记账、还没定的行不再触发问仓」，但 12-05 R8T-1205-08 的现有口径（测试
  `test_an_undecided_line_recommended_record_only_still_brings_the_warehouse`）是「卡片不会为仓再出一轮，所以同一轮就问仓」，两者在同一张卡里
  不能同时成立（不知道人会不会把它改成新建）。本批保留现有口径（不改），纯服务票只在行都已定成只记账时不问仓（今天就是这样）。

### 12.4 第二轮验证（12.5 并入此节）
- ERP Frappe 单测（生产同版镜像，`erp-unit.sh`）：`test_operator_intake` 36、`test_line_intake` + `test_cc_intake` + `test_book_match` 269，全部通过
  （新增：答一次两份都写、计划预选不记、同卡同一行不问两遍、记过的仓、提交记仓）。
- 服务端：`test_express_rules_line_account` 19（+5：同名物料科目进项 / 销项、定了科目照定的、旧目录载荷不变）；契约 +1。
- CC：`test_line_code_parity` 13（+1：没定科目带同名品科目的行两边都落那件物料）；`test_new_masters` 改为新建行只比三键。
- companion 全量（最终提交）：3116 通过、62 跳过。
- 候选离线 `cand-local.sh offline`（生产同版镜像，提交 e5d09bcad）：119 组，LANE EXIT 0。之后只改了一处默认值写法与共用件登记，没重跑。
- 本地全闸门（最终提交）：只剩 1 处红——产品地图要求 `erp.line.postback.erp_item`（LINE 按行追问，只能真机）同一提交附「真机记录」一行；
  今天测试机与真 LINE 都不可用，按规则「进集成分支，由拼车窗口安排真机，做完带着记录一起进 main」。第二轮中途修过的：Express 默认值闸门
  （目录类别缺省写法改成不新增默认）、共用件登记（`express-rules` 加入口 `erp.line.item-questions`）、前端两步装依赖后通过。
- 产品地图点名要跑的流程（实验栈，未跑）：cc.operator、cc.sidebar-modes、erp.cc.operator.intake 及 .book-item / .new-item / .other-book / .sales。
- code-review（medium）第二轮：2 条 nit——定仓注释与行为不符（已改）、同名物料科目不免「费用科目」题（产品取舍，见 12.1，请主会话定）。

## 13. 只读评估：问题 D（单位不符；12-14 第二版，合并主会话转来的 A / B 根因；待审定，未施工）

来源：`cc-12727-live-test` 问题 D；A+B 修复窗口笔记「修复A-B-根因与D关联-1214.md」——引导直写「同一对方第二张被跳过」（A、B）与代录 O1
的真原因都是 D，自 release-20261120-0939（11-20）起线上一直如此；A+B 窗口只改「卡上说出真原因」，拦不拦的口径归本评估。

### 13.1 链条（只读读代码定因）
1. 第一张（P1，引导直写「新建并入库」）：ERP 随单新建物料，单位 = 票面 รีม。CC 在 Express 建这件存货时 รีม 在本账套单位表（ISTAB）里解析不出码，
   回落账套众数 พค（`companion/product_master` 日志「解析不出合法码 · 回落账套众数」，回执带 `unit_guessed`）。
2. 主档读回同步（`express/masters.py` 商品同步，`PRODUCT_FIELDS` 含 `base_unit / unit / units`）以 Express 为准，把 ERP 这件物料的单位改成 แพค、
   单位表里不再有 รีม。
3. 之后同一物料的票（票面仍写 รีม）：收单 / LINE / 代录交单时行上带的是**票面单位**（`integrations/intake._chosen_lines`：物料来自识别 / 记忆 / LINE 里
   点选，单位原样取票面），ERP 入库流水 `inventory/stock.resolve_factor` 严格换算 → 「单位「รีม」未在「…」中定义」→ 整张回滚。
- ERP 其实已有同类口径：**按品名自动认出的物料**，票面单位不是它的单位就换成物料的基本单位（`masters/selection.own_unit`，采购 / 销售提交时
  `auto` 行用；与网页上选物料时 on_select 一样）。收单这条路的物料不是按名自动认的（`product` 已在行上），所以没走这个换法，落到了严格换算。

**回落众数是不是病根**：是这一次的**触发点**（让 ERP 物料单位从 รีม 变成 แพค），不是整类的病根。整类的病根是「票面来源的行，单位只能取票面、
人没选过单位，ERP 却按人手填的单位严格换算」：识别读错（L2 把 ชิ้น 读成 ชิท）、供应商写法不同（同一件「箱 / กล่อง」）都会撞上，跟建档无关。

### 13.2 五条路现在各是什么结果（同一张票：物料已存在、单位 แพค，票面 รีม）
| 路 | 走到哪 | 现在的结果 |
|---|---|---|
| 引导直写（CC 引导卡，ERP） | `submit_chat` → 网页同一个入账函数 → `stock.apply_lines` 严格换算 | **拦**，整张回滚；卡上原来显示「已跳过」/「未选付款方式」（A+B 窗口改成说真原因） |
| CC 直写落账本（ERP 单已提交、电脑写 Express） | `companion/stock_units.resolve` | **不拦**：按 Express 库存单位、系数 1、数量照原样写，记日志 |
| 代录（ERP 收单交代录） | `operator.submit` → `submit_chat`（同第 1 行） | **拦**，开 Express 之前就被拒，代录块「失败 1 张」 |
| LINE 复核卡保存 | `intake.build_payload` → 同一个入账函数 | **拦** |
| 网页表单 | 人选物料时单位跟物料走（on_select）；按品名自动认的行 `own_unit` 换成物料单位 | 人手录**不撞**；从 LINE「编辑」打开、行上带票面单位的**拦**（实测把单位清空后能写，HP691214-004） |

### 13.3 建议的统一做法（不加确认步骤；Express 不拦的我们不拦；同一张票各入口一致）
1. **一处换法**：`intake._chosen_lines`（LINE 保存、CC 引导直写、代录交单、开始前卡片都经 `intake.build_payload`）里，行上有物料、单位是票面读的
   （人没在单位框里选过）→ 走现成的 `masters/selection.own_unit`：不在物料单位表里就换成物料的基本单位、数量照原样（系数 1）。与 ERP 自动认物料、
   CC 写 Express（`stock_units.resolve`）是同一个结果，三处说法一致。LINE「编辑」打开网页时的预填同一个换法（施工时找到预填入口一并改）。
2. **人手填 / 选的单位照旧严格**：网页表单人选了物料又自己选了单位、库存单（入库 / 出库 / 调整 / 调拨）——单位框里的选项都来自物料单位表，
   对不上是程序错，仍报错。不改 `stock.resolve_factor`（比我第一版建议的「改流水层」范围小、不碰共用库存件）。
3. **建档时的回落众数**：本批不改。Express 原生要么在单位表里加这个单位、要么挑现有的；CC 去写 ISTAB 是新的写表（要登记 ADR-029 读写声明、
   覆盖矩阵加格），评估后另排。引导卡对「随单新建、单位解析不出」的库存品已有一题让人选单位（`companion/guided.py` 147 行一带，载荷 21），ERP
   引导直写那一步有没有出这一题，施工时核实；没出就是同类缺口，一并补。
4. **说法**：A+B 窗口已让卡上说真原因；改 1 之后这一类不再出现，不另改文案。
5. **风险**：票面是包装单位（「箱」= 12）而物料单位表没登记时，按 1 落，数量偏小——与 CC 写 Express 今天的口径（10-25 主会话定）相同，ERP 与
   Express 结存一致；物料单位表补登「箱 = 12」后下一张按换算率。请主会话确认可以接受。
6. **工时（机器耗时）**：写代码约 1 小时（`_chosen_lines` 一处 + 编辑页预填 + 单测：五条路各一条，含人手填单位仍拦）；本地闸门 + 候选离线约 1 小时；
   真机（测试机）：同一物料票面单位不同，引导直写 / 代录 / LINE 保存 / LINE 编辑进网页 / 网页手录各一张，约 40 分钟。
   受影响共用件按 `check-impact` 登记跑（erp.line.intake.submit、erp.cc.write、cc.operator.start-card、erp.trade.line-stock）。

### 13.4 施工（主会话 12-14 审定第二版后）
- `integrations/intake._ticket_units`（`build_payload` 两个方向都调）：行上有物料、单位来自票面、不在物料单位表里 → `masters.selection.own_unit`
  换成物料基本单位、数量照原样。LINE 复核卡保存（`save_card`）、LINE「编辑」打开网页预填（`open_for_edit`）、CC 引导直写 / 代录交单（`submit_chat`）、
  开始前卡片判定（`operator.intake_payload`）都经它；人在网页上自己选单位（`submit` 交来的表单）不经它，照旧严格。
- 测试：`test_line_intake.Payload` +2（进货 / 销货换法、单位表里有的与新物料照旧；四个入口都从 `build_payload` 取行、网页表单不经它），
  `test_operator_intake` 现有用例已守住开始前卡片判定用同一份入参。ERP 单测 256 条通过。
- **已知限制（主会话 12-14 定）**：① CC 新建存货时票面单位在本账套单位表里解析不出、回落账套众数单位这一步本批不改（让 CC 写 ISTAB 是新的写表，
  另评估）；② 票面是包装单位、物料单位表没登记时按 1 落，数量偏小——与 CC 写 Express 今天的口径一致，两边结存一致。
- **核实结果：ERP 引导直写新建物料没有「选单位」题，缺口比预想大，本批没补，请主会话定。** 共用层 `express_rules/push/book_questions.py`
  （单位 / 成本 / 现金科目 / 负库存四题，「CC 桌面版写单时载荷 21 `guided: true` 遇到会停下」那一套）**在生产代码里没有调用方**：
  服务端从不给载荷带 `guided: true`，CC 桌面版 `guided._unit_line` 的严格模式因此不触发，新建存货单位解析不出时一律回落众数（P1 日志即此）。
  要补就是把 `book_questions` 接进写入前置判定（出题、记答、`apply` 写进载荷 21），ERP / Cowork 都受影响，不是「沿用现有题面补一题」的量级；
  估：写代码 3–4 小时 + 闸门候选 1 小时 + 真机。建议另开一项，先查这套是哪个窗口做到一半、当时为什么没接。
- 第三轮验证（问题 D 施工后）：候选离线（提交 0f199f6c8）119 组 LANE EXIT 0；本地全闸门首轮 `test_erp_documents_manual` 一处报错（离线替身里取物料层
  模块失败）→ 物料层只在有物料行时才取，修后通过；全闸门其余只剩产品地图「真机记录」一项（同 12.4，`erp.line.postback.erp_item`）。ERP 单测 256 通过。
  code-review（medium）：无发现。

### 13.5 清单 1：测试机 1 全量回放（12-14 14:54–15:17）

- 账套：测试机 1 `C:\PearnlyStress\<账套服务器>副本`（<账套服务器> 9-05 副本，15 个账套目录、100 本；其中 59 本有活的非库存品），只在复制出的工作副本上跑；
  旧 = origin/main a70570e4a、新 = 本分支 c29577b7e 的 companion/src，测试机 Python 3.11.9。跑完任务与目录已删。
- 结果：**unexpected 0**，3696 件物料；same 5399、expected 5074（A-other 3558、A-own 1516，全是已定科目行代录改用科目码品）、
  direct_aligned 96（A-other 47、A-own 46、B 3）**只出现在三本开了「按商品记增值税」的账套**（59EXP\test 39、63EXP\test 56、63EXP\6309SANG 1）。
  与本机 10 本结论一致。证据在本机 `~/pearnly-devtools/line-decision-1214/replay/`（summary.txt 与逐本 jsonl）。
- 回放脚本顺手修：子进程输出按 UTF-8 读（Windows 默认代码页解不了泰文，首轮 7 本因此报错，修后全量重跑 0 报错）。

## 14. 原生证据：费用科目跟对方还是跟每一行的物料（主会话 12-14 转用户「第三方 erp 怎么做的我们就怎么做」）

只读统计测试机 1 `C:\PearnlyStress\<账套服务器>副本`（<账套服务器> 9-05 真账副本，100 本），进项单 = APTRN RECTYP 3（51390 张），明细 = STCRD POSOPR 0，
总账 = GLJNLIT（VOUCHER = 单号），物料科目 = STMAS.ACCCOD → ISACC.ACCNUM01。脚本与逐本结果 `~/pearnly-devtools/line-decision-1214/native/`。

| 问题 | 原生数据 | 结论 |
|---|---|---|
| 纯费用单的借方科目跟什么 | 22159 张只有非库存行的进项单：21894 张（98.8%）总账借方含每一行物料挂的科目；其中 1431 张一张单多个科目、按行拆 | **跟每一行的物料**（科目 = 这一行物料经 ISACC 挂的科目） |
| 同一供应商不同品名 | 有 ≥2 件不同非库存品的供应商 941 家：900 家（95.6%）落不止一个科目，只用一个科目的 41 家 | **各落各的**，没有「按对方记一个整单科目」 |
| 手录时是否逐行选物料 | 106063 条进项明细只有 1 条没有物料码 | **逐行必选物料**；34165 条非库存行里 14156 条（41%）选的是编码 = 科目码的费用品，其余是具名服务品 |
| 没有明细的单 | 2685 张（5.2%）进项单没有明细行 | 整单只记表头的写法原生存在，只这类单用得上整单科目 |

MR.ERP（已有资料，只读）：费用也是「费用物料」，每件物料主档带 8 个科目（`docs/work/2026-10-08-mrerp-master-defaults.md`），收入 / 费用科目由物料主档的参考科目定
（`docs/work/2026-10-16-da-phase3-design.md` 第 974 行）——同样跟物料走，不跟对方。

**结论（待主会话审定后改代码）**：原生是逐行按物料定科目。按用户「照第三方的做」：这一行（对方 × 品名）没记过 → 问一次并按「对方 × 品名」记住；
这家对方记过的整单科目只在**没有明细 / 一行汇总**的票上兜底（以及作为问题的预选），不再直接盖到新品名上。现状（对方记过就沿用、不问）与原生不一致。

### 14.1 本批其它自定口径对照原生

| 口径 | 原生 | 一致？ |
|---|---|---|
| ① 已定科目落科目码品 | 原生一行一件物料、科目跟物料；41% 的费用行选的就是科目码品 | 一致（定科目 = 选那件科目码品） |
| ④ ERP 物料题与 Express 物料题并一题 | 原生一行只选一次物料 | 一致 |
| ⑤ 按「对方 × 品名」记仓 | 4 本多仓账套：同一供应商同一库存品进过 ≥2 次的 472 组，446 组（94.5%）始终同一个仓 | 一致（原生不记，但人几乎总选同仓；只是预填，各行不同仓照问） |
| D 票面单位物料没有 → 换成物料基本单位 | 54703 条库存进项明细：52864 条（96.6%）用基本单位；非基本单位 1839 条，其中 1698 条换算率记 1 | 基本一致（原生绝大多数按基本单位记；包装单位换算率 1 与已知限制同口径） |
| 费用品落码（科目码品 / 同名服务品） | 两种原生都有 | 一致 |

## 15. 费用科目照原生逐行定（主会话 12-14 审定第 14 节后施工）

- 改在共用 `express_rules/push/choices.resolve`（ERP / Cowork 同一份）：有明细的费用行，这一行（对方 × 品名）记过的照用；没记过、Express 有同名
  非库存品且科目唯一的照那件物料的科目（同人手录选到它，`catalog_accounts`，③ 的匹配抽成共用）；都没有的**每一行出一道科目题**
  （归类键 = 这一行的「对方 × 品名」，标签 = 品名，预选 = 这家对方记过的整单科目），答了按行记住。整单科目只给没有明细、费用车道一行通用明细的票兜底
  （照旧按对方记、按对方问）；任务默认照旧只管自己的票。
- Cowork「历史很一致的科目直接用」（`push/express/decide.py`）由只填第一题改成填这张票每一道费用科目题。
- Cowork 公司规则给的对方科目（人设的规则，不是账套记忆）照旧管整张票、不逐行问（`resolve(party_account_ruled=True)`，同任务默认）；
  规则因科目表没读到先没用时，逐行的科目题也不拿历史顶替（code-review 自查发现）。
- 影响面（要补验的）：没记过品名的费用行多出科目题——引导卡、LINE、网页、代录开始卡都按 `needed` 逐题出；**无人在场的自动推 / 定时任务遇到新品名会停下要人选**
  （以前沿用对方科目照写）。科目题的「怎么定的」：按行答完的票在 Cowork 记成「记过的」而不是「这次选的」（`_account_from` 只看对方那一条），只影响说法。

### 15.1 回放（真账副本 100 本里 54 本有纯费用进项单、49 本跑成；5 本表编码读不了跳过；`scripts/express-account-by-line-replay.py`）

按日期把 22159 张纯费用进项单当来票（34165 行），人照原生答题、写成后按各版回执口径记忆，不读物料目录（最坏情形）：

| 版本 | 问题数 | 落错科目的行 |
|---|---|---|
| origin/main a70570e4a | 2776 | 12259（35.9%） |
| 本分支改前 850e4f502 | 2776 | 12259（同上：按行记忆只记实际落的科目，对方科目盖下去的行记的也是对方科目，自我延续） |
| 本次 | 4590（+1814，约每 12 张票多 1 题） | 61（0.2%） |

- 剩下 61 行集中在 61EXP\test（55）、63EXP\test（5）、59EXP\test（1）：推断是同一品名在 Express 里有几件、挂不同科目，按品名记的键分不出（原生按物料码分）。
- 结果在本机 `~/pearnly-devtools/line-decision-1214/account-replay/`；测试机任务与目录已删。

## 16. 拼车 C2-P2 / P6：同一新库存品第二张被当成科目行（12-14 晚）

- 现象（测试机 1，testerp）：第一张新建并入库写成（回执 new_masters 带新存货码），同供应商同物料第二张出「科目」题、写成直接科目行。
- 根因：`express/push.py::link_products` 写成后把电脑建的码挂到随单建的本地物料（`set_value(update_modified=False)`，不留 Version），
  只挂 `express_code`、不挂 `express_stock`。物料成了「有码、非库存」，`push._lines` 把它当 Express 费用品写服务行，
  本批按行问科目的规则就对它出题。main 上已有此缺陷（以前落对方整单科目、不出题，同样错写成科目行），本批把它暴露。
- 修：码与 `express_stock=1` 一起挂。交给电脑的这些行（随单的货物行、出入库、盘点、收银）都按存货写，电脑建的就是库存品；
  ledger 仍由主档同步补，不影响行判定。单测 `test_erp_express_direct` 242 OK。
- 「写成后立刻回填编码」：已有（`link_products`），只缺库存标记，本次补上，不另做回填。
- 验证：56cf8bc15 候选离线 LANE EXIT 0；全闸门只剩产品地图「erp.line.postback.erp_item 要真机记录」（真机记录在拼车记录里）。
  真 Express 复验交拼车第二车（新品名连发两张）。
