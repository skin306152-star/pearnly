# 限制核查附录：ocr-originals（子代理原始结果）

只读核查，2026-12-14，基线 a70570e4a。高、中两级已在总表 [2026-12-14-limits-audit.md](../2026-12-14-limits-audit.md) 复核去重；本附录低级条目为子代理初判，未逐条复核。

**高 / 中摘要**
- 高：Cowork 走 Claude 时，读不出（结果为空）就每 30 秒重试一次、每次重新付费，用户只看到「识别中」，直到排队时限才失败。
- 高：甲骨文识别服务读一段的总时限是 240 秒（Haiku + Opus + 明细补读），密的 8 页段会超时；超时后要么在本机重读一遍（付两次费），要么推迟重试、反复付费。
- 中：Claude 路线中途不让出，长文件超过队列 600 秒硬时限就被判成程序错误整份失败，已付费的段作废。70 页的文件必碰。
- 中：ERP 网页后台识别没有断点，中途限流或超时只提示「忙」，重试要整份重新付费。
- 中：Cowork 明细合并去重，同一张票上名称、数量、单价都相同的行会被悄悄删掉，名称互为子串的也会删。
- 中：多页 TIFF 只读第一页，其余页悄悄丢掉。
- 中：每个商户最多 50 份排队，超出时 LINE、CC 直接拒收，让用户重发。
- 中：未付费的工作单排队 30 分钟就判过期，识别进程只有 2 个，一次涌进几十份时排在后面的会失败。
- 中：文件夹任务每台电脑最多 50 个；42–44 本账套各设采购、销售两个任务就超了。
- 中：Cowork 录入工作台只显示最新 50 条，没有翻页，统计却按全部算。
- 中：谷歌路线按单号并票，同一页几张油票被读成同一个机打码时会并成一张。只修了 Claude 路线。
- 中：谷歌路线单页文字超过 3 万字直接截掉，不提示（少见）。

---

```markdown
# ocr-originals 限制核查（只读）

| 严重 | 值 | 文件:行 | 影响入口 | 依据 | 超出行为(A/B/C/D+说明) | 真实会碰到? | 判断与建议 | 多处重复 |
|---|---|---|---|---|---|---|---|---|
| 高 | 读不出时 `Deferred("claude_no_result", 30)`，无次数上限 | apps/pearnly_cowork/pearnly_cowork/ocr/execution/claude.py:128-129,141-142,156-157；pearnly_core/execution/work.py:329-331 | Cowork 网页/LINE/CC/文件夹（Claude 租户） | ADR-022 注释「交工作单重试」；无回放依据 | A：同一份每 30 秒重读一次，每次 `_charge` 付 Haiku+Opus 的费（结果为空不存断点）。未付费就重试到排队时限 30 分钟后 `queue_expired`；有段已付费则续跑 3 小时。用户只看到「识别中」 | 会：密页超输出上限（已在修的 16000）、模型连续两次读不出等确定性失败都会进这个循环 | 不合理：读不出要分清「可重试」（限流、网络）和「确定读不出」。后者在有限次（比如 1 次）后标红交人工，别无限付费 | ERP 读不出直接报「Recognition returned nothing」（B），两边口径不一致 |
| 高 | 站点等甲骨文回复 `SEND_TIMEOUT=(5,240)`；甲骨文上 Anthropic 客户端 `timeout=180, max_retries=3`；明细补读不限次数 | pearnly_core/claude_ocr/client.py:16,109,132,196,230；claude_ocr/server.py:158；claude_ocr/lines.py:128-141 | 三产品全部 Claude 入口 | 5edbd5e43（ADR-022）定值，没写依据 | A（费用）+ D：一段要跑 Haiku → Opus（8 页、最多 16000 输出）→ 每张空明细票再补读，常超过 240 秒。`_remote` 超时后返回空，转 `_local` 在本机再读一遍（甲骨文那边照算、结果丢掉，付两次费）。原件在甲骨文时（`_edge_part`）抛 `Deferred("oracle_unreachable")`，反复重读、反复付费，直到过期。Opus 单次超过 180 秒时 SDK 再重试 3 次 | 会：70 页 176 张、一页多票、明细多、要升级的段 | 不合理：等待时限要不小于最坏的「Haiku+Opus+补读」耗时，或甲骨文改成异步交回结果，或按段存断点；补读设次数和时间预算；超时不再回本机重读 | 240、180、3 次、补读无上限分在 4 处 |
| 中 | 队列硬时限 `JOB_TIMEOUT=600`；Claude 路线读长文件不让出（谷歌路线 420 秒让出） | pearnly_core/execution/work.py:24,140,363-366；cowork/ocr/execution/workflow.py:121-135（谷歌路线 189 行有让出） | Cowork 和 ERP 的 LINE/CC/文件夹（ERP 网页另用 3600 秒） | d5e783e90；pool.py 注释承认 RQ 时限会在任务里抛出 | D：不开线程（生产默认 `PEARNLY_OCR_THREADS=1`）时，RQ 的 `JobTimeoutException` 被 `work.run` 的 `except Exception` 判成 `failed/workflow_error`，已付费的段作废，用户只收到泛泛的「识别失败」 | 会：70 页约 10 段，每段 40–200 秒 | 不合理：Claude 路线每段之间按 420 秒检查让出（抛 `Deferred("progress_yield")`，断点续读），和谷歌路线一致；Cowork 表格逐页读也一样 | 420 只在谷歌路线写了一份 |
| 中 | ERP 网页后台识别不在工作单里，没有断点 | pearnly_erp_portal/recognition/background.py:14,37；recognition/policy.py:132-145；claude_ocr/client.py:150-160（`work.checkpoint` 在工作单外返回空） | ERP 网页上传识别 | 10-02 为避开 120 秒网页时限改到后台 | D：中途限流、超时、甲骨文不通都提示「忙，请稍后再试」；重试从第 1 段重新付费，和上一行叠加时反复失败 | 会：长文件或密文件 | 值合理但处理不合理：网页识别也走工作单（有断点），或在后台任务里给 `pearnly_ocr_work` 断点上下文 | — |
| 中 | 明细跨页/同票去重：(名称,数量,单价) 完全相同的删；数量、单价相同且名称互为子串的删 | apps/pearnly_cowork/pearnly_cowork/ocr/grouping.py:90-174,221；results.py:47-48（Claude 路线每条票也经过这里） | Cowork 全入口（谷歌和 Claude 路线），对账中心发票核查 | ffdcd4776 照搬旧线上 v88「复写联去重」 | A：同一张票上合法的重复行（同一商品刷两次、每杯加料）、「น้ำ 1×10」和「น้ำแข็ง 1×10」这类会被悄悄删掉，明细合计对不上票面，推进 ERP 的明细变少；没找到明细合计和票面的复核兜底 | 会：便利店、餐饮小票常见；和提示词「Keep EVERY printed line occurrence」自相矛盾 | 不合理：单页、单张票不做去重；跨页只在确认是复写联时去重；删了行就标需复核 | — |
| 中 | 多帧图片（多页 TIFF）只算 1 页、只读第一帧 | pearnly_core/originals/rules.py:55,80；claude_ocr/pages.py:27-30,50-53；DMS ocr/ocr_service.py:135-137（PDF 只取第 1 页） | 三产品全部入口（12-03 起都收 TIFF） | 8a27ea015 明写「Images count as one page even if their container has multiple frames」 | A：第 2 页起悄悄丢掉，计费也按 1 页 | 会：扫描仪输出多页 TIFF 并不少见 | 不合理：收件时把多帧 TIFF 转成 PDF 或按帧算页；至少多帧的要拒收并说明 | rules / pages 两处 |
| 中 | `tenant_pending=50`、`pending=300`（全站） | pearnly_core/execution/budget.py:19-20；work.py:76-81；ERP integrations/intake.py:84-88,884-886；Cowork line/intake.py:98-104；assistant/tools.py:1472-1475 | ERP LINE/CC 代录、Cowork LINE/CC；Cowork 网页会自动重交（最多 60 分钟，C），文件夹 120 秒后再交（C） | 5b7181ace、b58581982 | B：LINE 立即回「队列忙，请稍后重发」，记录作废；CC 报 not_started | 会：一个客户月底一次发 50+ 张，或几个人同时发 | 值合理但处理不合理：LINE、CC 收下后在本地排队、自动补交，别让用户重发 | 名额检查 SQL 和 Redis 各一份 |
| 中 | 排队时限 `max_age=1800` 秒（未付费） | budget.py:20；work.py:78,330-331 | 全部走工作单的入口 | 注释：防几小时后才真正扣费 | D：排在后面的判 `queue_expired` 失败（推失败通知），用户要重传 | 会：Cowork 只有 2 个识别进程、每进程 1 线程（compose.yml:385,391），Claude 一份要 1–15 分钟，排 50 份时后面的会过期 | 值偏小：按「排队人数 × 平均耗时」或在真正开跑时才开始计时 | — |
| 中 | 文件夹任务每台电脑 `MAX_RULES=50` | apps/pearnly_cowork/pearnly_cowork/folder_intake/rules.py:30,360-361,459-469 | 文件夹与定时 | 63e2c7128；ADR-021 第 4 批「按电脑计」 | B：保存时报 `cowork.folder.too_many` | 会：42–44 本账套各设采购、销售两个任务 = 84–88 个，账套放在同一台文件服务器上就超 | 值不合理：至少 200，或按真实负载定 | `MAX_RULES*10`、`*4` 又派生出两处 |
| 中 | Cowork 录入工作台列表 `limit=50`，没有翻页 | apps/pearnly_cowork/pearnly_cowork/intake.py:120-134；frontend/src/pages/cowork/IntakePage.vue:145-149 | Cowork 网页录入工作台 | 7d4d5bfa4 | A：只显示最新 50 条，上面的统计却按全部算（数字对不上） | 会：每月约 300 张/客户 | 不合理：加翻页或按月筛选 | DMS intake/id_card.py:165 一样是 50 |
| 中 | 谷歌路线按单号并票（`by_number`） | cowork/ocr/grouping.py:267-275；results.py:49-50 | Cowork 谷歌租户（Claude 租户在 12-03 已绕开） | 主会话 12-03 只修了 Claude 路线 | A：同一页几张油票被读成同一个机打码时并成一张，丢票 | 会：一页多张油票（谷歌租户） | 不合理：谷歌路线同样不按单号跨页并，或并之前比金额和日期 | — |
| 中 | 谷歌路线单页 OCR 文字 `text[:30000]` | cowork/ocr/engine/runner.py:442,458 | Cowork 谷歌租户 | 照搬旧线上 | A：超过部分不交模型，后面的票或明细悄悄丢掉 | 少见（列表型的密页） | 超过时标需复核 | L3 提示词还有 `MAX_TEXT_LENGTH=20000`（prompts.py:15,25，只作参考，低） |
| 低 | 分段上限 `MAX_SEGMENTS=24` | claude_ocr/segments.py:16,130-132；ERP recognition/claude.py:80-85；Cowork execution/claude.py:65,75-78 | 三产品 Claude 入口 | f301a9521；12-03 按 128 页放宽 | ERP B/D：整份拒收，但提示「超过 N 页」的 N 是读到的页数，不是 128；Cowork D：剩下的页标「读不出」，不说是段数上限 | 少见：每段至少推进 1 页，一页一票时推进 7 页；单票加附件页的结构会推进得慢 | 值合理；ERP 提示改成按真实原因说 | 128 页和 24 段靠测试对齐 |
| 低 | 每段 8 页、输出 16000、`images[:8]` | claude_ocr/engine.py:13,41,69 | 全部 Claude 入口 | — | — | — | 已在修 | — |
| 低 | 给 Opus 的自检提示只取 `why[:12]` | claude_ocr/engine.py:79 | 全部 Claude 入口 | 没写依据 | A（轻）：一份 20+ 张票时，后面票的问题不点名（Opus 仍整份重读） | 一页多票、长段 | 可以接受；按票分组汇总 | — |
| 低 | Claude 缩图：长边 2000，PDF 按 170 DPI 渲染 | claude_ocr/pages.py:8-9,21 | 全部 Claude 入口 | e6dbfa98d「评测同一口径」 | 一页多张小票时小字被压缩，可能读错（不是截断） | 一页 4–6 张油票的 A4 扫描 | 观察：一页多票的金标单独评测；谷歌路线是 2400（workflow.py:210），两边不一致 | 2000 / 2400 两份 |
| 低 | 甲骨文一次最多 20 份原件 | claude_ocr/server.py:126-127 | ERP 网页/CC 一次带多个附件 | 没写依据 | D：返回 400，站点转成 `Deferred("oracle_error")`，网页提示「忙」 | 少见 | 站点侧先挡住、说清原因 | — |
| 低 | 甲骨文请求体 `MAX_BODY=60MB` | claude_ocr/server.py:17,51-52；client.py:116-118 | 带图交识别的入口 | rules.py:27 注释 | C：返回 413 后在本机直接调 Anthropic | 不会（上传上限 40MB） | 合理 | 和 `UPLOAD_MAX_BYTES` 靠注释对齐 |
| 低 | 上传 40MB / 文件 100MB / PDF 128 页 | pearnly_core/originals/rules.py:21,25,30-31；upload_limits.py | 三产品全部上传 | 8a27ea015、11-10 压测 | B：明确报「太大 / 页数太多」 | 70 页够用 | 合理 | 前端、CC 契约、开户脚本各写一份（有测试核对） |
| 低 | DMS 身份证 `MAX_ID_CARD_MB=15` | apps/pearnly_dms/pearnly_dms/ocr/ocr_service.py:23,257-260 | DMS 网页/LINE | 没写依据 | B | 少见 | 可以改读共用层的值 | 和 40MB 各写一份 |
| 低 | 文件夹本站中转上传 `inline_max_mib=15` | cowork/folder_intake/settings.py:7；machine.py:329-333,378 | 文件夹（直传不可用时） | 没写依据 | B：登记成失败 `cowork.folder.too_large` | 少见（一般走直传） | 改成 40MB 共用值 | 第三份大小上限 |
| 低 | Cowork 交 Cloud Run `MAX_CONTENT_BYTES=20MB`、服务端 `MAX_BODY=30MB` | cowork/ocr/remote/contract.py:17；remote/app.py:20；workflow.py:144-146 | Cowork 谷歌租户 | Cloud Run 请求体 32MiB | C：退回本机读 | — | 合理 | — |
| 低 | 并发 4 / 每租户 2 / 每分钟 30 次；原地等每步 20 秒、每次调用最多 60 秒 | budget.py:19；provider.py:82-83,110-119 | 谷歌路线全部（Claude 不经过这里） | 09-27 压测 | C：推迟后续跑 | — | 合理 | — |
| 低 | 文件夹同时识别上限 = `tenant_concurrency//2` = 1 | cowork/folder_intake/pump.py:215-233；settings.py:7 | 文件夹与定时 | 10-07 测试机 | C：一次只交 1 份，月底几千份要排几十小时 | 会（慢，不丢） | Claude 路线不占谷歌名额，可以单独配 `ocr_inflight` | — |
| 低 | 谷歌调用超时或连接中断判「结果不明」，不自动重放（读超时最多 180 秒） | provider.py:151-180；work.py:320-322,359-362 | 谷歌租户全部 | 防重复付费 | B：整份判 uncertain，通知失败 | 偶发 | 合理 | — |
| 低 | ERP 谷歌路线 `MAX_OUTPUT_TOKENS=8192` | erp recognition/policy.py:32 | ERP 谷歌租户 | 语料实测 | B：读不出的页标 `page_unread` | 少见 | 合理 | Cowork runner.py:59 也是 8192 |
| 低 | 对账文档复读最多 10 页、每次读 2 页、文字层最多 200 页 | cowork/ocr/enterprise/pipeline.py:121,313；pages.py:44；text_layer.py:18 | Cowork 对账 | 09-30 用户同意 | 超过 10 页后不再复读（自检照样标）；超过 200 页不走文字层（C） | 少见 | 合理 | — |
| 低 | 税局查询超时 5 秒、重试 1 次，「查不到」缓存 7 天 | pearnly_core/revenue_department/service.py:19-21,95-98 | 三产品税号核对 | 没写依据 | A（轻）：新注册 VAT 的公司 7 天内一直显示「查不到」 | 少见 | 「查不到」缓存缩到 1 天 | — |
| 低 | 文件夹：根目录最多 200 个（多出的丢掉）、下级文件夹合计 2 万、列文件最多 5000、待处理计数最多 500 项 | cowork/folder_intake/contracts.py:57-66,272-273,329,379-406,451 | 文件夹 | 协议上限 | A（轻）：超出的悄悄丢掉 | 不会（44 本账套） | 合理，丢的时候记一笔 | — |
| 低 | 文件夹提醒/简报列 10 条、通知 20 条、每家公司最多 20 台电脑、推送离线重试 36 次 × 600 秒 | contracts.py:542,685-688；company_folders.py:34；pump.py:46-47 | 文件夹 | — | C / B，有「还有 N 项」 | 不会 | 合理 | — |
| 低 | 预览：PNG 超 400KB 改 JPEG、照片长边 2048、最多 1600 万像素；对账逐页最多 4000 万像素 | originals/checks.py:16-19,116；claude_ocr/pages.py:76-97；inputs_runtime/source.py:18-19 | 预览、对账 | — | B（超大页抛 ValueError） | 不会 | 合理 | 4000 万两处 |
| 低 | 签名链接上传 15 分钟、下载 5 分钟 | originals/links.py:13-14；gcs.py:20-21 | 直传 | — | B | 不会 | 合理 | 两处 |

内部细节（不展开）：ocr_record.py:38-43 记录截 140/500 字；各处错误信息 `[:200]`/`[:300]`/`[:500]`；budget `STATS_KEEP_SECONDS` 2 天；work.py sweep 每分钟 50 份、`PRUNE_BATCH=500`、断点保留 7 天；工作单参数 ≤32KB、参考号 ≤140 字（work.py:61-65）；pool `MAX_THREADS=32`、`SLOT_WAIT=300`；pages `MAX_PAGE_THREADS=16`；replay `MAX_DELAY=300`；recycle 300MB；方向模型阈值 0.9；ERP 进度保留 1 小时；DMS 门牌 `[:120]`；Cowork 示例 12 条 / 4 个税号 / 每税号 20 条；表格输入 30000 字/页（B，validate_document）；表格解压上限（10000 个成员、128MB、10 万行、50 万格）。
```

**需要主会话复核的推断**
- 600 秒那一条：依据是 RQ 的 `JobTimeoutException` 是普通 `Exception` 的子类，会被 `work.run` 的 `except Exception` 接住。仓库里没装 rq，我没能直接确认它的继承关系。
- 明细去重那一条：我没找到「明细合计和票面不符就标复核」的兜底；如果别处有，可以降一级。
