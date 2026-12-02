# 需求影响评估：单上记账套兜底（对话外准备也只写对话选中的账套）

分支 `pearnly/ledger-book-on-document`，基线 main = origin/main = 587b7b06b（线上 release-20261201-1448 同一提交）。
任务书：`~/pearnly-devtools/handoff-1130/单上记账套兜底-任务书.md`（含 masters-match-2 补充）。行号以 587b7b06b 为准。

## 0. 需求原文与理解

- 来由：用户 11-10「两本帐，对话框选中的目标是啥就录入啥」（记忆 write-only-selected-ledger）；11-30 22:57 云端真机，代录交单后后台准备按日期另挑账套。主会话 11-30 定为兜底（B），12-02 排为下一批第 1 项（管钱底线）。
- 理解：从 CC 对话 / 代录任务建出来的 ERP 单，建单那一刻把本对话账套记在单上；之后不论在不在对话里准备（每分钟巡检、失败重试、网页「再写一次」、答题后重准备、代录中途出错留下的排队单），都按「对话账套 → 单上记的（只认对话定的）→ 按日期」同一顺序选账套。
- 不在范围：改「同期两本选一次」的记忆；改 MR.ERP 选账套（见 4.4）；改 Cowork（见 4.3，已按票记）；任务必须带账套、CC 不落默认（窗口 F）；主档认领（`masters.py` / `line_items.py` / `line_memory.py`）。

## 0.1 任务书「现状【证实】」在 587b7b06b 上的核对

| 条目 | 587b7b06b 上 | 结论 |
| --- | --- | --- |
| `prepare.py` 选账套只认对话账套、不读 `ledger_book`，共 4 处 | `service_vat_needed` :112、`book_group_needed` :129、`party_needed` :142、`prepare` :193，均 `target.pick(row, date, conversation.wanted(row))` | 成立（行号未变） |
| 「对话 → 单上记的 → 日期」只在 `precheck._book_of` | `precheck.py:802`；它认**任何**记过的 `ledger_book`（含 hold 时按日期写上的） | 成立；补一点：`_book_of` 不区分来由 |
| `stock_entry`、`pos_day` 同样按 `target.pick` | `stock_entry.prepare` :319；`pos_day._cross_year` :358–359、`_book_path` :368、`_exempt_mode` :376 | 成立 |
| push hold 时把按日期选出的那本写进 `ledger_book` | `push._send` :533（hold）、:542（仓未映射）、:544（排件） | 成立（行号由 ~515 变为 533）；hold 且没选出时写 `None`，会**抹掉**单上原值 |
| A1+B 已合入（`conversation.operator_handing_in`） | `conversation.py:51`、`operator.py:950`、`push.queue` :142 | 已在 main |
| poll 小窗口（masters-match-2） | `operator._submit_intake` → `submit_chat` → `entry.post` 提交后 commit；`push.poll` :1044 的 `hands_on` 只含 `tasks.waiting_documents()`（state=queued 且 reason=WAITING_FOR_CC，`tasks.py:590`），不含正在首次交单的收单记录 | 成立，未实测 |

12-01 上线的盘点保存、销售问存货科目组：只改 `stock_entry` 盘点 / 组的取值，不改选账套那一行，不影响结论。

## 1. 现有同类与复用

- 「对话账套」解析：`express/conversation.pinned / wanted`（已有，代录按 `for_task`、引导确定按 `for_session`）。
- 「按指定账套选、不在名单 / 期间外就停」：`target.pick(row, day, wanted)` 已有完整停法（NO_BOOK / PERIOD_OUTSIDE / NO_WRITER / ledger_needed）。
- 「单上记账套」先例：收款 `ERP Collection.book_key` 建草稿时冻结（`collection/service.py:94`），推送只用它；Cowork 票 `push_account_set` 识别时记、推送只用它。
- 结论：**扩展现有**。新增一个共用小函数 `target.wanted_for(company_row, recorded)`（对话账套优先，否则单上记的对话账套，否则 None=按日期），`prepare` 4 处、`stock_entry`、`pos_day` 3 处、`precheck._book_of` 都调它；记账套的点只放在 `push.queue` 一处（所有提交都经它，见第 3 节）。

## 2. Frappe 原生能力

- 5 个单据 DocType（Purchase Document、ERP Sales Document、ERP Stock Entry、ERP Stock Count、ERP POS Day Summary）各加一个隐藏只读 Select 字段 `ledger_book_from`（选项：空 / `conversation`），随 DocType JSON 原生 migrate 建列，**不写补丁**。
- 不用 Custom Field、不手工改库。

## 3. 按类通用

- 类：「所有会写 Express 的 ERP 单」= `push.DIRECTIONS` 的 5 种。
- 记账套点：`push.queue`（采购 / 销售 `entry.post`、旧草稿提交 `purchasing/service.py:337`、库存单 `inventory/documents.py:457`、收银日汇总 `pos_day.py:123` 全经它）。在 queue 里：此刻 `conversation.pinned(公司)` 是 set → 同一事务写 `ledger_book = 账套键`、`ledger_book_from = conversation`。
  - CC 引导确定：`guide_documents.py:289` 已包 `for_session`，queue 里取得到。
  - CC 对话直写建单：请求里有 `frappe.local.pearnly_assistant`，取得到。
  - 代录交单 `_submit_intake`：现在**没有**任务上下文（后台 `tasks._resubmit` 里也没有对话）→ 在 `operator.submit` 里把 `_submit_intake` 包进 `conversation.for_task(batch.task)`（与随后 `push.send(operator=…)` 同一个任务）。
- 网页、LINE 建的单：`pinned` 为 None，不记，行为不变。
- 选账套点（全部改成调 `wanted_for`）：`prepare.py` 4 处、`stock_entry.prepare`、`pos_day` 3 处（`_cross_year` 原单那本仍按原单日期，不变）、`precheck._book_of`。
- 其它按日期选账套、**本次不动**并说明：
  - `api.remember_party_account` :380 只按日期（记对方科目时核科目表用哪本）：不写账，只影响「记不记得下」，列为 follow-up，不在本次。
  - `book_match.py:53` 已经 `for_session` 包着，对话里本来就是对话账套。
  - `api.py:196/223/350` 读 `facts.load(row.ledger_book)`：单上记的就是对话那本，结果更对，不改。

## 4. 上下游数据

### 4.1 全部「对话外准备」路径（读代码证实）

| 路径 | 入口 | 现在怎么选账套 | 改后 |
| --- | --- | --- | --- |
| 提交后后台直写 | `push.queue` → enqueue `push.send`（无 session 时） | 按日期 | 对话建的单按单上记的 |
| 引导确定后台 | `push.queue` 带 `session` → `send` 包 `for_session` | 对话账套 | 不变 |
| 每分钟巡检 | `push.poll` :1063 `send(poll=True)` | 按日期 | 单上记的 |
| 网页「再写一次」 | `api.retry` :415 → `push.send` | 按日期 | 单上记的 |
| 网页答题后重准备 | `api.answer` :334 → `push.send` | 按日期 | 单上记的 |
| 收银日汇总重试 | `api.retry` POS 分支 | 按日期 | 单上记的 |
| 代录中途出错留下的排队单 | 下一轮 `poll` | 按日期 | 单上记的 |
| poll 小窗口（首次交单提交到拿锁之间） | `poll` → `_send(operator=None)` | 按日期；同期一本时还会排出直写件 | 账套对了；见 4.5 再堵「直写抢代录」 |
| 代录交单 / 代录重交 | `send(operator=…)` 包 `for_task` | 对话账套 | 不变 |
| 预检（开始卡） | `precheck._book_of` | 对话 → 任何记过的 → 日期 | 对话 → 单上记的 → 日期（不变，函数换成共用的） |

### 4.2 hold 时按日期写上的 `ledger_book`（任务书待定点 1）

- 建议：**只认 `ledger_book_from = conversation`**；按日期写上的一律不算，准备时仍按日期重选（= 现在的行为）。
- 对旧单零影响的证据：历史单 `ledger_book_from` 全为空 → `wanted_for` 回 None → `target.pick(row, day, None)`，与 587b7b06b 逐字同一调用；单测覆盖「有 ledger_book、无来由」= 现状。
- 配套：`push._send` 在单是对话来由时，hold / 仓未映射分支**不改写** `ledger_book`（现在没选出时写 None，会抹掉对话那本）；排件分支写的就是同一本。
- `precheck._book_of`：现在认任何记过的 `ledger_book`；保留这一步（排在「单上对话来由」之后），因为预检读 hold 时记下的那本出题，与单上 `ledger_needed` 一致；改掉会改变网页单的预检。差异登记在记录里。

### 4.3 Cowork

- 不同样问题：Cowork 票识别时就记 `push_connection / push_account_set`（`ocr/execution/workflow.py:281`；CC 上传时 `assistant/tools.py` 用 `write_scope.pinned()` 的对话账套），自动推送 `push/automation/sweep.py:93` 与待处理推送都只用票上记的，不按日期另挑；对话里预检 `precheck_source.py:75` 还会把它对准对话账套。
- 共用件 `pearnly_core.assistant.ledger` 只读用，不改。结论：Cowork 不改。

### 4.4 云端 Express 成员、MR.ERP

- 云端 Express：账套名单同一份（`cc_desktop.books`，云端成员报的账套也在里面），同一条 `target.pick`，自动覆盖，无单独代码。
- MR.ERP：`mrerp/push._wanted` 对 MR.ERP 公司把对话账套空串当 None（年度账套还没列进对话账套，公司接入第 3 批），一律按日期，且 `picked_for` 已是「对话 → ledger_book → 日期」。queue 对 MR.ERP 公司提前 return，本次不记、不改。MR.ERP 列进对话账套时再按本字段接上（登记为 follow-up）。

### 4.5 poll 小窗口（masters-match-2）—— 定案 D(a')（主会话 12-02）

- 修法 B 不成立：首次交单时任务还在 preparing，`api.start` 先 `products.submit`（收单记录在这里提交并 commit），返回后才 `tasks.attach` 写任务单据行，空档里任务里没有这张单。
- 曾按时间窗做过修法 C（巡检对新建对话单等 5 分钟），主会话否决（按时间猜），已删。
- **D(a')（只改 ERP）**：代录交单提交收单记录时（`operator._submit_intake` 包 `conversation.for_task(任务)` + `operator_handing_in`），`push.queue` 在**同一次写、同一事务**里记下任务号 `ledger_task`；`operator.submit` 每次交单前 `push.claim_task` 把单改记到当前任务（同任务不写）。`push._send(poll=True)` 在行锁内判：单上的任务未结束（`push.task_open`：不是 finished / stopped、共用层现有 `tasks.expired` 为假、任务还在）→ 跳过；结束 / 停止 / 失效 / 删了 → 巡检接走，按单上记的本对话账套写。不按时间。
- 不改 pearnly_core（只读用 `tasks.DOCTYPE` / `FINAL` / `expired`）；Cowork 代录走自己的 `operator_source.submit` 与 Cowork 推送，不经 ERP push，不受影响。
- 行为变化（有意）：交给代录的单（含 P: / S: 已存单据，经 `claim_task`）在任务未结束时，即使停在会自己好的原因上，巡检也不再按直写接，归代录（任务自己的 `wake_waiting` / 重交负责）。
- 呈现与出口（主会话要求核）：任务停在 preparing、巡检不接的那张单——ERP 网页单据列表 / 单据弹窗显示「排队中」（`ledger_state=queued`，现有状态词）；CC 代录对话里它在待录清单里（`operator._ready_rows` 取排队中、无件的单，按 `P:` / `S:` 列出），再建写入计划、点写入即交代录；或停止任务后由巡检接走。「待处理」只列要人处理的（停下 / 失败 / 对不上），排队中的不列，是现有口径，不改。结论：现有呈现够，不新增改动。

### 4.6 收款（A1+B 没核的第 1 条）

- 不同样问题：`create_draft` 时按 `_picked`（对话账套 / 日期）选定并冻结到 `ERP Collection.book_key`（service.py:6、:94），Express 收款推送 `collection/push.py:62` 只用 `doc.book_key`，对话外重试不另选；CC 对话里另有 `guide.py:458` 核草稿那本是不是对话账套。不改。

### 4.7 Express 原生、CC 桌面版载荷

- 载荷不变（只换「选哪本」，选出后同一 `book` 走同一准备），不升载荷版本。Express 原生写法无变化，不需新原生证据；证据是「写账件 `book_key` = 对话那本」。

## 5. 隔离与权限

- 记的是本对话账套键，`pinned` 已按「对话挂的公司 = 这张单的公司」判，跨公司不会记。准备时 `target.named` 只在这家公司（税号 + 分店）名单里找，记了别家的键也会停 NO_BOOK，不会写进别家。

## 6. 入口

- CC 对话直写、引导确定、代录交单：记。网页、LINE、拍照录入：不记、不变。手机端同网页。无相机改动。

## 7. 共用件与连带回归

- `check-impact.py` 输出入口：erp.cc.connect、erp.cc.write、erp.cc.stock-void、cc.operator.page、erp.mrerp.direct、erp.cc.stock-entry、erp.cc.pos-day、erp.cc.pos-refund、erp.cc.collection、cc.operator.start-card、cc.operator.thread、erp.entry.choices、erp.cc.stock-transfer。施工后按实际改动文件重跑，逐入口记「通过 / 不通过 / 没测到（原因）」。
- 新增流程格：`erp.cc.operator.intake.retry-same-book`（代录交单后让写账件失败 → 每分钟重试 → 写账件 `book_key` = 对话那本）；与主档认领的 `erp.cc.operator.intake.other-book` 对齐复用其造数（同期两本），不另造。

## 8. 存储与成本

- 每张单多一个短字段；无外部调用、无固定月费。

## 9. 删除、作废、追溯

- 作废走单上已有的 `ledger_book`（`stock_entry.py:449`），本次让它更可靠（不被 hold 抹掉）。不涉及删除。

## 10. 文案与官方 UI

- 新增 1 条（四语，已报主会话）：单上记的本对话账套没连接时，网页单据弹窗（`api._view` 的 ``reason_text``）与网页 / CC「待处理」（`pending._item` 的 ``reason_label``）说「对话中选定的账套未连接」（`target.recorded_missing_text`），不再用「{日期} 不在已连接账套的期间内」那句（别的账套可能正好覆盖这天，会误导）。状态词沿用「没有覆盖此日期的 Express 账套」；CC 出口沿用 `stop_exits`。
- 不改已有文案；新字段隐藏。

## 11. 测试与验收

- 单测（`tests/test_cc_conversation_ledger_erp.py` 扩）：
  1. 对话里建单 → queue 记 `ledger_book` + 来由；网页建单不记。
  2. 代录 `_submit_intake` 在 `for_task` 里 → 记任务会话那本。
  3. 对话外 poll / retry / answer 准备这张单 → `target.pick` 收到单上那本；同期两本不再停「选账套」。
  4. 旧单（有 `ledger_book` 无来由）→ 按日期，调用与现状一致。
  5. 单上那本已不在名单 / 期间外 → 停 NO_BOOK / PERIOD_OUTSIDE，不另挑；hold 不抹 `ledger_book`。
  6. `stock_entry`、`pos_day` 同上各一条；`precheck._book_of` 顺序。
  7. poll 跳过开着的代录任务里的单。
- 离线回放：载荷不变 → 现有 62 套 / 101 本离线回放在本分支与 587b7b06b 各跑一遍，比对输出逐字一致（回放里的单都无来由字段，走旧路径）。
- 流程：自己的实验栈跑 `erp.cc.operator.intake.retry-same-book` + 受影响的 erp.cc.write / stock-entry / operator.intake 格。
- 真机（交接里写步骤，等主会话排）：testerp 同期两本测试账套（TEST + TEST2），代录交单后断开 CC 让件失败 → 重开 → 等一分钟重试 → Express 里单据落在对话那本；网页「再写一次」同样。

## 12. 要问用户 / 主会话的点

| # | 问题 | 我的建议 | 不定的影响 |
| --- | --- | --- | --- |
| 1 | hold 时按日期写上的 `ledger_book` 重试时算不算 | 不算，只认来由 = conversation | 算的话旧单会被钉在当时那本，期间改了选择 / 换年度会写错 |
| 2 | 单上那本已不在 / 断开 / 期间不覆盖：停还是退回按日期 | 停（同 `target.pick(wanted)` 现有停法；NO_BOOK 每分钟再看，PERIOD_OUTSIDE 要人处理） | 退回按日期就违反「只写对话选中的」 |
| 3 | 对话里本对话账套「未定」时建的单（写入闸一般先拦，少见）记不记一个「未定」标记 | 不记，照日期（网页上没有「定对话账套」的出口，记了会永久卡住） | 记了要另做网页出口 |
| 4 | poll 小窗口用修法 B（poll 侧排除，共用层加一个只读查询） | B | A 要动任务状态机，范围更大 |
| 5 | 与窗口 F 的约定 | 见第 14 节字段约定，F 只引用；F 管任务 / 载荷带账套，不写单据这三列 | — |

## 13. 工作量与排期（机器耗时）

- 预计重叠文件（今晚拼车批）：`express/push.py`（拼车加 `party_of`，在 `_party` 附近；我改 `queue`、`_send` hold 写回、`poll`，不碰 `_party` / `party_of`）。`sales/entry.py`、`purchasing/entry.py`、`line_cards`、`write_precheck/line_ask.py` 不动。拼车合入后变基。
- 步骤：字段 + `wanted_for` + 各选账套点 + queue 记账套 + _send 不抹（约 1 小时）→ poll 排除（共用层，约 20 分钟）→ 单测（约 40 分钟）→ 全闸门（约 25 分钟）→ 候选离线（约 35 分钟）→ 流程格 + 受影响流程（约 45 分钟，用自己的实验栈）→ code-review medium（约 15 分钟）。合计约 4 小时机器耗时，不含等审定与变基。

## 14. 字段约定（本记录为准，窗口 F 只引用；改约定经主会话）

| 字段 | 单据 | 写的地方（唯一） | 含义 |
| --- | --- | --- | --- |
| `ledger_book` | 5 种写账单据 | 建单时 `push.queue`（对话来由）；准备停下 / 排件时 `push._send`（无来由时按日期选出的那本；有对话来由时不改写） | 写进 / 准备写进的 Express 账套键 |
| `ledger_book_from` | 5 种写账单据 | 只 `push.queue` | `conversation` = `ledger_book` 是建单那一刻的本对话账套，对话外准备按它选（`conversation.wanted_for`）；空 = 没有来由，按日期 |
| `ledger_task` | 采购单、销售单 | `push.queue`（代录交单提交时）、`push.claim_task`（交单前改到当前任务） | 这张单归哪个代录任务；任务未结束巡检不接（`push.task_open`） |

单测 `RecordedBookPushTests.test_the_source_field_is_written_only_by_queue_and_the_task_only_by_queue_and_claim` 守写入点。

## 15. 后续项（不在本批）

- 网页上「日期不在账套期间内」（对话来由的单）没有专门出口，只能作废重录或在 CC 里改对话账套（主会话 12-02 记后续）。
- MR.ERP：年度账套列进对话账套（公司接入第 3 批）时，`mrerp.push` 按本字段接上「对话 → 单上记的 → 日期」。
- `api.remember_party_account` 核科目表只按日期选账套（只影响记不记得下，不写账）。
- `book_match.warehouse_code` 在拼库存单单据体时按日期认仓码（主档认领线的文件，仓码各年度通常一致）。
- 结构性修法 D 的共用层版本（(a) `products.submit` 同事务写任务行 / (b) 先 attach 再 submit）：`products.submit` 内部多次 commit，做不到同事务；(b) 要改 Cowork / ERP 共用的 `api.start` 顺序，连带 rehand、重交。本批的 D(a') 已在 ERP 侧按归属判，共用层版本暂不需要。

## 16. 验证（分支 pearnly/ledger-book-on-document，基线 587b7b06b，未变基）

- 单测：`tests/test_cc_conversation_ledger_erp.py` 55 条全过（新增 20 条）；受影响的测试文件逐个跑都过（合跑时与基线同有跨文件干扰，基线合跑也有 9 个错误）。
- 全闸门 `gate.sh`：exit=0（c0e0d7769；之后只改流程脚本）。
- 候选离线 `cand-local.sh offline`（线上镜像 sha256:328ff208…）：LANE EXIT 0。
- 流程（自己的实验栈 pearnly-lbook，用完 down -v，容器 / 卷 / 网络回读 0）：
  - 新格 `erp.cc.operator.intake.retry-same-book` 通过（T.7 / T.8 不同年度：代录交单、任务开着时巡检不接、停止任务后每分钟重试与中途出错的排队单、网页「再写一次」全写 T.7）。
  - `run.py --changed --base origin/main`：45 个流程、110 格全过（两套数据、两种宽度）。
- code-review（medium）：发现 5 / 真问题 4（另 1 条为既有问题）/ 修了 4 / 约 15 分钟。
- 离线回放（62 套 / 101 本）：本次只改「选哪本账套」，载荷与写入代码不变，旧单走与基线同一调用（单测守），未跑，交主会话定。
- 连带回归闸门逐入口：

| 入口 | 结果 |
| --- | --- |
| erp.cc.write（auto） | 流程覆盖通过；冒烟没跑（实验栈已拆，变基后与流程一起补） |
| erp.cc.stock-entry（auto） | 同上 |
| cc.operator.page / cc.operator.start-card（offline） | 通过（test_cc_operator、test_express_operator_code_cc） |
| erp.mrerp.direct（offline） | 通过（test_erp_express_direct） |
| erp.cc.collection（offline） | 通过（test_erp_collection、test_erp_write_precheck） |
| erp.cc.connect、erp.cc.stock-void、erp.cc.companies、erp.cc.pos-day、erp.cc.pos-refund、erp.entry.choices、erp.cc.stock-transfer（manual） | 没测到：要测试机 + CC 桌面版实写 Express，今晚测试机归拼车 / 真机窗口；步骤见交接 |
