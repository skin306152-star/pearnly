# 限制核查附录：erp（子代理原始结果）

只读核查，2026-12-14，基线 a70570e4a。高、中两级已在总表 [2026-12-14-limits-audit.md](../2026-12-14-limits-audit.md) 复核去重；本附录低级条目为子代理初判，未逐条复核。

**高**
- `express/push.py:43,1199` 每分钟补交只取最旧 100 张，停着等人处理的旧单一直占位，后面等电脑、等资料读取的单永远轮不到
- `integrations/intake.py:959` 收单记录只看前 50 张，代录资料区和 CC 的"已识别未提交"超过 50 张就悄悄少了，总数也跟着错
- `integrations/intake.py:965`、`express/guide_documents.py:30` 同文件拆出的票合计只取 200 张，一张引导卡最多 200 张，两份 176 张的文件放一起就丢一部分

**中**
- `express/operator.py:105` 代录资料区等提交的收单记录只取最新 200 张，总数按截断后的算
- `express/pending.py:57` "待处理"每类单据只取最新 500 张，侧栏数字偏少，更旧的看不到
- `integrations/line_collection.py:581` LINE 收款只列前 50 张未收发票，没有任何提示
- `collection/contracts.py:39` 一笔收款最多 50 张发票，会拦下并说明（B）；整月结账的大客户会碰到
- `express/contracts.py:509,538` 写 Express 的单最多 200 行，报的是没翻译的 `express.items_invalid`，收银日汇总的品种多了就会碰到
- `inventory/stock_guide.py:47,425` 引导登记按台的货，每台占 3 个子题、上限 50，超过 16 台就卡在"台数不符"
- `express/prepare.py:156` 对方档选项只列前 2000 个，大账套里排在后面的选不到，容易被迫新建重复档
- `inventory/stock_guide.py:46,393` 选台只翻 4 页共 200 台，超出的选不到，也没有提示

| 严重 | 值 | 文件:行 | 影响入口 | 依据 | 超出行为 | 真实会碰到? | 判断与建议 | 多处重复 |
|---|---|---|---|---|---|---|---|---|
| 高 | POLL_MAX=100（每类单据每分钟） | express/push.py:43, 1199-1203（_retry）；poll 1176、rejudge_no_book 1193 | 定时补交，影响网页/LINE/CC/代录提交的全部采购、销售、出入库、日汇总、盘点 | 自定；f8d89e5f0；requeue_unmapped 的注释已承认同类问题（"别家停着 100 张以上时这家一张都轮不到"） | A：按 modified 升序取 100 张。停着等人处理的旧单、MR.ERP 的单、交给代录的单被取到后跳过，modified 不变，永远占着前 100 位；后面等电脑、等资料读取、没有可写电脑的单永远不会自动再交，页面一直显示"等待中" | 会：每客户每月约 300 张，同一类单据整站停着要人处理的超过 100 张很常见 | 不合理。查询里直接排除不该自动补交的原因、MR.ERP 和代录的单，或者按游标翻页 | mrerp/push.py:40/430、collection/mrerp.py:32/565 同样写法 |
| 高 | 收单记录名单 [:50]，同文件兄弟记录 200 | integrations/intake.py:959-965（chat_records） | 代录资料区（operator.py:212）、CC erp_list_documents 的"已识别未提交"（cc_tools.py:549）、引导卡上传进度（operator.py:127） | 自定；493e5d0ae | A：传进 200/500 个名字只看前 50 个；不同文件的票超过 50 张时多出的悄悄消失，total 也按截断后算；兄弟记录在所有文件之间合计封顶 200 | 会：300 张油票通常是一张张单独的照片 | 不合理。去掉 [:50]，改分批查询；兄弟上限按文件算或者分页 | 与 INTAKE_MAX、DOCS_MAX、CONVERSATION_DOCUMENTS_MAX 层层叠加 |
| 高 | DOCS_MAX=200（一张引导卡的票）、FILES_MAX=20 | express/guide_documents.py:29-30, 80, 162, 199 | CC 引导（采购、销售） | 注释"同写入计划 DIRECT_MAX"；a6e6a9edb；引擎 steps.FILES_MAX=20 会先拦 | A：doc_ids 截到 200，超出的票不复核、不提交、不提示（FILES_MAX 由引擎拦，属于 B） | 会：一份 176 张的文件再加一份就超 | 值合理、处理不合理。超出要明说并分卡续做 | 与 PUSH_MAX、DIRECT_MAX 重复（已在修） |
| 中 | INTAKE_MAX=200 | express/operator.py:105, 206 | 代录资料区、CC 代录 | 注释"代录一批上限同共用层"；cb66cbb44 | A/D：只取最新 200 张等提交的；total=len(rows) 不准，再叠加上面的 50 上限 | 会（一个月放 300 张） | 改成分页，total 用真实计数 | cc_tools.SEARCH_INTAKE_MAX=200 |
| 中 | PENDING_MAX=500（每类）/ LIMIT_MAX=200 | express/pending.py:57-58, 268, 380 | 侧栏待处理、CC erp_pending | 注释"同 Cowork 粗筛上限"；183832c93 | A/D：每类只取最新 500 张，count、按月计数、搜索都只算这 500 张，更旧的看不到 | 可能：事务所账号能看 42 家公司 | 计数用 COUNT 查询，列表分页 | cc_tools PENDING_MAX=50（有 count） |
| 中 | 收款发票列表 [:MAX_INVOICES=50] | integrations/line_collection.py:54, 581-586 | LINE 收款 | 注释"5 个气泡×10 张" | A：未收发票超过 50 张的客户，后面的列不出来，也不提示还有更多 | 会：月结的大客户 | 按单号搜索或翻页，并提示还有 N 张 | collection/contracts.py:39 |
| 中 | MAX_INVOICES=50 / MAX_METHODS=10 | collection/contracts.py:39-40, 390, 416 | 网页、LINE、CC 收款 | 自定；053fd7b50 | B：拦下并说明（texts.LIMITS） | 偶尔：整月 billing 一次收 60 多张 | 值偏小，可以放宽或自动拆成多笔收款单 | cc_tools 的 maxItems |
| 中 | ITEMS_MAX=200（行） | express/contracts.py:509, 538-539 | 写 Express 的采购、销售、收银日汇总（prepare.py:206） | 自定，没有找到 Express 的外部依据 | D：标"失败 express.items_invalid"，REASONS 里没有这个码的文案，用户看不出是行太多 | 可能：日汇总按商品合并后一天超过 200 个品种 | 先查 Express 是否真有行数上限；没有就放宽，有就给出专门的文案或拆单 | 无 |
| 中 | QUESTIONS_MAX=50（子题） | inventory/stock_guide.py:47, 405-425 | CC 引导出入库、调整（登记按台的货） | 引擎 steps.QUESTIONS_MAX | D：每台 3 个子题，超过 16 台后面的题被截掉，校验报"台数不符" | 会：车行一次入库 20 辆 | 改用表格题，或超出时明说改去网页 | 引擎同值 |
| 中 | 选台 4 页×50=200 台 | inventory/stock_guide.py:46, 393 | CC 引导出库、调拨 | 自定；5a1c93ecd | A：在库超过 200 台时后面的台选不到 | 偶尔 | 改成支持搜索的选项 | serials 的 page_len |
| 中 | 对方档选项 [:2000] | express/prepare.py:156 | 写账被拦后"选对方档"（网页、LINE、CC） | 自定；9007e2b8e | A：税号和名称都对不上时给整张表，只给前 2000 个 | 可能：1GB 以上的账套客户、供应商超过 2000 | 改成可搜索的选项 | 无 |
| 低 | 已在修：PUSH_MAX | express/cc_tools.py:49, 859 | CC 推送 | — | 已在修 | — | — | — |
| 低 | 已在修：RETRY_AFTER_FAILURE=10 分钟 | express/book_match.py:140 | 写账准备 | — | 已在修 | — | — | Cowork 同值 |
| 低 | LEDGER_SHOWN=10 | express/cc_tools.py:148, 179 | CC 推送时本对话账套未定 | 自定；5c105aba0 | A：可选账套只列前 10 本，没有"还有"提示 | 少见：单家公司的年度账套超过 10 本 | 加总数 | cc_context SETS_MAX=12 有提示 |
| 低 | OPERATOR_DIALOGS_MAX=50 | express/choices.py:30, 206 | 代录中途的选择框 | 自定；1b539bd67 | A：只把最近答过的 50 个交给代录，更早的会重问 | 少见 | 可接受 | 无 |
| 低 | 盘点差异复核表 [:200] | inventory/guide.py:32, 252 | CC 引导结束盘点 | 自定 | A：确认卡只显示前 200 行差异（实际过账是全部） | 少见 | 加"还有 N 行" | 无 |
| 低 | 按台导出上限 2000 | inventory/serials.py:431, 599, 665-676 | 网页按台导出、模板 | 自定 | 导入超出时报错（B）；导出和模板超出时悄悄截断（A） | 少见 | 导出时提示 | 无 |
| 低 | 单号 [:15]/[:18]，说明 [:50] | express/stock_entry.py:367, 431；mrerp/stock.py:118-119, 143-144 | 出入库、盘点写 Express / MR.ERP | 外部字段长度（推测，没有注释） | A：用户自填的长单号或长原因会被悄悄截断；系统号 STE-YYYY-#####=14 位，放得下 | 少见 | 在录入端限长，或者提示 | 两套各写一份 |
| 低 | 名称 200、编码 20、单位 20、单号 40、仓库码 4；qty≤0 的行剔除 | express/contracts.py:403-428 | 所有写 Express 的单 | 由 CC 桌面版按 DBF 字段处理 | A：qty≤0 的行剔除，金额重新摊到其他行 | 少见 | 剔除行时留个记录 | 无 |
| 低 | REF_MAX=30 | collection/contracts.py:41, 517 | 收款参考号 | 自定 | A：悄悄截断 | 少见 | 在录入端限长 | 无 |
| 低 | 全站过账锁：等 20 秒、锁 120 秒 | purchasing/entry.py:182；sales/entry.py:215 | 所有采购、销售提交 | 自定 | B：等锁超时报错 | 少见：多人同时提交加上千行的大单 | 观察即可 | 两处 |
| 低 | 收单排队超过 6 小时判失败（每小时 500 条） | integrations/intake.py:1091 | LINE、CC 收单 | 自定 | 标 FAILED "stale" | 少见：识别队列积压时 | 可接受 | 无 |
| 低 | LINE：一次回复 5 条、按钮 12+1、卡片 28KB、按钮文字 20 字、文本 2000 字 | line_out.py:57；line_flow.py:41；line_collection.py:53；line_cards.py:33；line_questions.py:267 | LINE | LINE 平台硬约束 | 回复超 5 条分批推送；卡片超大时显示"还有 N 项"；搜索结果超 12 个时提示"再多打几个字"（C/D） | 会碰到 | 合理 | 多处各写一份 MAX_CHOICES |
| 低 | LINE 会话 30 分钟、绑定码 10 分钟 | line_flow.py:32；line_collection.py:41；binding.py:29 | LINE | 自定，与 DMS 一致 | 过期后回"此选项已失效"；没追到排着的票过期后去了哪里 | 偶尔 | 过期提示里说明剩余票去哪里了 | 三处 |
| 低 | Express 主档同步：等电脑 180 秒、落库 3600 秒、同时读 6 家、24 小时兜底 | express/masters.py:52-55, 88 | 定时、手动同步 | 有 docs/work 记录 | C：下一轮再来 | 1GB 账套首次同步可能拖长 | 合理 | — |
| 低 | MR.ERP：主档 1800 秒、目录/选择 240 秒、推送 600 秒、14 天不活跃不整读；账套选择框 50 | mrerp/masters.py:33-35；catalog.py:22；choices.py:25；push.py:39；company.js:324 | MR.ERP | 自定 | 选择框只给前 50 个，能输入搜索，但不显示总数（D） | 偶尔 | 选择框显示总数 | — |
| 低 | 应收快照 ROWS_MAX=20000、按单号查 20 个 | collection/snapshot.py:44, 54 | 收款 | 注释"几千行" | A：超出的部分不落库 | 不会 | 合理 | — |
| 低 | 导入和附件：期初 5MB/5000 行、物料 10000 行、错误只回前 100 条、附件 10、盘点照片 5、工作卡各类长度 | inventory/opening_workbook.py:5-7；inventory/workbook.py:124；products/service.py:647；inventory/attachments.py:17；inventory/count.py:45；work/contracts.py | 网页、CC | 自定 | B：拦下并说明；错误条数给了总数 | 少见 | 合理 | stock-entry.js ATTACH_MAX 与服务端各写一份 |
| 低 | 收银日汇总一晚最多补 62 天 | express/pos_day.py:31 | 定时 | 注释 | C：分几晚补完 | 少见 | 合理 | — |
| 低 | CC 列表类：明细 40 行、原件 3 页、各 LIST_MAX 20/50、SETS_MAX 12 | express/cc_tools.py:662-665；masters/cc_context.py:18；各 cc_tools | CC | 自定 | 带 total 或 more（C/D） | — | 合理 | — |

只列一行的内部细节：cashier/vat.py、express/bulk.py、inventory/sources.py、card_export.py 里的 CHUNK=500 和 BATCH=200（内部分批）；log_error 的 [-1500:]/[-3000:]；work 卡片动态只取 200 条；printing 每页 10/22 行（会分页）；网页各列表用 page_length 翻页；选择框一般 20 条；choices.py 里的 LIMIT 200 FOR UPDATE；LINE 未读 UNSEEN_MAX=10；line_questions 的 READ_KEPT=30 和 READ_FALLBACK=90 秒；COMPANIES_MAX、DEVICES_MAX、BOOKS_MAX；express/companies.py 的 PENDING_TTL=6 小时；PAYMENT_ROWS_MAX=200。
