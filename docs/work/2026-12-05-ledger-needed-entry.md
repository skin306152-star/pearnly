# 「未选账套」卡上没有入口：候选为空单列、有候选未答一律重问（12-05）

- 分支 `pearnly/ledger-needed-entry`，工作树 `.claude/worktrees/ledger-entry`，基线 `origin/main` 59f085de7。
- 状态：本地实现与离线检查完成，**未推送、未合并、未部署、未上测试站**；真机六格待拼车（前一批三格 + 第二批三格）。
- 第二批（右栏没有账套一行、打字卡「连接」、对话末尾框里停在未选账套的行出卡）见文末「第二批」；下面同类核对表第 3、7、11 行
  是第一批时的状态，以第二批那张表为准。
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

## 第二批：补三处入口（12-05，前一批「没做到」里的三项）

### 1. 右栏账套行：没有账套时显示一行

- 服务端 `pearnly_core/assistant/ledger.py` `view()`：`status = none` 时另带 `text`（按本轮语言的「没有账套」，就是共用原因表
  `guide.reason.no_account_set` 那一句，同引导卡；翻不出回空）。两产品同走这里。
- 前端 `lib/managed-agents/api.ts`（`LedgerView` 加 `status` / `text`）、`lib/conversation-ledger.ts`（读到 `none` 时记下这两项）、
  `components/session-panel.tsx` `LedgerMenu`：`status none` 且有 `text` 时画一行不能点的 `cc-panel-row`（`aria-disabled`、
  `data-state="none"`）：图标 +「账套」+ 服务端那句 + 行尾「连接」；旧服务端没给 `text` 照旧不出这一行（不造字）。
- 「连接」按钮挪到共用的 `components/connect-button.tsx`（`ConnectButton`，同一枚：引导运行卡 `guide-operator` / `guide-review`、
  打字卡 `guide-card`、右栏）；没有「连接」这一栏的地方（`useHasConnections` 为假）不出。

### 2. 打字开的卡也带「连接」

- 差异：引导运行的卡在 `documents.view()` 里另判 `_connect` 加 `card.act`；打字路径 `guide_tool.prepare` 直接用 `card_for` 的卡，
  没有这一步，`nothing_to_ask`（只剩没有账套）时页面整张不画。
- 改法：判定移到出卡那一处 `documents.card_for`（两条路径同用）：写不了、`stop_exits` 归 `company_link` 的原因按原因分组
  （`connect_reasons`，同复核卡留下那几行 `{reason, text, docs, act}`），卡上带 `act: connect` 与 `act_reasons`；`view()` 不再
  单独判。`guide_tool.prepare` 不用问时把这两项带进结果。
- 前端 `components/tool-uis/guide-card.tsx`：要问的卡在已定项下面画那几行（`ConnectReasons`：原因 · 张数 ·「连接」）；
  `nothing_to_ask` 只在有要连接的组时画一张卡头「账套」的小卡（`GuideConnectCard`），其余照旧不画。
- 按类：ERP、Cowork 的 `pearnly_guide` 都是共用 `guide_tool` + `documents.card_for`，一处改两产品生效。

### 3. 网页待处理：停在未选账套的行出卡

- ERP `express/pending.py` `_item`：`HELD + ledger_needed` 的行（前一批已是 `choice_needed` + `doc_id`）另带 `guide`
  （按 `P:` / `S:` 前缀定的采购 / 销售，不读库）；`action: open` 与 `url` 照旧。
- 共用接口 `pearnly_core/assistant/api.py` `guide_start` 可带 `doc_ids`（JSON 数组，`documents.handed_ids` 核形状），交
  `run.start(doc_ids, at="asking")`，同待处理引导交单；本人能不能写、张数上限照旧由 `documents.initial` / `check_handed` 核。
- 前端 `components/pending.tsx`：对话末尾「需要处理」框里，带 `guide` 与 `doc_id` 的行（`guidable`）是按钮，点了在这段对话开
  单据引导（同一业务的这几张一起交），卡上最前面是共用账套题，答一次经 `ledger.choose` 记在会话上，选完接着判、写；开不成显示
  服务端那句。对话外（会话栏「其余月份」待处理卡、还没存到服务端的新对话）照旧打开单据页；其余原因的行照旧打开单据页。
  `lib/guide-run.ts` `startGuide` 加可选 `docIds`。
- 「与 choice_needed 行同样」的说明：ERP 网页待处理里普通 `choice_needed` 行此前也是打开单据页（单据页对话外按日期选、问一次
  记住，见同类核对第 8 行），没有现成的对话内卡；本批只把对话里停在未选账套的行改成出卡，普通 `choice_needed` 行不动。
- Cowork 网页待处理：没有同类行。Cowork 的 `ledger_needed` 只是写入闸的拒绝（`write_scope`，什么都没写、不记在单上），
  不会成为待处理行；Cowork 待处理里的 `account_set`（定时任务跟随公司当年账套停在待选账套）是另一件事，照旧。
- 月结台账卡（`month-ledger.tsx`）不在本批范围：它的数据源是月结异常（Cowork 用），不是 ERP 待处理行。

### 同类核对（ERP / Cowork × 直写 / 代录 × 入口，本批之后）

| 入口 | ERP 直写 | ERP 代录 | Cowork 直写 | Cowork 代录 |
|---|---|---|---|---|
| 引导卡（菜单 / 上传开） | 没有账套：事实行 +「连接」（前一批）；未选：出账套题 | 同左（`stage` 共用） | 同 ERP | 同 ERP |
| 打字开的卡（`pearnly_guide`） | 本批：要问的卡下面一行行 +「连接」；不用问时画「账套」小卡 +「连接」 | 代录对话里同一工具，同左 | 同 ERP（共用 `guide_tool`） | 同左 |
| 待处理（对话末尾框） | 本批：停在未选账套的行点了在本对话开单据引导、问账套；其余行打开单据页 | 同左（框同一个；对话模式不提供采购 / 销售引导时开不成，显示服务端那句，见下） | 没有同类行（见上） | 没有同类行 |
| 待处理（会话栏其余月份、新建页） | 打开单据页（照旧） | 同左 | 不涉及 | 不涉及 |
| 右栏账套行 | 本批：没有账套一行 +「连接」；有候选照旧下拉 | 同左（右栏同一个） | 同 ERP | 同 ERP |

代录对话：`run.start` 只开本对话模式提供的业务（`registry.offered`）；ERP 采购 / 销售单据引导在代录模式提供时照常开（同代录
对话里按菜单交票），不提供时服务端拒、框下显示原因。没有实测这一格，见「真机待补」。

### 文案

没有新增、改动文案：右栏那一行用服务端已有词条「没有账套」（`guide.reason.no_account_set`）与「账套」（`co.accountSets`），
按钮用现成「连接」（`st.connect`）；打字卡的小卡卡头同用「账套」。`python3 scripts/check-copy.py --report`：

```
界面文案闸门：基线 59f085de → 8aa5e3c3（工作树，含未提交）
  新增 0 · 改动 0 · 删除 0 · 译文改动 0 · 移动 0 · 代码引用新增 0 · 拦截 0 · 标黄 0 · 豁免 24
## 界面文案清单 基线 59f085de → 8aa5e3c3（工作树，含未提交）
新增 0 · 改动 0（已登记 0 / 未登记 0）· 删除 0 · 译文改动 0 · 移动 0 · 拦截 0 · 标黄 0 · 豁免 24（本次 +0，失效 0）
1 改动已有文案：无 · 2 新增文案：无 · 3 删除文案：无 · 4 译文改动：无 · 5 登记与豁免变动：无
```

### 验证（本批）

| 层 | 内容 | 结果 |
|---|---|---|
| 单测 | `test_cc_conversation_ledger`：`none` 时读接口带 `text`（翻好的「没有账套」），`needed` 不带 | 通过 |
| 单测 | `test_cc_guide_tool` `ConnectEntry`：不用问 + 没有账套 → 结果带 `act` / `act_reasons`；要问的卡同带；`ledger_needed` 不带 | 通过 |
| 单测 | `test_cc_guide_documents`：引导运行卡与 `card_for`（打字路径）同一份 `act_reasons`；`handed_ids` 形状核对 | 通过 |
| 单测 | `test_erp_write_precheck`：停在未选账套的行带 `guide`（采购 / 销售）、`url` 照旧；别的原因、失败态不带 | 通过 |
| 前端 | `test_cc_session_panel`：右栏 `none` 一行（状态、不能点、旧服务端不出）；框里带 `guide` 的行是开引导按钮、别处打开单据页；源码断言 `startGuide(sessionId, item.guide, docs)` | 通过 |
| 前端 | `test_cc_guide_card`：卡数据带连接组、`nothing_to_ask` 只在有连接组时画小卡；`test_cc_guide_run_card`：`guide_start` 收 `doc_ids` | 通过 |
| 回归 | `test_assistant_ui`、`test_cc_guide_menu`、`test_cc_operator`、`test_cc_allow_card_note`、`test_cc_ask`、`test_assistant`、`test_cc_guide_act_order`、`test_erp_collection_cc`、`test_erp_collection_guide`、`test_cowork_readback_guide`、`test_stop_exits`、`test_cc_company_menu`、`test_cc_conversation_ledger_erp`、`test_cc_conversation_ledger_cowork`、`test_erp_cc_chat_push` | 全部通过（本次借用的前端依赖完整，前一批记的 5 个基线失败这次都过了） |
| 前端 | `npx tsc --noEmit` | 0 错 |
| 闸门 | check-architecture（0 violations）、check-copy（新增 0 改动 0）、check-product-map（一致）、check-unbounded-queries、check-loop-queries（883，低于基线；`_item` 不读库）、check-stop-exits、check-undefined-names | 通过 |
| 闸门 | check-impact：登记表完整（64 共用件 / 226 入口），命中 `assistant` 那组入口同前一批（21 个，含 `cc.guide.card`、`erp.cc.companies`、`erp.cc.chat-push`、`cowork.cc-chat.push`），全部只做了离线 | 没测到实机：本窗口不碰测试站 |

### 真机待补（本批）

| 真机记录 | 行 id | 场景 | 结果 |
|---|---|---|---|
| 真机记录 | cc-panel-ledger-none | ERP / Cowork 右栏，这家这个月没有可写的账套：「账套 · 没有账套 ·［连接］」不能点，「连接」打开设置 → 连接 | 没测到：待拼车 |
| 真机记录 | cc-typed-guide-connect | ERP / Cowork 打字让 CC 处理一张没有账套的单：对话里「账套」小卡 +「连接」；有别的题时卡下面那一行 +「连接」 | 没测到：待拼车 |
| 真机记录 | erp-pending-ledger-needed-chat | ERP 「公司 · 月份」对话末尾框里停在未选账套的单：点了开采购 / 销售引导、卡上问账套，选后写进、框里这张消失；代录对话同一格 | 没测到：待拼车 |

## 没做到 / 待定

- 已有对话的公司胶囊点了不弹窗：不同源（设计如此），待主会话定（本批不做）。
- ERP 普通 `choice_needed` 行（对话外停在要人选的）在网页待处理里仍打开单据页；要不要也改成在对话里开单据引导，待主会话定。
- 月结台账卡、会话栏「其余月份」待处理卡里停在未选账套的行仍打开单据页（不在本对话月份，不在本对话账套里写）。
- 未推送、未合并、未部署；`code-review`（medium）未跑，合入前要跑。
