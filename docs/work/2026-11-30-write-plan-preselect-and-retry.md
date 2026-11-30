# 写入计划：预选随开始交下（A1）+ 交过一次的代录任务再写（B）（2026-11-30）

分支 `pearnly/write-plan-preselect-and-retry`，基线 main = origin/main = 0d410358e。主会话 11-30 夜定：A1 + B 都做，不做 A2。
原因分析：`~/pearnly-devtools/handoff-1130/新建商品循环-原因.md`（只读查，第 0–4 问）。

## 现象（11-30 夜云端真机，testerp 副本）

ERP 代录采购票 DG-TEST-2106-01（公司 Z1，云端 Express 账套）。写入计划复述「商品：新建并入库，付款：现金（推荐）」。
- 第一次点「写入」，回「失败 1 张：需要处理」，CC 问「明细行还没有选定商品」。
- 选「新建商品并入库」后再点「写入」，回「请求无效」，又问同一题，形成循环。
- 副本上 Pearnly CC Job 0 条，Error Log 0 条。

## 原因（读代码证实）

- **① 预选算不算定，两边口径相反。**
  - 写入计划用共用契约 `contracts.writable`：预选没答也照预选写，所以判可写、复述给用户。
  - 开始时 `hand_in` 不带答案。ERP 收单记录开录 `operator._submit_intake` 要求行 `decided`、付款点过（主会话 11-16「点了才算」），于是整张判「部分行未选物料」不交。
- **② 交过一次的代录任务不能再开始。**
  - 第一次交单有一张失败，任务转 `attention`。
  - `api.start` 见任务不在 `preparing` 就一律「请求无效」，写账件建不出来。

## 影响评估（按需求影响评估模板，缺陷修复，范围小）

- **同类复用**：
  - A1 用共用契约已有的 `contracts.defaults`（LINE「ยืนยัน」一键照预选确认同一个口径）和 `expand`。
  - B 用任务内作答 / 重试已有的 `_refresh` + `_resubmit`。
  - 不新造口径。
- **按类通用**：
  - A1 改在共用层 `assistant.write_plan.start`，所有产品、所有账本的代录交单都带上复述过的预选。
  - B 改在共用层 `express_operator.api.start` / `tasks.rehand`，Cowork 和 ERP 同一条路。
- **上下游**：
  - 产品侧只改 ERP `apply_intake_answers` 一处：付款答案带 `remember: False` 时只写这一张、不按供应商记住。原来按对方的答案照记，带单号的答案也照记，和共用契约「带单号只管这一张、不记」不一致，这次一并对齐。
  - Cowork 交单本来就照预选推，A1 交下的答案带 `remember: False`，Cowork 的 `precheck_source.remember` 过滤掉、不记，行为不变。
- **直写**：
  - 直写的收单记录只经引导卡确定提交，引导卡口径本来就要每题点过，不受 ①。
  - 直写的写入计划开始只放行推送、不交单，不动。
- **记忆**：
  - 预选只用这一次，不按对方 / 公司记住（同 `write_precheck.api.record` 对没答的预选的处理）。
  - 例外只有整家公司一个口径的入账方式 `goods_posting`（`write_plan.KEPT_PROPOSALS`，与 `write_precheck.api.KEPT_PROPOSALS` 同一份，单测核一致；不改共用件 write-precheck，免得牵出只能真机验的 LINE 入口）。
- **隔离权限**：不变。重交仍经产品 `submit`，按任务主人、这家公司核权限；任务按本人加锁读。
- **入口**：
  - CC 对话代录（网页 + CC 桌面版，电脑 + 手机）：写入计划开始、引导卡确定后交代录（`guide/documents.py` 同调 `hand_in`，返回形状兼容）。
  - 页面没有新入口。
- **用户可见文案**：无新增、无改动。新增的只有给模型的工具结果说明（`OPERATOR_SKIPPED_NOTE` / `OPERATOR_NOTHING_HANDED_NOTE`，英文，模型据此如实转述）和结构化原因码。
- **成本**：无新增调用、无新增查询循环（重交逐张走已有的产品 `status` / `submit`，一批有上限）。
- **作废删除**：不涉及。
- **共用件**：`write-precheck`、`assistant` 两件登记的共用件，按连带回归闸门逐入口实测（见下）。

## 改动

- `assistant/write_plan.py`：
  - `start` 在代录交单时带 `agreed_answers(card, write)`，即复述过的预选，`remember` 只对 `KEPT_PROPOSALS` 为真。
  - `hand_in` 回 `nothing_handed_in` 时给模型如实转述的说明；部分跳过时追加跳过说明。
- `express_operator/api.py`：
  - `hand_in(answers=)`。
  - `start` 任务不在 `preparing` → `tasks.rehand`。
  - 一张都不在待录清单 → 结构化 `nothing_handed_in` + 逐张原因（`not_waiting` 或清单给的原因），不再抛「请求无效」。
  - 失效仍回原来那句失效提示，公司不符仍拒。
- `express_operator/tasks.py`：`rehand`。
  - 未完成且结果不是「不明」的：带答案在同一任务重交。
  - 在排 / 在录 → `already_queued`，已入账 → `already_entered`，结果不明 → `last_write_result_unknown`，已跳过 / 已取消照状态，不在任务里 → `not_in_task`。
- ERP `express/operator.py`：`apply_intake_answers` 付款答案认 `remember`。

## 测试

- 单测：
  - `tests/test_write_plan.py`：计划复述过的预选随开始交下（值、归类键、`remember`）；全跳过 / 部分跳过给结构化说明。
  - `tests/test_express_operator_code_cc.py` `HandInAgainTests`：没录成的带答案重交；仍失败保留原因；已入账、结果不明不重交；全跳过是结构化状态；状态词两边一致。原来的「一张都不在清单拒绝」改断言结构化状态。
  - ERP `express/test_operator_intake.py` `AgreedPlanSettlesTheRecord`（候选车道）：**契约一致**。用 ERP 自己出的卡片项 → 共用契约判可写 → `expand(defaults)` 交单，产品不再以「行没定 / 付款没定」拒收，且不按供应商记住；不交预选时照旧留下。
- 流程（电脑 + 手机）：
  - `erp.cc.operator.intake.agreed`：不点开始前卡片直接写入。
  - `erp.cc.operator.rehand`：交过一次一张没录成，再写。
  - `cowork.cc.operator.agreed`、`cowork.cc.operator.rehand`：Cowork 同两格。

## 验证结果（头 6036053c8 起，推送前）

- 单测：`tests/test_write_plan.py`、`tests/test_express_operator_code_cc.py`、`tests/test_express_operator_tasks.py`、`tests/test_express_operator_feed.py`、`tests/test_cc_operator.py` 通过；ERP 契约一致测试在候选车道跑（线上镜像 4b5dec8b）。
- 本机实验栈 pearnly-dailu-lab：
  - 新加 4 条流程 8 格（ERP、Cowork × 电脑、手机）全过。
  - **修前对照**：同一实验栈把站点代码换成未修的 main（0d410358e，前端同样构建），ERP 两条红，原因正是现象本身——「不点卡片直接写入」开录回「部分行未选物料」；「再写一次」开始失败、交 0 张（原「请求无效」）。
  - `--changed --base origin/main`：42 条流程 86/86（新旧两套数据、电脑 + 手机）。
  - 跑完 down -v，0 残留。
- Cowork 两格：实验栈没有能写合成账套的电脑，产品照实回「没有可写入该账套的电脑」。这两格守的是「交到了产品、拿到产品这一次的真实结论、记住的选择不变」，推送写成由 `cowork.pending.operator` 等流程守。
- code-review medium：发现 4，真问题 2（再录一次在重交路径被忽略；跳过原因顺序不稳），已修并补测；2 条不改：预选展开出错时静默丢弃，产品照旧行为；产品交单中途提交会放掉任务锁，是原有问题，记已知问题。

### 共用件连带回归（`scripts/check-impact.py`，命中 assistant 13 个入口）

| 入口 | 结果 | 依据 |
| --- | --- | --- |
| cc.operator.page | 通过 | 流程 cc.operator、cc.operator.replay、cc.operator.stop、cc.sidebar-modes（电脑 + 手机）+ tests/test_cc_operator.py |
| cc.operator.start-card | 通过 | 流程 erp.cc.operator.intake（+ .sales、.new-item、.agreed）、cowork.cc.guide.operator-* |
| cc.operator.thread | 通过（离线 + 流程） | tests/test_express_operator_tasks.py、test_express_operator_feed.py；流程 cc.operator、erp.cc.operator.rehand；执行电脑那一段没测到（实验栈没有 CC 桌面版） |
| cc.assistant / shared.assistant | 通过 | 流程 cc.chat、cc.sidebar-modes（新旧数据、电脑 + 手机） |
| erp.cc.companies | 通过 | 流程 cc.companies |
| erp.cc.chat-push | 通过 | 闸门离线单测 + 流程 erp.cc.guide.*（采购、销售、单据、待处理、作废、打印、MR.ERP） |
| cowork.cc-chat.push / cowork.assistant | 通过（推送到页面这一层） | 流程 cowork.cc.record-reply、cowork.pending.operator、cowork.operator.unknown；写进真 Express 并读回没测到（没有真账套） |
| erp.cc.collection | 通过（离线） | 闸门 tests/test_erp_collection_cc.py（写入计划改动不碰收款工具） |
| erp.cc.stocktake | 通过（离线） | 闸门离线单测；本改动不碰盘点 |
| shared.conflict-catch | 通过（离线） | 闸门 tests/test_conflict_catch_sites.py；清卷全量并发流程没跑（本改动没有新的冲突接住点） |
| erp.page.collections | 没测到 | 收款页不调写入计划与代录交单；--changed 未选中 |
| cowork.cc.troubleshooting | 没测到 | 改动不碰待处理 / 自检 / 改字段工具 |
| control.assistant | 没测到 | 控制面登录入口，改动不涉及 |

## 追加：代录交单时提交出的单不排后台直写准备（11-30 真机 22:57）

- 现象：代录交单时，开始前卡片问账套，推荐的是公司现用那本，不是对话账套。
- 原因【读代码证实】：
  - 代录交单 `operator._submit_intake` → `intake.submit_chat` → `entry.post` → `push.queue`：标排队，并排一件提交后的后台 `push.send`。只有引导确定时才带对话（`conversation.carried()`），代录不带。
  - 后台那件抢在同一请求里紧接着的代录交单（`push.send(operator=…)`）之前跑，对话外按日期选账套，同期两本就停在「选账套」。
  - 同期只有一本时，它还会排出直写写账件，代录这边只拿到 `already_queued`。
- 修法：
  - `express/conversation.operator_handing_in()` 范围。
  - `_submit_intake` 在范围里提交。
  - `push.queue` 在范围里只标排队、不排后台件（只在 enqueue 前加两行）。
- 单测：`tests/test_cc_conversation_ledger_erp.py` 两条（范围内不排后台件、照样标排队；范围外照旧；`_submit_intake` 在范围里提交）。
- 验证（头 00a171a3c）：
  - 全闸门 exit=0。
  - 候选离线 LANE EXIT 0。
  - 实验栈 10 条流程 18/18：erp.cc.operator.intake（+ sales、new-item、agreed）、erp.cc.operator.rehand、no-computer、erp.cc.conversation-ledger、cc.operator、Cowork 两格；电脑 + 手机。跑完 down -v，0 残留。
- 不在本分支：建单时把对话账套记到单上，并让准备也认它（兜底）。任务书在 `~/pearnly-devtools/handoff-1130/单上记账套兜底-任务书.md`。
