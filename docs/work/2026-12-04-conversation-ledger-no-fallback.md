# 对话账套失效时不换成别的一本（窗口 11，12-04；严重：写错账套）

- 来源：窗口 5 接手 2 真机 O2 第 4 步（被测窗口 12 单据卡分支 c581b9bec）：同公司 CO-00120 两本账套 A（70EXP\…2026）/ B（69EXP 副本 2025），
  网页 CC 直写在 A 下建对话 → CC 去掉 A 的位置（心跳只剩 B）→ 同一对话交采购票 →「成功 HP691204-001」却写进了 B
  （PUR-2026-231301 ledger_book=B、ledger_book_from=conversation）。截图 `~/pearnly-devtools/train-1203/n1204/O2-4-wrote-B.jpg`。
  用户口径：只写对话选中的账套，录错账套 = 产品缺陷。主会话 12-04 定最高优先。基线 origin/main 620def5ad。

## 定因

- 共用层 `pearnly_core/assistant/ledger.resolved`：存的那本不在此刻的可选里就 `chosen = found["default"]`——名单只剩 B 时默认就是 B，
  回 status=set、id=B。ERP `conversation.pinned` → `target.pick(wanted=B)` 照写，`push.queue` 把 B 当「对话定的」记在单上；Cowork
  `write_scope.pinned` 同样拿到 B。代录 `of_task` 同一函数。另外每次发话 `projects.note` → `current(store=True)` 把会话里存的 A 永久改成 B。
- 11-12 引入（A 线「存的失效按默认算」），线上 release-20261202-1255 是同一段代码：**线上同样会**。不是 12-02 单上记账套兜底引入的（它只是把换成的 B
  记到了单上），也不是 rejudge-on-books-changed（被测分支不含，且未合入）。
- LINE / 网页不走对话账套（按日期选），不受影响；对话里建的单之后对话外重试看单上记的那本（原来被记成 B）。

## 改

1. 共用层 `ledger.resolved`：存的那本（含旧编号映射后）不在可选里 → 回未定 + ``missing``（存的编号），**不退回默认**；`current` 遇 ``missing``
   不存（不把 A 冲成空或 B，A 回来就又是 A）；给 CC 的说明段新加 `MISSING_NOTE`（只给模型：选定的那本没连上、不许写别的、告诉用户、等它回来或在卡上重选）。
   用户主动改月份 / 分店（`kept`）照旧。
2. ERP `conversation.pinned`：``missing`` 时仍按 A 交（``key`` = A、``missing`` = True）→ `target.pick` 不在名单 → 停在「没有账套」，`push.queue`
   在单上记 A → 待处理说现成的「对话中选定的账套未连接」（`target.recorded_missing_text`）；之后对话外的每分钟重试、「再写一次」、名单变化重判都只认 A，
   A 回来就写进 A。
   - 收款 `collection.service.book_for`：``missing`` 时停下请人选账套（`LEDGER_NEEDED`，同未定），不改问收款日期。
   - 主档工具 `masters.cc_tools`：``missing`` 同未定（不把 A 当写入目标列给 CC）。
3. Cowork `write_scope.pinned`：共用层回未定后本来就判 needed、停下问（`LEDGER_NEEDED`），不写别的一本；补测试钉死。
4. 引导（`guide.documents.ledger_question` / `guide.run`）读 `ledger.view`：未定时卡上出「写进哪本」那道题，让人选。写入计划 `write_plan._ledger` 未定回空、照未定处理。

## 验证

- 离线：`tests/test_cc_conversation_ledger.py`（失效 → 未定 + missing、不存、说明段、回来又是它、没定过的照旧按默认；旧口径三条改新口径）、
  `tests/test_cc_conversation_ledger_erp.py`（失效 → 停在没有账套、不写 T.9；排队时单上记 A）、`tests/test_cc_conversation_ledger_cowork.py`
  （失效 → ledger_needed、不提交，模型给另一本也不写）、`tests/test_erp_collection_cc.py`（收款三步停下请人选、不建草稿）；
  `test_assistant`、`test_cc_guide_run`、`test_cc_guide_documents`、`test_erp_cc_chat_push`、`test_erp_collection`、`test_erp_express_direct`、
  `test_erp_acting_company`、`test_erp_cc_companies` 照过。

### 共用件连带回归（`scripts/check-impact.py`：共用件 assistant，13 个入口）

| 入口 | 结果 |
|---|---|
| erp.cc.chat-push | 通过（离线：test_erp_cc_chat_push、test_cc_conversation_ledger_erp 新用例）；真机待窗口 5 接手 2 重跑 O2 第 4 步 |
| erp.cc.collection | 通过（离线：test_erp_collection_cc 含新用例） |
| erp.collection.server | 通过（离线：test_erp_collection） |
| erp.cc.stocktake | 通过（离线：test_assistant 与 ERP 盘点工具测试照过；不经对话账套写账） |
| cc.operator.start-card | 没测到（真机）：离线 test_cc_guide_documents 照过；代录用 `of_task` 同一函数，改动由共用层用例覆盖 |
| cc.operator.thread | 没测到（真机）：同上 |
| cowork.cc-chat.push | 通过（离线：test_cc_conversation_ledger_cowork 含新用例）；真机没测到 |
| cowork.assistant / cowork.cc.troubleshooting | 没测到（真机）：只读查询类，未定时照列可选、不写账 |
| erp.cc.companies | 通过（离线：test_erp_cc_companies、test_erp_acting_company） |
| cc.assistant / shared.assistant / control.assistant | 没测到（真机）：外壳与发消息不经对话账套；说明段多一种（MISSING_NOTE），由 test_cc_conversation_ledger 覆盖 |
| erp.page.collections | 没测到（实验栈）：网页收款不在对话里，`pinned` 回 None，照旧 |
| shared.conflict-catch | 不涉及（本改动不改冲突处理） |

- 真机交窗口 5 接手 2：重跑 O2 第 4 步（去掉 A 的位置后在同一对话交票 → 停下，说「对话中选定的账套未连接」/ 卡上请选账套，**不写 B**；把 A 的位置加回 → 自动写进 A）。

## 真机第一轮（窗口 5 接手 2，12-04 03:xx，testerp 挂 674ff74a1 = 6179d8a3d + rejudge + 窗口 12 单据卡）

- 不写 B：成立（LI-231303 ready、没建采购单、B 里没新单）。
- 但网页 CC 整页崩（React #31，对象 {doc_id, reason, ref, party} 当文字渲染）。定因：引导卡出题阶段 `guide.documents.view` 把判定的事实对象原样放进
  `card.facts`（复核阶段 `review.facts` 同），页面 `GuideOperatorHead` 按约定（`lib/guide-run.ts`：「带原因的那句，已翻译」）当文字渲染。
  11-16 起 main / 线上就有：ERP 引导卡出题时带着写不了 / 结果不明 / 等待的单就会崩；这次修复后第一次同时出「问写进哪本」与「这张没有账套」。
  不是单据卡分支合起来才出的。
- 修：服务端 `_fact_lines` 把事实拼成「单号 · 原因」一句（原因码按共用原因表翻，翻不出用这一类的那句），出题卡与复核都经它；前端事实行只渲染文字
  （非文字跳过，不崩整页）。测试 `tests/test_cc_guide_documents.py` `FactLines`。文案无新增（原因句都是共用原因表现有的）。
- 待第二轮：页面不崩、看到「对话中选定的账套未连接」、A 加回后写进 A。

真机记录 | erp.cc.chat-push | 2026-12-04 | 674ff74a1 | 测试机1 CC + testerp | 不通过：不写 B 成立，但引导卡渲染事实对象整页崩；已修，待复测 | 被测头含 6179d8a3d。CO-00120 在 A 下建对话 → 去掉 A → 同一对话交 W5O2-1204-02

## 同类排查：服务端字段直接进页面文字渲染（主会话 12-04 要求）

- 改：`guide.run._subs` 子题的 `facts` / `note` 原样转交 → 只收文字（`_texts`，对象 / 数字不交）；选项步的 `facts`（`run` 里唯一没转文字的那一处）
  同样只收文字。测试 `tests/test_cc_guide_run.py` `FactsAreTextTests`。产品给的子题事实（物料 `_shown_value`、收款 `texts.explain`、Cowork 各引导）都是文字，
  各产品引导测试照过（products / collection / company / folder_task / recon / vat / wht / pos / readback / stock_entry）。
- 核过不用改（服务端给的就是文字）：卡片标题 / 选项名（`_subs` 与选项已 `str`）、已定项 `value_label`（`write_precheck.guide`）、复核卡
  `held_reasons` / `waiting` 的 `text`（`_reasons`）、识别行 `reason_text`（`_with_reason`）、代录卡头 `computer`、拒收原因 `refused.text`。
- 不在本次范围：`ask_user` / 允许卡等由模型工具输入构成的卡（文字来自模型，形状由工具声明约束）。
- 文案：`check-copy --report` 新增 0、改动 0、拦截 0（拼的句子全是共用原因表现有词条）。

## 提问卡 / 允许卡（模型工具输入构成的卡，主会话 12-04 追加）

- 服务端 `ask.problem`：题目、标题、选项名、选项说明必须是文字，不是就拒收、把原因交回模型重给（同别的形状不合）。
- 服务端 `tools.approval_view`：「改哪几项」每一格（产品 `preview` 与按参数列的兜底）都转成文字（数字 / 对象 / 列表转 JSON 文字，空为空串）。
- 前端共用「只渲染文字」：`lib/plain-text.ts`（`shownText`）+ `components/plain-text.tsx`（`PlainText`）；提问卡题目 / 副标题 / 选项名 / 选项说明、
  允许卡问句 / 说明 / 改动三格、引导卡三处事实行都经它（对象 / 列表 / 空不画，数字真假转文字）。
- 测试：`tests/test_assistant.py`（提问卡非文字拒收、允许卡改动转文字）、`tests/test_assistant_ui.py` `PlainTextTests`（取值规则、各文字位经它）；
  前端源码测试 279 项、类型检查、前端写法闸门（kit / tokens / i18n）照过；文案新增 0。

## code-review（medium，整条分支到 71c903d74）

- 没有本分支引入的真问题。记下不改：① 两张单单号与原因完全相同时事实行合成一行（少见）；② 对话账套失联时 ERP `pinned` 的 label 为空，目前调用方只用 key / options，
  主档工具已按 missing 改「未定」，没有把空名称给人看的地方。
- 本地闸门（71c903d74）拦两处，已补：`tests/test_cc_allow_card_note.py` 比对手机允许卡事实行的那句改成新写法（位置断言不变）；两个新文件
  `components/plain-text.tsx`、`lib/plain-text.ts` 登记进覆盖允许卡 / 提问卡的三条流程 covers。这两步重跑通过，其余闸门项同代码已过。

## 真机第二轮（700c52418，窗口5 接手3，测试机1 CC 1.12.27 + testerp）

真机记录 | erp.cc.chat-push | 2026-12-04 | 700c52418 | testerp 单独挂 700c52418（带本地前端构建）+ 测试机1 CC 1.12.27 | 通过（两处出入，见下） | CO-00120 分店 00012，A = 70EXP 下 2026 年度、B = 69EXP 下 2025 年度副本；A 下建对话 → 去掉 A → 同一对话交 W11O2-1204-01：页面不崩、不写 B、服务端不建单；A 加回、刷新后按 A 出题 → 写入 PUR-2026-231355（ledger_book = A，ledger_book_from = conversation）

- 出入 ①：卡上事实行写「没有账套」，没说「对话中选定的账套未连接」。原因：写账判定（`precheck._state`）把 NO_BOOK 一律报成 `no_account_set`，
  没区分「对话选定的那本不在名单里」。改：`target.pick` 在本对话账套不在名单里时多带 ``missing``，写账准备（`prepare` / `stock_entry.prepare`）
  原样带出，判定遇到它报已翻好的那句（`target.recorded_missing_text`，词条现有，文案新增 0）。按日期选、一本都不覆盖的照旧「没有账套」。
  MR.ERP（`catalog.pick`）的 wanted 也可能是单上按日期记的那本，不能一律说「对话中选定」，不在本次改。
- 出入 ②：B（2025 年度）在账套题里标「覆盖本月」（2026-12）——不改：B 的次年段到 2026-12-31，Express 允许在次年段录单（`account_match.for_month`
  按 period_start / period_end / next_end，同 `target.pick` 的「本年、次年段都写进这本」），按现有口径它确实覆盖本月。
- 另：A 加回后卡不自己刷新、要刷新页面才按 A 重出题——现状如此（卡片随对话刷新取判定），不在本分支范围；允许卡本轮没触发到（服务端拒收与转文字有单测）。
