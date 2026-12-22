# 需求影响评估：写账任务必须带账套（本地成员也拒写，不落默认账套）

分支 `pearnly/write-needs-ledger`，基线 origin/main = 587b7b06b（= 线上 release-20261201-1448）。任务书 `~/pearnly-devtools/handoff-1130/写账必须带账套-任务书.md`。
相邻：窗口 E「单上记账套兜底」（`pearnly/ledger-book-on-document`）的字段约定见 `docs/work/2026-12-02-ledger-book-on-document-评估.md`（`ledger_book` / `ledger_book_from`、`target.wanted_for`），本任务只引用、不改它。

## 0. 需求原文与理解

- 原话（用户 12-01，经主会话转达）：「不带账套的写账任务，一律拒绝……所有 erp 应该都这样，现实使用 erp 的人要先登录选账套才开始做业务，这是对的逻辑」。
- 理解：CC 桌面版收到的 Express 写账任务（直写、代录、收款、库存单、作废、POS 日汇总、退货）载荷里没有 `account_set` 时，任何成员（本地、云端）都不写，回报现成的 `NO_ACCOUNT_SELECTION`；不再落到成员默认账套。
- 不在范围：服务端选账套的规则（窗口 E）；MR.ERP 代录（按 target 分走，不找 Express 账套）；只读任务（已是这个口径，见 §4）；云端分支 `pearnly/express-cloud-stage2-build` 不合、不动。

## 1. 现有同类与复用

- CC 端 `companion/src/companion/worker.py`：`_task_settings` 第 87-88 行「没带 `account_set` → `return current`（成员默认账套）」，`task_account_dir` 第 134-135 行同口径。这是要去掉的兜底。
- 同类已做对的：`express_read.resolve`（`express_read.py:120-121`）——只读任务 `account_set` 为空直接 `account_not_allowed`，不读默认账套。写账改成与它同一口径。
- 云端成员版本（7adeef83c，未合 main）只对 `cloud-` 成员拒；本任务按「所有成员」做，覆盖它（见 §12 第 3 条合并顺序）。
- 结论：扩展现有判据，复用 `NO_ACCOUNT_SELECTION` 回报，不新增码。

## 2. Frappe 原生能力

- 不涉及：改动在 CC 桌面版（Windows 客户端）的写前判据；服务端不加字段、不加页面。

## 3. 按类通用

- 类：「CC 桌面版写 Express 账套的所有任务」。`_handle_dbf_task` 是全部 Express 写账（采购、销售、收款 RE、库存单、调拨、作废、POS 日汇总 HS / 退货 SR、代录 Express）的唯一入口，判据放在它取账套之前，一处覆盖全类。
- 不覆盖：MR.ERP 代录（`_handle_dbf_task` 在取账套前按 `target` 分走，载荷约定不带 Express 账套）。

## 4. 上下游数据：服务端派发路径最终结论

两路只读核查（文件:行号，12-02）。结论：**服务端没有任何路径会把 `account_set` 为空的写账件交给 CC**，不需要先修服务端。保证靠三层：
1. 可达行的 path 入库即非空：ERP `cc_desktop/contracts.py:168-170`（空 path 行丢掉，`Pearnly CC Book` 只有 `books.replace` 一个写入口，原生写入被 `documents.py:59、85` 拦）；Cowork `cc_desktop/wire/report_rules.py:169-170、210-213`、旧数据迁移 `connections/pool.py:891-894`。
2. 领单只取这台电脑够得到的账套：ERP `jobs.py` `_claim:351-354、373、438`、`_redeliver:290、304`；Cowork `transport.py:145、174、251/262、313`。
3. 交出前 `wire_location.localize` 把 `account_set` 换成领取电脑的非空 path（`wire_location.py:24-32`；有文件号才补 `account_uid`）。所以排在队里多早的旧件，交出时也一定带账套。

| 入口 | 载荷来源 | account_set | 级别 |
|---|---|---|---|
| ERP 采购 / 销售（网页、LINE、CC 拍票） | `entry.py:174 / 186` → `push.queue:122-146` → `prepare.py:35` → `preflight.py:214-222、295-317` → `jobs.enqueue`（`push.py:572`） | 必带；空则 preflight 停 HELD `account_set_not_allowed:none`、不排件 | 证实 |
| ERP 代录 Express | `operator.py:879` → 同上；`for_operator` 保留位置字段（`express_operator/contracts.py:171`） | 必带 | 证实 |
| ERP POS 日汇总 HS / 退货日汇总 SR | 定时 `hooks.py:373` → `pos_day.nightly:186-196` → `_summarize:123` → `push.queue` → preflight | 必带（任务书「退款推断」已补：doctype 是 `ERP POS Day Summary` doc_kind SR） | 证实 |
| ERP 物料调整 / 出入库 / 盘点 TK | 盘点是按钮：`count.py:971-991` 生成调整单草稿 → `inventory/api.py:186` → `documents.py:457` `push.queue`；载荷 `stock_entry.prepare:359-368`（不经 preflight） | 带；**自身无空 path 检查**，靠上面三层 | 证实（空值不可达为推断） |
| ERP 调拨 / 出入库作废 | `stock_entry.py:426-432、459-467`；作废 `push.py:684-693` | 带，同上 | 证实 |
| ERP 收款 RE | `collection/contracts.py:523`，`collection/push.py:51-54` path 空记 `NO_BOOK` 不排件 | 必带 | 证实 |
| ERP 老 `ERP Stock Count` | 已无 `push.queue(COUNT)` 调用，只有存量单被 poll / retry 再交 | 同库存单 | 证实 |
| ERP 写账队列别的写入口 | `Pearnly CC Job` 唯一写入口 `jobs.enqueue`，调用方只有 `push.py:572、690`、`collection/push.py:61` | — | 证实（grep 全量） |
| Cowork 网页提交 | 前端无账套不提交（`intake-upload.js:988-991`）；后端冻结目标 `targets/freeze.py:101-103` | 必带；空则 ValidationError，不建推送记录 | 证实 |
| Cowork CC 对话 / 引导 / 代录 Express | `tools.py:1009-1024` 对话账套 → 票上账套 → 无则报错；→ `service.py:290-308` → preflight | 必带 | 证实 |
| Cowork guided POS | `pos.py:75/249` 建票必须有账套（`pos_import/service.py:54-56`），推送走同一工具链 | 必带 | 证实（任务书推断项已补） |
| Cowork 待处理推 / 换账套推 / 人工重推 | `pending_api.py:66、195、236` | 票上没账套就报错，不建记录 | 证实 |
| Cowork LINE 保存 / 建单 | `card_save.py:70-72`、`line/flow.py:179` | 必带 | 证实 |
| Cowork 自动推送 / 文件夹 / 定时 | `sweep.py:93、127-129`；`folder_intake/rules.py:72-79`、`push.py:162、176、230` | 必带 | 证实 |
| Cowork「要人选」manual 记录 | `service.py:238` 不带 account_set，但状态 manual，转 pending 只认 prepared（`native/service.py:553-555、589-593、907`） | 永不下发 | 证实 |
| Cowork MR.ERP | `service.py:956`，CC 按 target 分走 | 不带（约定） | 证实 |
| Cowork 写账别的写入口 | `ledger.reserve` 只在 `service.py:238、305、956` | — | 证实（grep 全量） |
| 只读任务（主档、标记、核单、未收发票、回读、科目历史） | ERP `masters.py:382-384`、`check.py:57-60`、`snapshot.py:76-77`；Cowork `readback/contracts.py:96-100`、`history_rules.py:43-47`、`ledger_check.py:25-44` | 都带；CC 端 `express_read.resolve` 空则拒 | 证实 |
| 主档 endpoint 整体读取 | Cowork `refresh.py:315-317、332`；CC `worker.py:1068-1076、1140-1149` | 不带，读 CC 选定的那本 | 证实；**是读不是写**，本任务不动 |

任务书留的两点：
- 「Cowork 没传 `account_set_key` 用连接配置的默认账套」——**对 Express 已不成立**：`connections/model.py:21-25` 的 `EXPRESS_DEFAULT_KEYS` 在 `pool_config`（`:93-98`）读出时剥掉，`read_for_push`（`service.py:659-660`）用剥过的配置，没传就 `selection_invalid` → 报错不建记录。只剩 MR.ERP 用连接里的 `comidyear/seldb`（不在本任务）。
- 只读任务是否也要求带账套：**已经要求**（`express_read.resolve`），不改。

- CC 载荷：不变，不升载荷版本。
- Cowork / DMS：DMS 不写 Express，不涉及。

## 5. 隔离与权限

- 本改动只收紧：没带账套的件从「写进成员默认账套」变为「不写、转人工」。不会多写任何账套；判据在 CC 端（写的一方），服务端三层保证不动。迁移保护（ERP 推送唯一来源、外部写者锁、会话票据、幂等 `task_journal`）不动：已写过的件仍在取账套之前按任务号照上次回执回报。

## 6. 入口

- 网页、手机、LINE、CC 对话、文件夹、定时、自动推送：全部经 §4 的服务端路径，载荷都带账套，用户无感。
- 万一出现（数据库被手改出空 path 等）：
  - ERP：`NO_ACCOUNT_SELECTION` 在 `cc_desktop/wire/ack_rules.py:38` 的 `NEEDS_PERSON_CODES`，直接转人工不烧重试；待处理里 `express/pending.py:159-169` 没有 `express.error.NO_ACCOUNT_SELECTION` 词条，显示现有状态词（不露原因码）。
  - Cowork：现有四语词条 `intake.error.NO_ACCOUNT_SELECTION`（「此电脑的 CC 桌面版中没有此账套或无写入权限……」）。
  - CC 对话：`assistant/stop_exits.py:163` 已映射 `desktop_folder` p2。
  - ERP 原来只有状态词（单据弹窗露原文），按主会话审定补词条，见 §12b。

## 7. 共用件与连带回归

- `python3 scripts/check-impact.py --files companion/src/companion/worker.py` 命中：`cc.desktop.write`（auto）、`cc.desktop.places`（manual）、`erp.cc.stock-transfer`（manual）。逐入口实测记「通过 / 不通过 / 没测到」写在本记录 §11 实测表。
- 冒烟：不新增；离线测试见 §11。

## 8. 存储与成本

- 不涉及：无新数据、无外部调用、无固定月费。

## 9. 删除、作废、追溯

- 作废（`direction=stock action=void`）走同一判据，作废件载荷一样带账套（`stock_entry.py:467`），不受影响。

## 10. 文案与官方 UI

- ERP 新增 1 条 `express.error.NO_ACCOUNT_SELECTION`（四语照搬 Cowork 现成词条，见 §12b）；无改动已有文案。

## 11. 测试与验收

离线（CC，`companion/tests/`）：
- 新 `test_task_account_required.py`（任务书叫 `test_cloud_task_account.py` 改名，那个文件只在云端分支上，main 没有；在 main 上新建）：
  - 无账套无文件号 → `NO_ACCOUNT_SELECTION`、outcome failed、不写一行（本地成员、云端成员各一）；
  - 只带文件号不带账套 → 同上（按主会话口径，§12 第 1 条），且**不走**文件号不符退回队列（否则会无限退回）；
  - 带账套带根、带账套不带根等于默认、带账套带文件号相符 / 不符 → 照旧；
  - 代录 Express 无账套同样拒；MR.ERP 代录不受影响；
  - 已写过的任务号（task_journal）无账套照样按上次回执回报（幂等优先）。
- 改：`test_write_dispatch.py:248` `task_account_dir(cfg, {}) == "S:\\2569\\HOME"` → `""`。`test_worker_payload_gate.py` 408–570 的 7 处调用逐条核过都带 `account_set`，不依赖兜底；其余测试 monkeypatch `_task_settings`，不受影响。
- 契约 `tests/test_companion_contract.py` 补断言：`_task_settings` / `task_account_dir` 对空 `account_set` 不回成员默认（源码与行为两层）；`_handle_dbf_task` 里「没带账套」的判定在文件号核对之前；服务端 `wire_location.localize` 有 path 时一定写 `account_set`（现有 `test_the_substituted_location_covers_what_the_helper_reads` 保持）。
- 全套：CC 全部测试、全闸门 `gate.sh`、Companion 检查；若做 §12 第 2 条服务端加固，再跑候选离线 `cand-local.sh`。code-review medium。

测试机（要先问主会话借，装测试版 CC 也要先问）：`companion-build.yml` 打本分支测试包装到测试机1，testerp 先确认公司现用账套是 69EXP\TEST（不是那 3 家真客户），各写一张：ERP 采购直写、代录 Express、收款 RE、库存单（物料调整）、POS 日汇总，再 Cowork（testcowork）直写一张 → 照常写入、读回一致。拒写那条服务端造不出来（§4 三层），只在离线测试证明，如实记「测试机上没测到（服务端不可达）」。

## 12. 主会话审定（12-02）

1. 只带 `account_uid` 不带 `account_set`：**也拒**，走 `NO_ACCOUNT_SELECTION` 转人工，不退回队列。
2. `stock_entry.prepare` 不加固；三层保证各由哪条测试守着列在 §12a，缺的补服务端单测（纯测试）。
3. 与云端分支的冲突：谁后合谁改（见交接）。
4. 词条：不按「不可达就不管」处理，核三处显示，缺原因的复用现成词条，确实没有再新增（见 §12b）。

### 12a. 三层保证与守护测试

| 层 | ERP | Cowork |
|---|---|---|
| ① 可达行位置非空 | `tests/test_cc_desktop_channel.py::Contracts.test_books_from_a_heartbeat`（`{"path": ""}` 被丢） | **补** `tests/test_cowork_express_account_sets.py::Whitelists.test_a_reported_account_set_without_a_location_never_becomes_a_reachable_row`（`report_rules.account_sets`） |
| ② 只交给够得到的电脑 | **补** `tests/test_cc_desktop_channel.py::Queue.test_a_job_always_leaves_with_this_computers_account_set_and_only_to_a_computer_that_reaches_it`（这台没报的那本不交） | `tests/test_cowork_express_dispatch.py::…test_only_a_computer_that_reaches_the_account_set_may_take_it`、`…test_a_computer_that_reaches_nothing_never_gets_a_write` |
| ③ 交出前换成这台的非空写法 | 同上那条新测试（排队时 `account_set` 为空，交出时非空、`account_dir` = 这台 path） | `tests/test_cowork_express_dispatch.py`（`localize` 换写法、path 空不编，约 220-232 行）；契约 `tests/test_companion_contract.py::WriteDispatch.test_a_write_task_without_an_account_set_is_refused_before_the_uid_check` 钉 `localize` 写 `account_set` |
| CC 端最后一道 | `companion/tests/test_task_account_required.py`；契约同上（拒写在文件号核对之前、写过的先按回执、两个解析函数空账套不回默认、码在服务端转人工名单） | 同左 |

### 12b. 拒写后三处显示（核实，文件:行号）

- Cowork：网页列表 `p.intake_push_reason`、待处理、CC 对话、LINE 卡片都按 `intake.error.<码>` 取词（`push/export_facts.py:34-48` 同一做法），现成四语词条 `intake.error.NO_ACCOUNT_SELECTION`「此电脑的 CC 桌面版中没有此账套或无写入权限，请检查 CC 桌面版所选账套」——**有原因**。
- ERP：网页待处理、LINE 卡片（`integrations/line_cards.py:371-377`）、CC 对话工具（`express/cc_tools.py:200`）、收款（`collection/texts.py:91`）、库存引导（`inventory/stock_guide.py:960`）都走 `express/pending.reason_label`（`:161-165` 取 `express.error.<码>`），单据弹窗 `public/desk/transactions.js` 同名取词——**原来没有这条词**：待处理 / LINE / CC 对话只有状态词，单据弹窗露英文原文 `[NO_ACCOUNT_SELECTION] …`。
- 修：ERP 术语表新增 `express.error.NO_ACCOUNT_SELECTION`，四语**照搬 Cowork 现成那条**（同一件事两产品同一句；CC 回这个码最常见的原因就是「这台电脑没有这本 / 不能写」）。`check-copy`：新增 1、拦截 0；标黄 R-LEN↑ R-SENT（与 Cowork 原词条相同的长度与两句式）。独立提交，与 CC 改动互不依赖。
- CC 对话的下一步建议：`assistant/stop_exits.py:163` 已映射 `desktop_folder` p2，不改。

## 12c. 原先要问主会话的点（已审定，留档）

| # | 问题 | 我的建议 | 不定的影响 |
| --- | --- | --- | --- |
| 1 | 只带 `account_uid`、不带 `account_set` 的件也拒吗 | **也拒**。依据：① 服务端只在 `localize` 换了非空 `account_set` 时才补 `account_uid`（`wire_location.py:31-34`），这种件现网造不出来；② 文件号只能证明「这本是登记过的那本」，不能证明是人选的那本，照用户「先选账套」口径应拒；③ 判据收成一句「没 `account_set` 不写」，最简单。拒的方式走 `NO_ACCOUNT_SELECTION` 转人工，**不走**文件号不符的退回队列（退回会被反复派回、空转） | 不拒：要保留「只 uid → 默认账套 + 核文件号」分支，和云端分支 7adeef83c 的写法一致 |
| 2 | 服务端要不要加固 `stock_entry.prepare`（唯一不经 preflight 也无空 path 检查的载荷生成处） | **不改**。三层保证在、领单时一定覆盖；加了也造不出测试场景，且多一个服务端部署依赖。CC 端拒写就是最后一道 | 改：小改（空 path 停 `NO_BOOK` 同类），要跑候选离线、随服务端部署 |
| 3 | 与云端分支 `pearnly/express-cloud-stage2-build` 的合并顺序 | 本分支先合时，云端分支变基时丢掉它 `worker.py` 的 `_cloud_member` 两段和 `test_cloud_task_account.py::test_a_local_member_still_falls_back...`（本分支已覆盖所有成员）；云端先合则本分支变基时把 `_cloud_member` 并掉（任务书第 2 步原意） | 两边都改同一段，后合的一方要处理冲突 |
| 4 | ERP 待处理要不要补 `express.error.NO_ACCOUNT_SELECTION` 词条 | 不补（不可达；现有显示状态词不露码） | 补：新增四语词条一条，过 check-copy |

兼容矩阵（不需要两段式，服务端与 CC 各自独立发）：

| | 现网服务端 587b7b06b 及更早（10-23 ADR-025 起 ERP、Cowork 一直带账套） | 本分支服务端（不改服务端代码） |
|---|---|---|
| 现网 CC 1.12.26 及更早 | 现状 | 同现状 |
| 新 CC（本分支） | 所有现网路径都带账套 → 照常写；只有不可达的空账套件转人工 | 同左 |

发版顺序：本任务不改服务端（若主会话定 #2 要改，服务端提交独立，与 CC 无先后依赖）。CC 改动随下一版正式版，按 `companion/README.md` 改 `version.py`、合 main 后由主会话发；README 版本段补一条「不依赖服务端」。

## 13. 工作量（机器耗时）

- CC 改动 + 离线测试 + 契约断言：约 0.5 小时。
- 全闸门 + CC 全套 + code-review medium：约 1.5 小时（含修复重跑）。
- 测试机打包（`companion-build.yml` 约 20 分钟）+ 五类各一张实测：约 1 小时，另等借测试机。
- 合计约 3 小时机器时间，不含等审定与等测试机。

## 14. 12-22 移到现主线时重核（基线 f0ca030b1）

分支落后约 1470 个提交，没有变基，按现主线逐条重核后移植。结论不变：**没有任何路径会把不带账套的 Express 写账件交给 CC**。

- 交给电脑只有四个出口，全部过 `wire_location.localize`，位置取自这台电脑可达行（位置非空才成行）：ERP `cc_desktop/jobs.py` 的 `_claim`、`_redeliver`
  （都经 `_job`）；Cowork `companion/transport.py` 的 `_claim`、`_redeliver`（都经 `_deliver`）。够不到这份账套的电脑一律跳过。
- `_deliver` 不换写法的只有 MR.ERP 代录（`spelling` 为 None），CC 在判账套之前就按目标分走。
- 排件入口仍只有：ERP `express/push.py` 两处、`collection/push.py` 一处；Cowork `push/application/service.py` 三处 `ledger.reserve`。
- 12-03 之后新增的，都是往同一份载荷里加键或改派规则，不新开出口：允许负库存、部门 / 不记部门、收款日期、服务税口径、单据参考号；
  多电脑改派、替写、让位、失败换台（仍在 `_claim` 里挑电脑）；丢了的单重发（`_redeliver`）；云端 Express 的电脑走同一条 Cowork / ERP 通道。
- 桌面端 `_handle_dbf_task` 仍是全部 Express 写账的唯一入口。开工前按任务取账套的另两处（`task_account_dir` 探占用、代录开工前建主档）同样不落默认账套。
- ERP 词条 `express.error.NO_ACCOUNT_SELECTION` 已在主线，这次不重复加。
- 矩阵：旧桌面版 × 新服务端、新桌面版 × 旧服务端都照常写（两边服务端一直带账套）；不带账套的件新桌面版拒、旧桌面版会写默认账套，但造不出这种件。
