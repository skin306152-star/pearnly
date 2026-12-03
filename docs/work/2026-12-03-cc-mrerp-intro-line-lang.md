# 2026-12-03 CC 对 MR.ERP 公司说成 Express · LINE 凭证后回复泰文

分支 `pearnly/cc-mrerp-intro-line-lang`，基线 `origin/main` 5409d7603。来源：共享笔记「已知问题与结论」两节（11-23 MR.ERP 开场白、11-12 LINE 语言）。

## 1. ERP 的 CC 对 MR.ERP 公司开场白说「录入 Express」

- 现象（11-23 testerp）：公司账本是 MR.ERP（`express_enabled=0`），CC 第一句说「การลงบัญชีเข้า Express」。
- 根因（代码确认，两处叠加）：
  - 公司说明 `masters/cc_service.context_text` → `cc_context.company_note` 只认 `express_enabled`：MR.ERP 公司写成
    「Books: not connected to an accounting program」，不列 MR.ERP 账套。
  - ERP 产品说明 `express/cc_tools.GUIDANCE` 写死「Call the accounting program by its name, Express」，对所有公司生效。
- 修法：
  - `context_text` 按 `mrerp.push.handles`（同引导菜单 `conversation.guide_ledger` 的判定）认 MR.ERP 公司，账套取
    `mrerp.catalog.books_of`（新年度在前）；`company_note` 加 MR.ERP 一支：「Books: kept in MR.ERP …」、列名称与期间、标覆盖本月，
    不给账套键（MR.ERP 没有本对话账套，按单据日期选）。开关关着照旧。
  - GUIDANCE 改为「按 <company> 说明 Books 一行的名字叫（Express or MR.ERP），不张冠李戴；没接账本的不说程序名」，其余规矩不变。
  - Cowork 同类：工具说明本就说「Express or MR.ERP（账套用的那个）」，但公司说明里没写是哪个。`companies/context.company_note`
    按主档 `adapter` 加一行「Books: kept in Express / MR.ERP.」。
- 验证：新增 `tests/test_erp_cc_companies.py::ProviderTests.test_context_names_mrerp_as_the_books_of_an_mrerp_company`（改前失败、
  改后通过）、`tests/test_cowork_companies.py::ContextTests.test_the_note_names_the_accounting_program_of_the_company`；
  `test_erp_cc_companies`、`test_erp_cc_chat_push`、`test_cowork_companies`、`test_cowork_assistant_tools`、`test_erp_mrerp_direct`、
  `test_erp_express_direct`、`test_assistant`、`test_erp_guide_documents` 逐个通过。
- 未改（同类、记下）：共用 `direct_push.GUIDANCE_TABLE_ROWS`「its number in Express (docnum)」与 ERP `ROW_NOTE` / `QUEUED_NOTE`
  里的 Express 字样——前者被 Cowork 黄金样本锁定，后者是 Express 写账结果的说明；本次症状（开场白）由说明与 GUIDANCE 决定。
- 未验证：真模型 / testerp 上 MR.ERP 公司新对话的开场白（不连测试机）。界面文案无改动。

## 2. LINE 发凭证图后那一句回复变泰文

- 现象（11-12 三星真机，ERP 收款）：中文用户发转账凭证后，那条回复是泰文，前后都是中文。
- 根因：已于 11-13 真机取证确认并修复，本次核对仍有效。锁定版 Frappe 的 `_()` 在后台任务里第一次调用时按排任务的会话用户
  （webhook 排的是 Guest → 站点语言泰文）重设 `frappe.local.lang`，盖掉 `store_voucher` 设好的用户语言。修复：573b0aea6（11-13，
  `line_collection.speaking` 标 `job.lang_resolved`、存原件后重设语言）、6cdd86d72（11-14，下沉为共用 `pearnly_core.execution.language`，
  三产品 LINE / 识别 / 通知后台任务统一使用；执行器 `execution.work.job_language` 同样标定）。
- 两条路径取语言一致：文字与图片都在 webhook（`integrations/handlers.handle`）按 `line.user_language` 定一次；图片把这个值随任务
  传入（`receive_voucher` → `store_voucher(language=…)`），任务里经 `speaking` 设定并标「已定」。全仓同类（`frappe.enqueue` 的 LINE 回复
  任务、识别执行器）已走共用口径。
- 笔记里的另一怀疑点（问 LINE profile 失败退回账号语言）：是 11-08 用户定的退回顺序，文字与图片同一处取值，不是图片路径独有的缺陷；
  没有取证支持它是那次的原因，不改。
- 验证：既有回归 `tests/test_erp_collection_line.py` 的 `test_the_reply_after_the_voucher_keeps_the_user_language`、
  `test_without_a_language_it_asks_line_not_the_site_default`、`test_the_first_translation_in_a_job_does_not_reset_the_language`
  在本分支通过（81 条全过）。本次无代码改动。
- 建议：共享笔记该节标为「11-13 已修（573b0aea6 / 6cdd86d72）」。
