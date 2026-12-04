# 「未选账套」卡上没有入口：候选为空单列、有候选未答一律重问（12-05）

- 分支 `pearnly/ledger-needed-entry`，工作树 `.claude/worktrees/ledger-entry`，基线 `origin/main` 59f085de7。
- 状态：本地实现与离线检查完成，**未推送、未合并、未部署、未上测试站**；真机三格待拼车。
- 定因（只读，主会话审定）：side-session-notes `未选账套无入口-定因与同类核对-1205.md`。

## 现象

testerp 真机：ERP 网页 CC 直写收单卡「已识别 1 张 · 未选账套 1 · 拒绝 / 写入(灰)」，那一行
（`div.cc-op-line[data-slot=cc-guide-held][data-reason=not_writable]`）点了没反应；底部只有公司、月份胶囊，点公司胶囊没弹窗；
代录同样没有账套胶囊。testerp 上 `cc_projects.ledgers(公司, "2026-12", "", 用户)` 两家公司两个账号都回
`{"options": [], "default": ""}`，`books.for_company` 0 项（「Pearnly CC Book」表为空）——候选为空。

## 定因

1. 候选为空时：卡上的账套题只在「有候选、没定」时出（`guide/documents.py` `ledger_question`），写入侧却把「候选为空」也当「未定」
   （`ledger._view` 回 `needed` → ERP `conversation.pinned` key 空 → `target.pick` 停在 `ledger_needed` → 卡上「未选账套」）。
   题说「没得选、不问」，判定说「没选、写不了」，卡上只剩灰按钮。
2. 有候选、问过没答 / 没存上：账套题 key 进了 `asked` 被过滤，复核里这几张按「写不了 · 未选账套」分组，不进「待选择」组，
   「重新选择」也问不出来。

## 修法（两个缺口一起按类修）

**共用层一种新状态**：`pearnly_core/assistant/ledger.py` 加 `NONE = "none"`：一本可选的都没有时 `resolved / current` 回 `none`
（不再回 `needed`）；`view()` 带 `status`；给 CC 的 `NONE_NOTE` 说没有账套、不叫它问。选定的那本没连上（`missing`）照旧按「未定 +
missing」说，剩 0 本也不改说成没有账套。

**各产品据此报「没有账套」**：

| 位置 | 改后 |
|---|---|
| ERP `express/conversation.py` | `pinned` 回 `status: none`；`wanted` 回记号 `NO_LEDGER`；`none(pin)` |
| ERP `express/target.py` `pick` | `NO_LEDGER` → `express.account_set_missing`（不带 `missing`）；判定 `_state` 随之报 `no_account_set`（「没有账套」） |
| ERP `express/precheck.py` `_book_of` | 记号不当账套键（回空） |
| ERP `express/cc_tools.py` `_ledger_refusal` | `none` 回 `no_account_set` + 空名单 + 说明（与公司说明一致，不再「回空名单叫它问」） |
| ERP `masters/cc_tools.py` 公司资料 | `conversation_account_set.status = none` + 说明 |
| ERP `collection/service.py` `book_for` | `none` 抛「没有账套」（`texts.explain` 那句），不出空的账套题、不改问收款日期；收款引导账套那步因此给事实 |
| ERP `collection/plan.py` | 判定回 `no_account_set` |
| ERP `express/pending.py` | 对话里停在 `ledger_needed` 的单：`reason_code = choice_needed`、带 `doc_id`（对话尾部卡片 / 待处理引导交给单据引导时出账套题） |
| Cowork `assistant/write_scope.py` | `pinned` 保留 `none`；`needed()` 遇 `none` 回 `no_account_set`（空名单）；写入闸、`aim`、判定 `precheck_source._aimed` 同走这里 |
| Cowork `assistant/company_tools.py` | 公司资料说没有账套 |
| Cowork `guided/readback.py`、`guided/folder_task.py` | 账套那一步候选为空且 `none`：事实「没有账套」（原来说「只能回读 Express」/ 空选项） |

**引导卡（共用 `guide/documents.py`）**：

- `stage()`：本对话账套题不受「问过」过滤，账套没定就一直挂着，直到选定（选一次经 `ledger.choose` 记在会话上）。
- `_held_reasons()`：「未选账套」写不了的单归进「待选择」组（可点「重新选择」，重出账套题）。
- `card_for()`：出了账套题时，事实行不再重复列「未选账套」。
- 写不了、原因归 `stop_exits` 的 `company_link`（没有账套、账套属于别家 / 断开）：复核组带 `act: connect`，题卡带 `card.act = connect`；
  `stop_exits` 的 `no_account_set` 标 live。
- 前端：`guide-review.tsx` 那一行右侧、`guide-operator.tsx` 事实行下给「连接」按钮（`ConnectButton`，`openSettings("connections")`，
  同选公司弹窗一家都没有时那枚；没有「连接」这一栏的地方不出），用现成词 `st.connect`。

## 同类核对（定因文件 13 个入口，改后行为）

「能」= 当场选、选完接着走；「报事实 + 连接」= 卡上「没有账套」并给设置里的「连接」入口。

| # | 入口 | 有候选、未定 | 候选为空 |
|---|---|---|---|
| 1 | ERP 网页 CC 直写 · 引导卡（收单 / 交文件） | 能：账套题一直挂着；复核里「未选账套」进「待选择」可重问 | 报事实 + 连接（不出题、写入不再是无去处的灰按钮） |
| 2 | ERP 网页 CC 代录 · 引导卡（开始前） | 能（同 1，`stage` 共用） | 报事实 + 连接（同 1） |
| 3 | ERP CC 打字 `pearnly_guide` | 能（同一 `card_for`） | 报事实：`nothing_to_ask` + `not_writable` 原因 `no_account_set`，与公司说明一致；打字卡不走引导运行，没有连接按钮 |
| 4 | ERP CC 推送工具（直写） | 能（ask_user + `pearnly_conversation_ledger`，原样） | 报事实：`no_account_set`、空名单、说明不叫问（矛盾已消） |
| 5 | ERP / Cowork 写入计划卡 | 不能当场选（原样，`ledger_needed` → 停下出口 `ask("ledger")`，CC 再问） | 报事实：跳过原因 `no_account_set`（停下出口 `act("company_link")`） |
| 6 | ERP 收款引导（直写） | 能（原样） | 报事实：账套那步给「没有账套」那句（`_explained`） |
| 7 | ERP 网页待处理（对话里停在 `ledger_needed`） | 能：行带 `doc_id`、`choice_needed`；待处理引导 / 对话尾部交给单据引导时出账套题。网页单据页照旧按日期选 | 不涉及（候选为空时不再停在 `ledger_needed`，停在「没有账套」，照旧报日期与已连接账套的期间） |
| 8 | ERP LINE 收单 / 网页单据页（对话外） | 不涉及本对话账套（原样：同期几本问一次） | 不涉及（原样如实说没有账套） |
| 9 | Cowork 网页 CC 直写 / 代录 · 引导卡 | 能（同 1） | 报事实 + 连接（写入闸回 `no_account_set` → 判定写不了 → 卡上「没有账套」） |
| 10 | Cowork CC 推送 / 工具 / 文件夹任务 / 读回 | 能（原样） | 报事实：推送 `no_account_set`；文件夹任务、读回账套那步「没有账套」 |
| 11 | 右栏账套行 / 新建页账套胶囊 | 能（原样） | 不出这一行（原样；`view` 已带 `status`，右栏显示「没有账套」一行未做，见「没做到」） |
| 12 | 已有对话输入框底部 | 不涉及（设计如此，只放月份 / 分店） | 不涉及 |
| 13 | 选定的那本此刻没连接（`missing`） | 能（原样） | 剩 0 本时仍按「选定的账套未连接」说，不改说成没有账套 |

**底部公司胶囊点了没弹窗（第 4 项）**：不同源。已有对话的公司胶囊（`projects.tsx` `SessionChin`）设计就是打开右侧会话栏并展开公司卡，
不弹选择公司窗口；只有新建页的公司胶囊弹选择窗。与候选为空无关，**记此待定**（要不要改成弹窗由主会话定）。

## 界面文案

没有新增、改动文案：卡上用现成词条「没有账套」（`guide.reason.no_account_set`）、按钮用现成的「连接」（`st.connect`）。
给模型的说明（只给模型，不扫）有新增 / 改写。

`python3 scripts/check-copy.py --report`：

```
## 界面文案清单 基线 59f085de → 59f085de（工作树，含未提交）
新增 0 · 改动 0（已登记 0 / 未登记 0）· 删除 0 · 译文改动 0 · 移动 0 · 拦截 0 · 标黄 0 · 豁免 24（本次 +0，失效 0）
1 改动已有文案：无 · 2 新增文案：无 · 3 删除文案：无 · 4 译文改动：无 · 5 登记与豁免变动：无
```

## 验证

| 层 | 内容 | 结果 |
|---|---|---|
| 单测 | `test_cc_conversation_ledger`（候选为空 → `none`、`view.status`、说明；`missing` 剩 0 本仍是未定） | 通过 |
| 单测 | `test_cc_conversation_ledger_erp`（`none` → `NO_LEDGER` → 停在没有账套、判定 `no_account_set`、`_book_of` 不当键） | 通过 |
| 单测 | `test_erp_cc_chat_push`（推送工具 `none` 回 `no_account_set`、空名单、说明不叫问） | 通过 |
| 单测 | `test_cc_conversation_ledger_cowork`（写入闸 / `aim` 回 `no_account_set`） | 通过 |
| 单测 | `test_cc_guide_documents` `LedgerEntry`：候选为空 → 复核组 `act: connect`、题卡 `act`；有候选未答 → 账套题一直挂着、答后继续；复核「未选账套」进「待选择」、重问出账套题、选一次记住 | 通过 |
| 单测 | `test_erp_write_precheck`（待处理 `ledger_needed` 行带 `doc_id`、`choice_needed`） | 通过 |
| 单测 | `test_erp_collection_cc`、`test_erp_collection_guide`（收款三步与账套那步报没有账套） | 通过 |
| 单测 | `test_cowork_readback_guide`（读回账套那步说没有账套） | 通过 |
| 回归 | 受影响的其余离线测试（ledger / write_scope / 引导 / 收款 / 待处理 / stop_exits 相关） | 通过；`test_assistant_ui`、`test_cc_guide_card`、`test_cc_guide_menu`、`test_cc_operator`、`test_cc_allow_card_note` 在基线同样失败（同一批用例，本机借用的 node_modules 缺包），未新增失败 |
| 前端 | `npx tsc --noEmit`（借主目录 node_modules，用完删） | 改动文件 0 错；其余 21 处是借用的 node_modules 缺 `class-variance-authority` 等包，基线同样 |
| 闸门 | check-architecture、check-unbounded-queries、check-loop-queries、check-stop-exits、check-product-map、check-copy、check-undefined-names | 通过 |
| 闸门 | check-impact：`guide-operator.tsx` 新调用设置页 / 桌面桥，两个共用件登记加 `cc.guide.card` | 登记表完整 |

### 共用件影响清单（check-impact，命中 `assistant`，21 个入口）

本次只做了离线检查；下列入口均**没测到（原因：本窗口不碰测试站，待拼车真机）**：
`control.assistant`、`shared.assistant`、`cowork.assistant`、`cc.assistant`、`cc.operator.thread`、`erp.cc.companies`、
`erp.cc.chat-push`、`erp.cc.stocktake`、`cowork.cc-chat.push`、`cowork.cc.troubleshooting`、`erp.cc.collection`、
`erp.page.collections`、`cc.operator.start-card`、`erp.cc.connect`、`erp.cc.write`、`erp.collection.server`、
`cowork.express.push`、`cowork.cc.mrerp-setup`、`erp.cc.troubleshooting`、`cc.guide.card`、`shared.conflict-catch`。
其中 `erp.cc.chat-push`、`erp.cc.collection`、`erp.collection.server`、`cc.operator.start-card` 的离线部分已随上表单测跑过。

### 真机待补

| 真机记录 | 行 id | 场景 | 结果 |
|---|---|---|---|
| 真机记录 | erp-guide-ledger-none | ERP / Cowork 直写引导卡，这家这个月没有可写的账套：卡上「没有账套 N」+「连接」打开设置 → 连接 | 没测到：待拼车 |
| 真机记录 | erp-guide-ledger-unanswered | ERP / Cowork 直写引导卡，有两本可选、第一轮不选账套：卡仍问账套；复核「待选择」点了重出账套题，选后接着写、不再问 | 没测到：待拼车 |
| 真机记录 | erp-pending-ledger-needed | ERP 待处理里停在「未选账套」的单：对话尾部 / 待处理引导点它出卡、问账套 | 没测到：待拼车 |

## 没做到 / 待定

- 右栏账套行在 `none` 时显示「没有账套」一行（定因 D，可选）：没做，`ledger.view` 已带 `status`，前端未接。
- 已有对话的公司胶囊点了不弹窗：不同源（设计如此），待主会话定。
- 打字路径 `pearnly_guide` 的卡没有「连接」按钮（只在引导运行卡上加）；模型说明已一致。
- 网页待处理行点击仍打开单据页（单据页对话外按日期选）；对话里的入口是待处理引导与对话尾部卡片。
- 未推送、未合并、未部署；`code-review`（medium）未跑，合入前要跑。
