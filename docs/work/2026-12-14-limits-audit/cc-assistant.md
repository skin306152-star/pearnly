# 限制核查附录：cc-assistant（子代理原始结果）

只读核查，2026-12-14，基线 a70570e4a。高、中两级已在总表 [2026-12-14-limits-audit.md](../2026-12-14-limits-audit.md) 复核去重；本附录低级条目为子代理初判，未逐条复核。

---

# cc-assistant 限制核查（pearnly_core 的 assistant、cc_desktop、express_*、mrerp、write_precheck、ledger_*、account、transaction、ai_usage 等；Cowork assistant；ERP 里 assistant 相关部分）

| 严重 | 值 | 文件:行 | 影响入口 | 依据 | 超出行为(A/B/C/D+说明) | 真实会碰到? | 判断与建议 | 多处重复 |
|---|---|---|---|---|---|---|---|---|
| 高 | DOCS_MAX=200 | pearnly_cowork/assistant/guide_documents.py:26,50,115；pearnly_erp_portal/express/guide_documents.py:30,80,199 | Cowork 和 ERP 的 CC 引导（输入框交票、pearnly_guide 带文件） | 注释写「同写入计划 DIRECT_MAX」，提交 a6e6a9edb（2026-11-16）。是自定的 | A：`uploads()` 识别出的单号直接取前 200 张，后面的单已经识别、存了、扣了费，却不出现在题卡和复核卡上。用户和模型都不知道 | 会。一份 70 页 176 张再加一份就超 | 值合理，处理不合理。超过 200 要么按 200 张一批自动续开下一张卡，要么卡上写明「另有 N 张未纳入」 | 4 处：Cowork 和 ERP 各 2 处，另外 guide/documents.py:302 也写了一份 |
| 高 | FILES_MAX=20 | pearnly_core/assistant/guide/composer.py:28,82,163；guide/steps.py:29；Cowork guide_documents.py:25,64；ERP guide_documents.py:29,162 | CC 对话输入框交票（直写会话）、pearnly_guide 带文件 | 注释写「同产品 intake 的上限」，提交 2a4f3d587（11-28）。自定 | A：一条消息带超过 20 份，只有前 20 份进引导卡。这条消息不交给模型；直写会话里第 21 份起只标成「已交出」，不识别（files.py:208 直写到此为止），也没有任何提示 | 会。一次选 30 张油票照片很常见 | 不合理。超过 20 份应该分几张卡接着交，或当场回一句「只收前 20 份」 | 4 处各写一份 |
| 高 | INTAKE_MAX=200 | pearnly_erp_portal/express/operator.py:105,206；cc_tools.py:525（SEARCH_INTAKE_MAX 同值） | ERP 代录（CC 对话放文件生成的收单记录 I:） | 提交 cb66cbb44（11-08）。自定 | A：只取本人在这家公司最新的 200 条待提交收单记录。超出的不进待录清单、写入计划、交单，悄悄漏录。这和共用层 `api.SOURCES_MAX` 写的「超过照实拒，不悄悄截断」相反 | 会。一个月 300 张、一份 176 张的文件就能超 | 不合理。改成分页取全，再由共用层的 1000 上限照实拒 | 2 处 |
| 已在修 | PUSH_MAX=20 | pearnly_core/assistant/direct_push.py:25 | Cowork 和 ERP 对话直写推送 | 已知 | A：Cowork tools.py:1259 和 ERP express/cc_tools.py:859 里 `[:PUSH_MAX]` 直接丢掉第 21 张起；schema 有 maxItems=20 | 会 | 已在修。核查结果：两个产品都 import 同一份（Cowork tools.py:40，ERP cc_tools.py:49），没有另写；PUSH_WAIT_SECONDS=25 也是同一份 | 常量 1 份，悄悄切片 2 处 |
| 已在修 | 账套资料重读 30 分钟、读失败 10 分钟不重读 | pearnly_cowork/connections/account_masters.py:23,25；pearnly_erp_portal/express/book_match.py:28（FRESH=10 分钟）、:140 | 全部入口 | 已知 | — | 会 | 已在修。核查结果：Cowork 和 ERP 各写一份，口径还不一样（Cowork 30 分钟才重读，ERP FRESH=10 分钟）。另有 cc_desktop/machine.py:30 WATCH_TTL=300 秒缓存「要盯哪几本」，公司接上或断开会调 forget_watch 清掉 | 2 处 |
| 中 | TOOL_RESULT_MAX=50000 字 | pearnly_core/assistant/contracts.py:27,672 | 所有 CC 工具结果 | 首个提交 9581ebc60。自定 | A：结果按字数硬切，可能切在 JSON 中间，模型不知道被截了。语言提示是在截断前加上去的 | 可能。pearnly_precheck 一次 200 张的卡加上 planned 可能超过 5 万字 | 值合理，处理不合理。截断时加一个「已截断，请分批或翻页」的标记；大结果的工具要自己分页 | 1 处 |
| 中 | DIRECT_MAX / CHECK_MAX / DOCS_MAX / BATCH_MAX=200 | assistant/write_plan.py:31-32,291,437；guide/documents.py:302,318；write_precheck/api.py:18,29；express_operator/api.py:27,70；assistant/tools.py:130,153,185,208（maxItems 字面写 200） | CC 写入计划、引导、预检（直写） | 注释写互相「同」。自定 | D：超过 200 一律 `frappe.throw("Invalid request")`，模型只看到「请求无效」，不知道该拆批 | 会。一个月 300 张一次直写 | 值可以，提示不合理。回「too_many: 最多 200 张，请分批」，或者在服务端自动分批 | 9 处以上各写一份（tools.py 里还是字面 200） |
| 中 | WAITING_MAX=200 | express_operator/tasks.py:633,641,646,654 | 代录（Cowork 和 ERP）等电脑的单、每分钟巡检 | 提交 66e2d532a（11-10） | A：全站只取 200 行等电脑的单，而且没有 ORDER BY。第 200 行以后那些任务不会被 `wake_waiting` 叫醒，电脑好了也一直显示「等电脑」。ERP push.py:575 用 `ledger_task` 另有一道保护，所以不会重复直写 | 会。4 台电脑、多家公司，每个任务几百张同时等 | 不合理。按任务去重查（SELECT DISTINCT parent），或者分页取全 | 1 处 |
| 中 | MAX_CATALOG=20000 | cc_desktop/wire/report_rules.py:101,108,156 | 账套主档（物料、客户、供应商），所有写账预检和选项 | 提交 addf40ae4（从原生心跳迁过来） | A：上报的目录超过 2 万行，后面的悄悄丢掉；补新主档时超过 2 万就不补（:156）。可能把已有的品判成没有，建议新建，造成主档重复 | 可能。1GB 以上的账套、零售类 SKU 或客户数会超 | 值偏小，处理不合理。超出时记 `truncated` 标志并提示，或者改走按需查询 | Cowork connections/reports.py、ERP express/facts.py 共用这一份 |
| 中 | MAX_BOOKS=50（每次心跳最多处理多少本账套的变化） | ledger_sync/contracts.py:40,71；companion/src/companion/ledger_watch.py:39,198 | 账套即时同步（Cowork 和 ERP 的账套资料新鲜度） | 提交 9f8d7d9b5、52b750d3f（11-22） | A：一台电脑只盯前 50 本（按 key 排序），第 51 本起不盯、变化不上报；只能靠 10 分钟一次的标记检查兜底，用户看不到 | 快到了。一个事务所 42–44 本 | 值要放大或者改成可配置，超出时记日志并提示 | 服务端和桌面端各写一份 |
| 中 | MAX_SECONDS=15 分钟、RECONNECTS=3 | assistant/relay.py:37-38,181,208 | 所有 CC 对话 | 提交 89da17547 | A/D：一轮回复超过 15 分钟，推送线程退出，模型调的自定义工具没人执行；要等页面再打开（sessions._follow）才接上。用户把页面关了，这一轮就停住 | 可能。代录 176 张、长识别加多轮工具 | 到时限后排一个后台任务继续执行工具，不依赖页面 | 1 处 |
| 中 | WAIT_MINUTES=15 | assistant/waits.py:28 | CC 识别挂起等待（Cowork recognize、ERP） | 注释写「一份 12 页约 3–4 分钟」，提交 151e60000 | D/C：到 15 分钟把「还在做」交回模型、结束这一轮，要用户或模型再查一次 | 会。70 页的文件 | 值偏小，可以按页数估一个上限 | 1 处 |
| 中 | ITEMS_SHOWN=30 | pearnly_cowork/assistant/tools.py:1419,1649,2418 | Cowork CC 识别结果、单据详情 | 提交 3029794ad（10-10） | A：明细行只给前 30 行，不给总行数。模型会当成一共就这些行去核金额或复述 | 可能。超市、批发票 30 行以上 | 加 `items_total`（ERP 已经有 lines_total） | 2 处切片；ERP cc_tools.py:664 LINES_SHOWN=40 带了总数 |
| 中 | LIMIT=200（待处理清单） | pearnly_cowork/assistant/guided/pending.py:33,107,139；pearnly_erp_portal/express/guide_pending.py:16,24,204,444 | CC 引导里「处理待处理」那张卡 | 自定 | A/D：清单最多 200 项，在内存里分页。Cowork 代录还是先取 200 项再按月份筛，所以这个月的单可能一张都列不出来。可以搜索 | 会。电脑离线时一家公司待处理能超过 200 | 按月份在服务端筛完再分页 | 2 处 |
| 中 | LINES_MAX=200、TEXT_MAX=200 | write_precheck/review.py:36-37,47,88 | 引导复核卡（Cowork 和 ERP 改票面） | 提交 d06f0e90c | A：复核卡的票面只留前 200 行、每格 200 字。在卡上改任意一格后，产品按截断后的票面存回去，第 201 行以后会丢 | 少见。单张超过 200 行 | 超出时不允许在卡上改，或者原样保留超出的行 | 1 处 |
| 中 | UPLOAD_MAX_BYTES=40MB | assistant/contracts.py:32；originals/rules.py:30 | 所有上传（CC、网页、LINE） | 12-03 从 20MB 统一到 40MB，tests 核对两处一致 | B：拒收并说明多大 | 可能。70 页彩色扫描件可能超过 40MB | 可以考虑 60MB，或者提示用户压缩或拆分 | 2 份，assistant/contracts.py 自己写死了一份 |
| 中 | CONVERSATION_DOCUMENTS_MAX=500 | Cowork tools.py:556,584；ERP express/cc_tools.py:505,520,539 | CC 列出「本对话识别的单」 | 提交 68adc1ef4 | A：超过 500 张悄悄截掉 | 可能。3 份 176 张的文件 | 给总数，或者分页 | 2 处 |
| 中 | SOURCES_MAX=500（每类每月） | pearnly_erp_portal/express/operator.py:45,62 | ERP 代录待录清单 | 提交 365e69f3b | A：一个月每类最多取 500 张，悄悄截断。和共用层 1000 的口径不一致 | 少见（注释说通常只有几张） | 统一成分页 | 和共用层 1000 不一致 |
| 低 | OPERATOR_MAX / OPERATOR_DOCS_MAX / SOURCES_MAX / LEFT_OUT_MAX=1000 | write_plan.py:33；guide/documents.py:303；express_operator/api.py:170,201；tasks.py:453 | 代录 | 「超过照实拒」 | B，但提示是「Invalid request」，不够清楚 | 不会（一个月约 300 张） | 提示改成「本月超过 1000 张」 | 4 份 |
| 低 | WAITING_SHOWN=20 | express_operator/tools.py:58,67 | 代录准备中给模型看的清单 | 提交 1382b9fb3 | D：只给 20 张，另给 waiting_total，没有翻页参数 | 会 | 加 offset | 1 |
| 低 | SKIPPED_SHOWN=50 | write_plan.py:34,243,256,326 | 写入计划卡 | 提交 33817b8bf | D：给了 skipped_count，只列 50 张 | 会 | 可以 | 1 |
| 低 | BATCH_BUDGET_USD=3、MAX_TOKENS=8000 | express_operator/ai.py:29,31,58,115 | 代录遇到认不出的画面，交 AI 接手 | 提交 3736c510a | B：预算用完回 budget，这张转人工；max_tokens 悄悄压到 8000 | 偶尔 | 合理。PRICE 有 3 份（注释已写成技术债） | PRICE 3 份 |
| 低 | MAX_ATTEMPTS=3、LEASE_SECONDS=120、REST 30 秒 | cc_desktop/wire/ack_rules.py:11-17 | 派单写账 | 从 Cowork lifecycle 原样搬来 | B：失败 3 次转人工；等账套不计次数 | 会 | 合理 | ack 和 queue 的 LEASE 各写一份 |
| 低 | HEAD_SCAN=500、LEASE_SCAN=50 | cc_desktop/jobs.py:34,375；requests.py:21,219,259 | 派单、派读请求 | 自定 | A：队头前 N 条这台电脑都不能服务时，后面的领不到，只能等到 CLAIM_SECONDS=600 过期 | 少见 | 派到哪台电脑的问题已在修，这里留意队头阻塞 | — |
| 低 | MAX_BYTES 各类（express_masters 16MB、account_history 5MB 等）、LEASE 各类 | cc_desktop/wire/request_contracts.py:66-73 | 读账套 | 注释写「超了回 too_large，不截断」 | B | 1GB 以上的账套可能碰到 account_history 5MB | 留意 | — |
| 低 | MAX_ACCOUNTS=3000、STOCK_ACC_GROUPS=100、NEW_MASTERS=500 | report_rules.py:16,55,125 | 科目表 | 迁移时带来 | A 悄悄截断 | 少见 | 记一个标志 | — |
| 低 | CARRY_MAX=20、CARRY_MAX_CHARS=24000、WORK_MAX_ITEMS=40、FILES_MAX_ITEMS=30、CONTEXT_SHARE=0.6 | local_messages.py:17；contracts.py:851-873；engines/__init__.py:14 | 上下文接续（只有 Haiku 在 10 万 token 档会触发） | 是设计 | A（旧内容丢掉，有说明） | 少 | 合理 | — |
| 低 | IDLE_MINUTES=120 | guide/run.py:45 | 引导卡 | 同 LINE 收款卡 | B，卡片失效 | 偶尔 | 可以 | 同 line_collection |
| 低 | RECOGNIZE_MAX=10、WITHDRAW 20、DELETE 500、EXPORT 100、FOLDER_BATCH 20、ORIGINAL_PAGES_MAX=3 | Cowork tools.py:1411,2739,2792-2793,3545,2580 | Cowork CC 工具 | schema 里有 maxItems | A：超出的悄悄切掉（模型已被告知上限） | 少 | 结果里回「切掉了 N 张」 | ERP ORIGINAL_PAGES_MAX 也写了一份 |
| 低 | ROWS_MAX=2000、_MAX_OPTIONS 3000 和 100、PAGES_MAX=10 | mrerp/receivables.py:29,81；masters.py:98,151；menus.py:68,87；ledger_check.py:29 | MR.ERP | 自定 | A 悄悄截断；ledger_check 翻不完就不下结论（B） | 少 | 可以 | — |
| 低 | name[:50]、unit[:10]、code[:20]、loccod[:4]、REF_MAX_BYTES 15 等 | express_rules/push/common.py:368-398；contracts/pos.py:38-42 | 写 Express | 外部硬约束（DBF 字段宽度） | A，悄悄截断 | 偶尔 | 合理，可以在复核卡上标出 | — |
| 低 | TEXT_MAX=20000（用户消息） | assistant/contracts.py:25,80 | CC 对话 | 自定 | B，消息太长 | 少 | 合理 | stopped、local_messages 各写一份 |
| 低 | ITEMS_MAX=50、WAIT_MAX=60 | ledger_tickets/check.py:14-15 | 核账本 | 同桌面端 | B；目前没有生产调用方 | — | — | 桌面端也有一份 |
| 低 | 其它 | transaction/conflicts.py:37-42（最多 3 次 × 8 秒）；billing_client.py:34-41；session_lock.py:42-46,228；account/member_client.py:15；mrerp/session*.py 超时 | — | — | B | — | 合理 | — |

以下是内部细节，只列不展开：stopped KEEP=20；attention AWAY/DEVICES 20；push MAX_PER_USER=10；webpush 各上限；notices FEED_MAX/TAIL_MAX=500；sessions 侧栏分页 LIST_LIMIT/PAGE_SIZE/GROUP_SCAN；toolrun WORK_RUNS=200；docx_preview 和 files 的预览上限（PREVIEW_ROWS 500、PAGE_MAX 500、PDF 60MB）；tasks CONTROLS_MAX=50；feed 50；ai_usage MAX_GROUPS/EARLIER_DAYS；cc_desktop logs 500；各处日志 `[:300]` 和 `[-3000:]`；LINE MAX_CHOICES=12（LINE 外部上限）；guide/run PAGE=20；express_operator PAGE_MAX=100。

---


高：
1. Cowork 和 ERP 引导交文件识别出的单号只取前 200 张，超出的已扣费却不上卡，不提示。
2. 输入框一次交超过 20 份，只有前 20 份进引导卡；直写会话里第 21 份起不识别，也不告诉任何人。
3. ERP 代录只取最新 200 条收单记录（`INTAKE_MAX`），超出的悄悄漏录，违背共用层「不悄悄截断」。

已在修，补充核查：
- `PUSH_MAX` 两个产品都 import 同一份；悄悄 `[:20]` 切掉的地方有 2 处（Cowork tools.py:1259、ERP cc_tools.py:859）。
- 账套重读间隔 Cowork 和 ERP 各写一份，口径还不一样（Cowork 30 分钟，ERP 10 分钟）。

中：
4. 工具结果超过 5 万字被硬切，可能切在 JSON 中间，模型不知道。
5. 计划、引导、预检超过 200 张只回「Invalid request」；同一个 200 散在 9 处以上。
6. 代录等电脑的单全站只取 200 行，超出的任务不会被叫醒，一直显示「等电脑」。
7. 账套目录超过 2 万行悄悄截断，可能把已有的品当新的建，造成主档重复。
8. 账套即时同步每台电脑只盯 50 本，服务端和桌面端各写一份；现在 42–44 本，快到了。
9. CC 一轮超过 15 分钟，推送线程退出，工具停在那里，要重新打开页面才接上。
10. 识别挂起最多等 15 分钟，70 页的文件会超，回「还在做」，要再查一次。
11. Cowork 单据明细只给模型前 30 行，不给总行数。
12. 引导里的待处理清单只取 200 项；Cowork 代录还是先截断再按月份筛。
13. 复核卡改任意一格后，第 201 行以后的明细会丢（少见）。
14. 上传上限 40MB 会拒收 70 页彩色扫描件；这个数写了两份。
15. 「本对话识别的单」最多 500 张，悄悄截断，Cowork 和 ERP 各写一份。
16. ERP 代录每类每月最多 500 张，悄悄截断，和共用层 1000 不一致。
