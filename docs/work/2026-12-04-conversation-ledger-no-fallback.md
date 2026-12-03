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
