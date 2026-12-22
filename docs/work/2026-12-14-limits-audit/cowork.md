# 限制核查附录：cowork（子代理原始结果）

只读核查，2026-12-14，基线 a70570e4a。高、中两级已在总表 [2026-12-14-limits-audit.md](../2026-12-14-limits-audit.md) 复核去重；本附录低级条目为子代理初判，未逐条复核。

**高/中摘要**
- 高｜`companies/pending.py:39` 待处理全空间只取最新 500 张再按公司分，列表、计数、早报、CC 都漏旧单
- 高｜`intake-upload.js:1279` 加 `history/api.py:123`：同一原件只取前 100 张，176 张的文件看不到第 101 张起
- 高｜`companies/choices.py:56` 记住的选择每类只列 30 条，不提示也不能翻页，没列出的照样在推送时生效
- 高｜`assistant/guide_documents.py:26` 引导式写入一次超过 200 张单就静默截掉
- 中｜`guide_documents.py:25` 加共用层 `steps.py:29`：引导卡一步最多 20 份，300 张要分 15 轮
- 中｜`recon_center/jobs.py:30` 对账超过 200 份文件，提示却写「请上传两份文件」，原因不对
- 中｜`invoice_ocr.py:58` 销项核查发票读满 150 分钟就用已读的核对，没读完的点名请重传
- 中｜`intake-upload.js:39` 页面等 60 分钟就判「超时失败」，服务端可能还在读
- 中｜`assistant/pending_api.py:277` 记住现用账套后，同组只接着判 50 张，其余照旧停着
- 中｜`push/application/service.py:650` 要选的项里存货只给前 5000 个、科目 2000，与共用层上限 20000/3000 不一致
- 中｜`push/express/pushed.py:27` 进项票号进 Express 只留后 15 字节，没有提示
- 中｜`readback/service.py:53` 差异表只存 200 行，网页和 CC 的「没列出」数字按 200 算，不准
- 中｜`readback/history.py:51` 历史学到的规则每类只列 200 家供应商，超出的看不到也删不了
- 中｜`companies/context.py:18` 给 CC 的公司说明只列 3 台电脑的文件夹，第 4 台静默丢掉
- 中｜`assistant/tools.py:556` 本对话识别出的单最多 500 张，静默截断
- 中｜`tax/service.py:25` 预扣税申报草稿一次保存超过 200 处修改，多出的静默丢掉

---

# cowork 模块限制核查

## 高 / 中

| 严重 | 值 | 文件:行 | 影响入口 | 依据 | 超出行为 | 真实会碰到? | 判断与建议 | 多处重复 |
|---|---|---|---|---|---|---|---|---|
| 高 | 待处理粗筛 `PENDING_MAX=500`；页面 `LIMIT_MAX=200`；CC `PENDING_MAX=50` | companies/pending.py:39,40,473,582；assistant/company_tools.py:323 | Cowork 网页「待处理」页和侧栏计数、CC 对话、早报（:708）、代录一组去重（`documents()`） | 注释只写了「最多 500 张」；509230aab / 183832c93 定的，没有说明为什么是 500 | A。`_candidates` 按 `modified desc` 在整个工作空间取 500 张，之后才按公司分。超出的旧单不进列表、计数、早报，也不进 CC 的 count（count 是这 500 张里算出来的，所以也不准）。选了推送去向、15 分钟没推的单都算「没推」 | 会。42–44 本账套、每月每客户约 300 张，积压很容易超过 500 | 值不合理，处理也不合理。计数应在 SQL 里 COUNT；按公司看时先在 SQL 里按账套/税号筛；超过上限要明示 | 有：50 / 200 / 500 三层 |
| 高 | 同一原件取「兄弟票」`limit:100`；服务端 `min(limit,100)` | public/desk/intake-upload.js:1279；history/api.py:123 | Cowork 网页从列表点「复核」进复核页（「发票」下拉） | 8c0c69e6f 工作台初版，没有说明 | A。按 `source_index` 只取前 100 张。打开第 101 张以后的票时，`siblings.includes(name)` 为假，下拉只剩这一张，也不提示 | 会。一份 70 页的文件有 176 张票 | 不合理。`source_file` 查询应翻页取全，或这个场景放开上限 | 有：前后端各写一次 100 |
| 高 | 记住的选择每类显示 `SHOWN=30`；读取 `READ_MAX=200`（按连接、所有类合计） | companies/choices.py:55,56,446；push/choices.py:214 | Cowork 网页公司主档页「记住的选择」；CC 读公司资料（company_tools `CHOICES_MAX=200`） | 文件头写了「每类最多显示 SHOWN 条」，没写理由 | A。超过 30 条的不显示，没有「还有 N 条」，也不能翻页。超过 200 条时连读都读不到。但这些记忆照样决定推送（科目、现购/赊购、对方档），在页面上看不到、删不了（只有 CC 按 key 查找能绕过） | 会。每月 300 张油票来自很多加油站，按供应商记的科目和现购/赊购很快超过 30 | 不合理。加搜索/翻页和总数；读取按类分页 | 有：30 / 200 / company_tools 200 |
| 高 | 一次引导最多 `DOCS_MAX=200` 张单 | assistant/guide_documents.py:26,50（复核 :188、拒收 :260、推送 :278、:289）；pearnly_core/assistant/guide/steps.py:28 `ROWS_MAX=200` | CC 引导式写入、代录对话 | f96b4029d，没有说明 | A。`_ids()` 静默 `[:200]`，复核卡、推送、拒收都只看前 200 张，不提示 | 会。176 张一份再加别的文件，或一个月 300 张 | 不合理。超过上限要明示，或分批续做；应与在修的 `PUSH_MAX` 一起处理 | 有：core 的 `ROWS_MAX` 也是 200 |
| 中 | 引导卡一步最多交 `FILES_MAX=20` 份 | assistant/guide_documents.py:25,64；pearnly_core/assistant/guide/steps.py:29,215 | CC 引导式写入、代录 | core 注释写「一步最多交几份」 | B。core 校验超过 20 份就拒收；cowork 这边另外静默 `[:20]` | 会。300 张照片要交 15 轮 | 值偏小。建议放宽或自动分批 | 有：两处各写 20 |
| 中 | 对账一次两口合计 `MAX_FILES=200` 份 | recon_center/jobs.py:30,82-83 | Cowork 网页对账（银行、收入、销项核查）；CC 对话 `cowork_recon_start` | 注释说存折一页一张照片、发票很多张，但没说为什么是 200 | D。超过 200 份时抛 `reconciliation.files_required`，界面写「请上传两份文件」，原因不对 | 会。销项核查的发票照片或存折照片，一张一份 | 值可接受，提示不合理。另设词条写明上限 200 份、建议合并成 PDF | 无 |
| 中 | 销项核查等发票：排队 `QUEUE_LIMIT=90 分钟`、读取 `READ_LIMIT=150 分钟`；后台任务 vat 5 小时、bank/income 3 小时；页面轮询 3 小时/5 小时加 2 分钟 | recon_center/invoice_ocr.py:57,58；recon_center/jobs.py:37；recon_center/document_ocr.py:51,57,60（50 分钟）；public/desk/recon.js:21 | Cowork 网页对账、CC 对话对账 | 8720b7b25；压测 rO / rQ / V02 | B/D。到时就用已经读出的发票核对，没读完的文件点名请重新上传 | 可能。一个月几百张发票、识别名额紧张时 | 值合理，处理合理。可考虑超时后自动续读剩下的 | 有：后端时限与 recon.js 各写一份 |
| 中 | 页面等识别最多 `POLL.max_ms` 60 分钟；忙时重交 60 分钟；连续 4 次读不到状态算失联 | public/desk/intake-upload.js:39,61,1126,1130 | Cowork 网页录入上传 | 4887aa249「do not expire paid work」 | D。60 分钟后把这一行标「失败/timeout」，但服务端可能还在读，之后结果照样出现在列表里 | 可能。70 页 176 张、名额紧张时 | 处理不合理。超时应写「仍在识别，稍后在列表查看」，不要写失败 | 无 |
| 中 | 记住现用账套后同组接着判：`GROUP_MAX=50`，扫描 `GROUP_SCAN=500` | assistant/pending_api.py:277,278,311 | Cowork 待处理页、CC（选账套后） | 注释写「多的仍停着，展开时预选记住的那份」 | D。只接着判 50 张；扫描是在整个工作空间按单据日期取最早 500 张，别家公司的单会占掉名额。其余照旧停在「多份账套」，用户以为整组都处理了 | 会。新年度账套出现时，一个月 300 张一起停下 | 改成后台分批续做到全部判完 | 无 |
| 中 | 要选的项：存货 `[:5000]`、科目 `[:2000]` | push/application/service.py:650,654,657；共用层 pearnly_core/cc_desktop/wire/report_rules.py:16 `MAX_ACCOUNTS=3000`、:101 `MAX_CATALOG=20000` | Cowork 复核页和待处理选项（targets.js:399 Autocomplete）、CC | 无注释 | A。第 5000 个以后的存货、第 2000 个以后的科目不在下拉里，打字也搜不到，没有提示 | 可能。1GB 以上的零售账套存货多于 5000 | 值不合理，与上报上限不一致。改成服务端搜索 | 有：与共用层上限不一致 |
| 中 | 进项票号 `REF_NO_BYTES=15`（cp874） | push/express/pushed.py:27,30 | Express 推送（网页、CC、定时任务、代录）；回读比对 | 外部硬约束：Express REFNUM C(15)；照 CC 桌面版 `fit_ref_no` 写，有测试锁两边一致 | A。放不下就先去掉 `- / . 空格`，再只留后 15 字节，界面上没有提示 | 会。泰国税票号常带分店和斜杠，长度超过 15 | 值合理（外部约束），处理基本合理。建议复核页或推送结果显示「写进 Express 的号」 | 有：companion 端也有一份 |
| 中 | 回读差异表只存 `CHANGES_KEPT=200` 行；CC 只给 `READBACK_ROWS_SHOWN=20` 行 | readback/service.py:53,424,463；assistant/tools.py:4138-4140 | Cowork 网页回读、CC 回读、自动推 R2（month_status 的 truncated） | 注释写「差异表只存前 200 行，调用方把覆盖的单都当被改」 | D。工作簿是全的；网页和 CC 视图最多 200 行，CC 的 `*_not_shown` 按存下的 200 行算，比实际少；自动推遇到截断就把整份当被改（偏保守） | 会。会计在一个月 300 张里大量改单时 | 视图应带「共 N 条、只存 200」；`not_shown` 改用 summary 的计数 | 无 |
| 中 | 主档页 Express 历史学到的规则 `COMPANY_ROWS_MAX=200` | readback/history.py:51,232-233 | Cowork 公司主档页（钩子 `cowork_company_history_choices`） | 注释「每家最多列这么多家供应商」 | A。每类只列前 200 家供应商，没有提示；之外的照样在推送时用，页面上删不了 | 少见。大客户 12 个月里稳定的供应商超过 200 家 | 加翻页或搜索 | 无 |
| 中 | CC 公司说明 `FOLDERS_MAX=3` | companies/context.py:18,171 | CC 对话（公司上下文） | 文件头「文件夹最多 3 台电脑」 | A。第 4 台以后的文件夹绑定静默不给模型；账套（:165）和规则（:109）都有「还有」提示，文件夹没有 | 可能。一个事务所 4 台电脑 | 加一句「还有 N 台：调用 cowork_company_profile」 | 无 |
| 中 | `CONVERSATION_DOCUMENTS_MAX=500` | assistant/tools.py:556,584 | CC 对话 `cowork_list_documents this_conversation` | 68adc1ef4 | A。静默 `[:500]`，没有 note | 少见。一段对话里 300 张油票加 176 张一份的文件，已接近 500 | 加 note，或翻页 | 无 |
| 中 | 预扣税申报草稿一次保存 `EDITS_MAX=200`；`ANSWERS_MAX=50`、`DELETE_MAX=50` | tax/service.py:25-27,227,292,378,392 | CC 预扣税（ภ.ง.ด.3/53）/ 增值税（ภ.พ.30）草稿 | 0e73418a6 | A。超出的修改静默丢掉，也不进 `rejected` | 少见 | 超出部分写进 `rejected` 或直接拒 | 无 |

## 低

| 严重 | 值 | 文件:行 | 影响入口 | 依据 | 超出行为 | 真实会碰到? | 判断与建议 | 多处重复 |
|---|---|---|---|---|---|---|---|---|
| 低 | `PUSH_MAX` / `LIST_MAX`（来自 `direct_push`） | assistant/tools.py:40-41 | CC | — | 已在修 | — | 已在修 | — |
| 低 | `LIST_SCAN_MAX=2000` / `LIST_SCAN_PAGE=200` | assistant/tools.py:44,670,696 | CC 列单据 | 审查 10-15 | B/D：有 note，要用户缩小日期 | 偶尔 | 合理 | 无 |
| 低 | `RECOGNIZE_MAX=10`、`POS_FILES_MAX=5`、`FOLDER_FETCH_MAX=5`、`ORIGINAL_PAGES_MAX=3`、`WITHDRAW_MAX=20`、`DELETE_MAX=500`、`FOLDER_BATCH_MAX=20` | assistant/tools.py:1411,1888,3879,2580,2739,2792,3545 | CC 对话 | schema 的 `maxItems` | C：模型自己分批；超出时代码另外静默 `[:N]`；任务批量超过上限会明说 | 300 张时会多轮调用 | 可接受 | 有：schema 与代码各写一次 |
| 低 | `EXPORT_MAX=100`；roundtrip 校验 `len>100` | assistant/tools.py:2793；roundtrip/export_mapping.py:260；intake-upload.js:823 | CC 导出、网页导出 | 9a0eed22f | 网页 C（每 100 张一份下载）；CC 要模型分批 | 300 张就是 3 份 | 可接受 | 有：3 处 |
| 低 | `RECON_ROWS_READ=5000`、`RECON_ROWS_SHOWN=30` | assistant/tools.py:2848,3018,2975 | CC 对账结果 | ad63a6025 | 超过 5000 行时未配上的数只按前 5000 行算，没有 note | 少见 | 加 note | 无 |
| 低 | 等待时长：REFRESH 60 秒、RECOGNIZE 90 秒、RECON 90 秒、READBACK 90 秒、MRERP 读 60 秒、FOLDER 45/90 秒、`RECON_DEDUP` 600 秒 | assistant/tools.py:737,1412,2846-2847,4067,2046,3875-3876 | CC | — | C：回「仍在进行」，之后再查 | — | 合理 | — |
| 低 | `OUTCOMES_MAX=20`、`WRITTEN_MAX=50`、`KNOWN_NUMBERS_MAX=2000`、`PUSHED_MAX=3000` / `PUSHED_EARLIER_DAYS=92` | push/application/service.py:1129,1159,1276,1293,1296 | CC 推送结果、收入对账、回读 | 注释写「同 CC 上限」 | 静默 `[:N]` | 不会（300 张/月） | 合理 | 有：与 `direct_push` 同值 |
| 低 | 重试延迟 `[60,300,1800]`、`ERP_MAX_RETRIES=3` | push/retry.py:15,17；push/lifecycle.py:171 | 无（只做纯分类，`retry_delay_sec` 没有调用方使用） | 旧来源 ec2e5c95 | — | — | 疑似遗留；可删或注明 | 无 |
| 低 | MR.ERP `JOB_TIMEOUT=600` 秒；`dispatch_next LIMIT 20` | push/mrerp/runner.py:47,63 | MR.ERP 推送 | — | 前 20 条全不是 MR.ERP 时这一轮不排，等 5 分钟巡检 | 少见 | 可接受 | 无 |
| 低 | 自动推判档：`EARLIEST_DAYS=60`、`HISTORY_FRESH_DAYS=31`、`RECENT_SCAN_MAX=1000`、`RECENT_PERIOD_MAX=6`、`OVERRIDE_DAYS=60` | push/express/automation.py:44,46,92,97,67 | 自动推（网页、LINE、定时任务） | 回放数据，注释很详细 | B：降为 B/C 交人，并记原因 | 补录 60 天前的旧月份时全落 C | 合理 | 无 |
| 低 | 自动推扫描：`WINDOW_DAYS=3`、`SCAN=1000`、`BATCH=200` | push/automation/sweep.py:28-30 | 网页、LINE 自动推 | 文件头 | 超过 3 天没判的票不再自动推，落入待处理「没推」；改过的票（`edit_count>0`）一直占扫描名额 | 少见 | 可把 `edit_count` 过滤放进 SQL | 无 |
| 低 | `USED_MAX=10`、`VALUE_MAX=60` | push/express/company_choices.py:162,32 | 推送留痕和公司规则值 | — | 一张单冻结的规则只记 10 条；值超过 60 字拒收 | 少见 | 可接受 | 无 |
| 低 | 回读结果字段宽度（`TEXT_MAX=300`、科目码 30 等）、`ROWS_MAX`、`RAW_MAX_BYTES=400MB` / 历史汇总 50MB、`SUPPLIERS_MAX=5000`、`CODE_MAX=20`、`SINCE_DAYS=365` | readback/contracts.py:33-38,120-145；readback/service.py:55；readback/history.py:47；readback/history_rules.py:27-31 | 回读、科目建议 | 防坏报文 | B/D：整份记 `data_invalid`（原因笼统），历史建议静默没有 | 不会（这些上限都大于 DBF 宽度；一个月的数据远小于 400MB） | 合理 | 无 |
| 低 | `MONTH_SCAN_MAX=500`、`DOCNUMS_MAX=2000`、`DOCNUM_MAX=20` | readback/service.py:538；readback/contracts.py:33-34 | 月结核对、回读点名 | — | 静默截 | 不会 | 合理 | 无 |
| 低 | `MAX_ACCOUNT_SETS=5000`（connections/reports.py:60 的注释还写「50」，已过时） | targets/projection.py:34；connections/reports.py:60-68；connections/pool.py:350 | 账套目录 | 用户 10-07 | 截断并回报截掉几份 | 不会 | 改注释 | 有 |
| 低 | `BOOKS_MAX=20`、`SETS_MAX=12`（有提示）、`RULES_MAX=40`（有提示）、`RULES_MAX=500`（B） | companies/identity.py:25；companies/context.py:17,21；companies/rules.py:27 | 主档页、CC | — | 主档页按新年度在前截 20 份，没有提示 | 不会（一家公司的账套不超过 20 份） | 可接受 | 无 |
| 低 | `LEDGER_MAX=5000`、tax/sources `SCAN_MAX=5000`、证书 `LIST_MAX=5000` | companies/ledger.py:30；tax/sources.py:23；history/certificates.py:27 | 月结台账、申报草稿 | — | B/D：带 `truncated` 标记 | 不会 | 合理 | 无 |
| 低 | 预扣税配对：`PAIR_DAYS=45`、`LOOKBACK=90`、`SUBSET_CANDIDATES=12`；`EWHT_TO=2027-12-31`；合并后票号 `[:60]` | tax/wht.py:76-80,70,374 | 预扣税草稿 | 电子预扣税率是法定期限 | 配不上就交人；票号参考文字截掉（金额不受影响） | 2028 年起要更新期限 | 期限到时更新 | 无 |
| 低 | 对账匹配窗口：`DATE_TOL_DAYS=7`、`MATCH_DAYS=5`、`SAME_LINE_DAYS=3`、合并分组 `WINDOW_DAYS=3` / `MAX_ROWS=400`、刷卡手续费和净额结算 3 天 | reconciliation/bank_matching.py:31；bank_recon_service.py:914,430；bank_groups.py:15-16；bank_card_fee.py:18；bank_net_settlement.py:17 | 银行对账 | 业务规则 | 配不上的列为「未配上」，用户看得到 | — | 合理 | 无 |
| 低 | `MAX_REREAD_PAGES=50`、`MAX_PHOTO_PAGES=300` / `MAX_PAGE_REFS=200`、`KNOWN_NUMBERS_MAX=2000`、`ROW_NOTE_LIMIT=30`（带 +N）、`ROW_LIMIT` / `LIST_LIMIT` 翻页 | reconciliation/bank_reread.py:31；income_recon_contracts.py:49-50；income_recon_service.py:95；recon_center/vat_check.py:55；reconciliation/recon_tasks.py:14-16 | 对账 | — | 超过 50 页不换方法重读，余额链断点照样标出（B） | 少见 | 合理 | 无 |
| 低 | `CONFLICT_RETRIES=5`、`DEFAULT_MAX_RUNNING=6`、排队 25 分钟、`MAX_BYTES=25MB` | recon_center/jobs.py:46,31；slots.py:19；admission.py:12 | 对账 | — | C/B | — | 合理 | 无 |
| 低 | 文件夹任务：`OFFLINE_RETRIES=36`（×10 分钟 = 6 小时）、`FOLLOW_DAYS=30`、`ORDER_MAX_WAIT=12 小时`、`FETCH_LIST_MAX=5000`（有 truncated 标记）、`MAX_ROOTS=200`、`FOLDERS_TOTAL=20000`、`LIST_MAX=10`（有「还有」）、`REMIND_MAX=3`、`BATCH_MAX=20`（B） | folder_intake/pump.py:44-47；contracts.py:61-66,272,628,685-688；rules.py:33 | 文件夹与定时任务 | 775974997 等 | 电脑 6 小时没报上账套就记失败（B） | 少见 | 合理 | 有：`REMIND_MAX` 在 JS 也写一份 |
| 低 | 客户导入 `MAX_ROWS=500`（B）、`FIELD_LIMITS`；POS `MAX_DAYS=100`（B）、`MAX_ITEM_LINES=999`（Express NXTSEQ C(3) 外部约束）、留痕 `rows[:500]` | masters/client_import.py:34；masters/workspace_import.py:65；pos_import/contracts.py:40-41；pos_import/service.py:148 | 主档导入、POS 导入 | — | B | 不会 | 合理 | 无 |
| 低 | 盘点 `PHOTO_LIMIT=5`（B，JS 同值）、`MAX_ROWS=10000`、备注 `[:2000]` 静默截 | stocktake/counting.py:20；stocktake-entry.js:11；stocktake/contracts.py:23；stocktake/desk_api.py:87,211 | 盘点 | — | B / A（备注） | 不会 | 合理 | 有 |
| 低 | work 看板各字段上限（标题 200 字、附件 25MB 等）；提醒只补发 30 天内的 | work/contracts.py:25-69；work/reminders.py:14 | 看板 | — | B | 不会 | 合理 | 无 |
| 低 | 删除 `MAX_RECORDS=500`（B）、文字层 `PAGES_MAX=20`、清单 8MiB 上限（B） | history/removal.py:21；history/text_layer.py:15；files/access.py:17 | 录入 | — | B | 不会 | 合理 | 无 |
| 低 | 主档没读到时页面等 45 秒放弃（`MASTERS_WAIT`）；连接列表 `limit:100` | public/desk/targets.js:412,37,137；intake-upload.js:1012 | 网页推送 | — | B：照实说这次先不推 | 少见 | 合理 | 有 |
| 低 | 上传大小、PDF 页数（128）在共用层 `pearnly_core.originals.rules` | files/service.py:18,33 | 录入 | 不在本模块 | — | — | 归共用层核查 | — |

## 只记一笔的内部细节（不展开）

- 原因、错误、日志文字截断：`[:300]`、`[:200]`、`[:500]`、`traceback[-1500:]`、`REASON_MAX=2100`、`REASONS_MAX=140`（history/push_state.py:20,179）
- 请求号和摘要：`hexdigest()[:N]`、名字 `[:40]`、`[:48]`
- 缓存和保留期：`FOLDER_LISTING_TTL` / `FOLDER_FETCHED_TTL` 600 秒、`RESULTS_TTL` 24 小时、`DIGEST_TTL` 12 小时、`PRESENCE_TTL` 7 天、`FILES_TTL` / `EXPORT_TTL` 7 天、wht `CACHE_TTL` 2 小时、pdf_text 6 小时、slots `ARGS_TTL` 2 天、rerun `KEEP_DAYS` 7 天、`OVERRIDE_KEEP_DAYS` 90 天、`PER_DOCUMENT_DAYS` 90 天
- 租约和锁：connections/refresh `LEASE` 900 秒、`JOIN` 120 秒；mrerp_collector 180 秒；mrerp_menu_reader 240 秒；pump `LOCK` 120 秒、`STEP` 45 秒；`ONLINE_SECONDS=180`
- 账套资料重读 10 分钟 / 30 分钟（connections/account_masters.py:23,25）、派单到哪台电脑：已在修
