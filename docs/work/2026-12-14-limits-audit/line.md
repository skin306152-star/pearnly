# 限制核查附录：line（子代理原始结果）

只读核查，2026-12-14，基线 a70570e4a。高、中两级已在总表 [2026-12-14-limits-audit.md](../2026-12-14-limits-audit.md) 复核去重；本附录低级条目为子代理初判，未逐条复核。

范围内没有相册多图合并的等待窗口。三个产品都是一张图或一个文件算一个事件，各自识别、各自出卡；按用户排队时只用 imageSet 序号排先后。

**高**
- ERP 识别后排队、待出卡的票只存在 30 分钟的 LINE 会话里。会话过期，或中途点「收款」把会话覆盖，这些票就永远不出卡。记录在网页和 CC 里都看不到，用户也不知道，重发还会重复扣费。

**中**
- Cowork 同上：会话过期后排着的票不出卡、不提醒，但网页列表能看到。
- 从 LINE 取原件没有重试（ERP、Cowork、收款凭证）。偶发的网络或 DNS 抖动就判失败，只能请用户重发。
- 按行追问的整张题干把所有未定行全列出来，没有长度保护。超过 LINE 单条 5000 字时，回复和推送都会失败，题发不出，卡片永远不出。
- ERP 收款只列最早的 50 张未收清发票，第 51 张起看不到也选不了，没有提示。
- DMS 相似客户和同名被拒的候选只显示 4 位，后面的悄悄丢掉。
- DMS 连发几张身份证只认最后一张，前面的（含已付费识别的）悄悄丢弃。
- ERP 盘点手机页的票据固定 30 分钟、不续期，页面也不会自动重新换票。超时后保存报错，提示也不准。
- ERP 收单排队超过 6 小时会被悄悄落为失败，不发 LINE 通知（少见）。
- Cowork 识别结果的通知只记 2 天，超时完成的票不出卡、不提醒（极少）。
- ERP 收款转账凭证连发两张时，第二张被删掉且不回话，或被当成别的单据处理。

---

## 完整结果（line.md）

| 严重 | 值 | 文件:行 | 影响入口 | 依据 | 超出行为(A/B/C/D+说明) | 真实会碰到? | 判断与建议 | 多处重复 |
|---|---|---|---|---|---|---|---|---|
| 高 | 会话 30 分钟；排队票存在会话的 `intake_wait` 里 | erp_portal/integrations/line_flow.py:32,66；line_questions.py:16,36,343-357；line_collection.py:87-91,272-286（收款写同一会话，state 不同） | ERP×LINE | 自定（用户 09-25 定 30 分钟）；收单记录「网页列表看不到，只能从卡片进」（intake.py:10），只有 source=cc 的 READY 记录才被 CC 捞（express/operator.py:204、cc_tools.py:536） | A：会话过期，或答题中点「收款」把会话整份覆盖，排着的和正在问的票不再出卡，旧按钮回「此选项已失效」。记录停在 READY，网页和 CC 都找不到；用户只能重发，重复识别扣费 | 会：一次发 10+ 张，答题中途离开超过 30 分钟，或「还有 N 张」不点继续，或去录收款 | 不合理。排队和出卡进度应该落在收单记录上，不依赖会话；收款不能覆盖 `line_questions.KEPT` 那几个键；会话失效时把未出卡的票推出去，或让网页能列出 LINE 来源的 READY 记录 | Cowork 同构（见下一行） |
| 中 | 会话 30 分钟；票队列存在会话的 `tickets` 里 | cowork/line/flow.py:31,69；ask.py:15,299-317 | Cowork×LINE | 自定 | A：过期后排着的票不出卡，LINE 不告知；票在网页列表里能看到 | 会（同上） | 值合理、处理不合理。至少过期后下次进入时提醒「还有 N 张未处理」，或把未出卡的推出去 | ERP line_flow.py:32、line_collection.py:41、core line_session.py:41 各写一份 30 |
| 中 | 下载不重试；超时 60 秒 | core line.py:38,831-854（不走 `_retry_unsent`）；erp intake.py:128-146（任何异常都判 FAILED）；cowork intake.py:74-86；erp line_collection.py:958-964 | ERP、Cowork×LINE（收单、收款凭证） | 注释 line.py:42 记着 2026-10 宿主机 DNS 抖动；ERP 只在 Deferred 时重排 | B：回「Could not store this document」请重发（ERP 记录落 FAILED，源文件删除） | 会：一次 20 张偶发一张 | 不合理。LINE 内容还能再取，网络异常应按 Deferred 交队列重试，或像 DMS 那样重连一次 | DMS dms/line/out.py:131-146 已有一次重连，三处口径不同 |
| 中 | 按行追问题干列出全部未定行，没有长度保护（LINE 单条文字上限 5000） | erp line_items.py:302-313；cowork line/items.py:84-96 | ERP、Cowork×LINE | LINE 硬约束 5000 字；代码注释「文字没有按钮个数的限制」 | A：超过 5000 字时 LINE 回 400，回复和推送都失败。这张票停在「在问」，之后每次重带同一道超长题仍失败，卡片永不出 | 少见：明细 80+ 行的批发发票 | 不合理。超过约 4500 字时截断并写「还有 N 行」，或按行分条 | 两处各写一份 |
| 中 | 每次收款最多列 50 张发票（日期早的在前） | erp line_collection.py:581-586；collection/contracts.py:39；line_collection_cards.py:87（10 张一个气泡 × 5） | ERP×LINE 收款 | 自定：一笔收款最多 50 张；Flex 轮播上限 12 是 LINE 硬约束，这里 5 个气泡没碰到 | A：第 51 张起在 LINE 里看不到；打单号也只在列出的 50 张里找，找不到就当客户搜索；没有「还有 N 张」 | 少见到偶尔：长期赊账客户 | 上限合理、处理不合理。超出时提示，并让打单号能命中列表外的发票 | CC 用同一常量 cc_tools.py:529（那里会报错拦下，是 B） |
| 中 | 候选最多 4 位 | dms/line/cards.py:97,373（`candidates_message` / `name_taken_message`）；上游 intake/service.py:197 不限 | DMS×LINE 建档查重 | 注释「与原候选卡一致；quick reply 最多 13 项」——是自定，不是 LINE 限制 | A：第 5 位起不显示、也不能认领；同名被拒时也只列 4 位，正确客户在后面就只能编辑改名 | 偶尔：泰国常见名 | 不合理。可放到 12 位（加「新客户」共 13），或写「还有 N 位」 | — |
| 中 | 连发多张身份证只认最后一张 | dms/intake/flow.py:116（`pending_image` 被覆盖），401,451-458（不符就 draft_changed）；入口 dms/line/handlers.py:128 | DMS×LINE | 有意设计（「最后一张为准」） | A：前面几张悄悄丢弃；已在识别中的那张付费后也被丢；用户不知道 | 偶尔：一次给两位客户拍证件 | 值合理、处理不合理。丢弃时回一句「只处理最后一张」 | — |
| 中 | 盘点页票据 30 分钟，固定不续期 | erp inventory/line_mobile.py:28,53-58,75-83；www/stocktake.html:89-105（失败只显示错误，不重新换票） | ERP×LINE 盘点页 | 注释「够在货架间走一圈」 | D：30 分钟后每次保存都报「请从 LINE 打开或先登录」，不说是过期；正在录的那笔没记上 | 会：盘点常超过 30 分钟 | 不合理。每次请求滑动续期，或报错时用 LIFF id_token 自动重换 | DMS editor/browser_ticket.py:36 同样 30 分钟 |
| 中 | 排队超过 6 小时落失败 | erp intake.py:1089-1094（`expire_stale` → `_drop`，不发 LINE） | ERP×LINE、CC 对话收单 | 自定（首个提交 be5a4ba1a） | A：记录 FAILED、源文件删除，本人不知道 | 少见：识别队列长时间推迟 | 落失败时应该推一句「请重发」 | — |
| 中 | 待通知记录保留 2 天 | cowork/line/intake.py:27,117-122,129-135 | Cowork×LINE | 自定（37895fe7b） | A：识别超过 2 天才完成就不出卡、不提醒；网页能看到票 | 极少 | 可以延长，或识别完找不到记录时按原件反查 LINE 用户 | — |
| 中 | 每种转账一张凭证 | erp line_collection.py:938-977 | ERP×LINE 收款 | 自定 | A：连发两张时第二张删文件、不回话；或流程已过，被当成采购单据处理 / 提示先选类型 | 偶尔 | 应回「已收到第一张，其余忽略」或支持多张 | — |
| 低 | 绑定码 5 次错误锁 900 秒 | core line_binding.py:100-105 | 三产品×LINE 绑定 | 自定（5b7181ace） | D：锁定期间回「码无效」，正确的码也被拒 | 少见 | 锁定时改说「尝试过多，请 15 分钟后再试」 | — |
| 低 | 绑定码有效期：默认 30 分钟；ERP、Cowork 10 分钟；DMS 1–1440 可设 | core line_binding.py:32；erp integrations/binding.py:29；cowork line/binding.py:23；dms operators/roster.py:415-418 | 三产品 | 照旧线上口径 | B：过期回「码无效」 | 偶尔 | 口径不统一，可合并成一处 | 4 处 |
| 低 | 排队超过 180 秒作废 | core line_lane/lane.py:42,468-473 | 三产品×LINE | 自定（0c15ba3fe） | D：推「请稍后重试」，不说是哪一条 | 只在故障或积压时 | 推送里可带上消息类型 | — |
| 低 | ERP 每次回复放 4 张卡 +「还有 N 张【继续】」 | erp line_questions.py:267-305 | ERP×LINE | LINE 一次回复最多 5 条（硬约束），自定不推送 | C：要点 N/4 次（176 张要点 44 次）；不点又过 30 分钟就并入第一行（高） | 一份 70 页文件会碰到 | 可以接受，但要依赖修好第一行 | — |

**其余低级（一行一条）**
- core line.py:280 `_BATCH_LIMIT=5`：LINE 硬约束，flush 按 5 条分批（C）。line.py:718 `reply_sender` 只取前 5 条，line_ui/receipt.py:207,289 `settle` / `resume_owed` 也只取前 5 条，都是静默截断，现有调用方都不超过 5 条。
- core line.py:36 TIMEOUT 15 秒；:45 `CONNECT_RETRY_DELAYS=(0.5,1.5)`，只重试没发出去的请求；:66 令牌缓存 600 秒（LINE 令牌 15 分钟）；:551-552 loading 5–60 秒、步长 5（LINE 硬约束）；:626 三个点延迟 0.6 秒；:739 语言缓存 1 小时。
- 下载上限：core line.py:831 默认 20MB，ERP / Cowork 收单传 40MB（originals.rules:30）；收款凭证 line_collection.py:960 和 DMS out.download_content 用默认 20MB，凭证超限时回「Could not store」（D）。多处口径不一。
- 回复令牌：被拒（400/401/403）改推送；超时 / 5xx 也推送，极小概率重复一条（line.py:456-489，C，计费）。receipt.py:44 等 55 秒回兜底「录入中」，再记欠条，最多 7 天（:51，C）；WATCH 600 秒；READ_FALLBACK 90 秒（ERP line_questions.py:40、Cowork ask.py:35，两处）。
- 会话 TTL：core line_session.py:41-43（默认 30 分钟，订车三态 120 分钟）；ERP 收款 CARD_MINUTES 120（line_collection.py:43）；串行锁 60 秒（:49），等不到时 lane 记 failed 并请重试；ATTEMPT_LOCK 30 秒。
- 道（lane）：LEASE 90、THREADS 8、SWEEP_LIMIT 50/分钟、KEEP_DAYS 7、ALIVE 45/15、REPLIED 86400、中断每轮 20 条（lane.py:40-55,376）。纯内部。
- 快捷回复 12 个选项 + 取消 = 13（LINE 硬约束）：Cowork flow.py:39、items.py:28,45；ERP line_flow.py:41、line_items.py:32、line_collection.py:53。超出时改成打字搜索 +「找到 N 个，请多打几个字」（C）。同一规则写了 5 份。
- ERP line_collection.py:423,430,440：期间 / 账套 / 菜单只取前 12 个、无提示（A，一家公司同一天超过 12 本几乎不会）。
- 标签 20 字、altText 400、displayText 300、postback 300：LINE 硬约束（labels.py:9、menu_card.py:25，各处 `[:20]`）。
- 文本 `[:2000]`：Cowork save.py:52,128、ask.py:84,180,208；ERP line_cards.py:312。自定，比 LINE 的 5000 更严，原因文字基本不会超。
- 卡片 MAX_BYTES 28KB：明细递减并写「还有 N 项」（C；LINE 单个气泡 30KB 硬约束）。Cowork cards.py:22、ERP line_cards.py:33，两份。
- Cowork items.py:29 ANSWERS_MAX=15：卡上只列 15 条答过的（只影响显示，已记入账套）。ERP line_cards.py:403 原因行最多 3 项加「…」。ERP line_items.py:414 BATCH_ITEMS_MAX 200、line_questions.py:41 READ_KEPT 30，只用来少问几次。
- 搜索：关键词截到 60 字、回显截到 40 字；ERP line_flow.py:415 供应商 / 客户搜索上限 200、:447 最近用过的 10 个；Cowork flow.py:258 上次用过的从最近 20 条里找、:408 连接上限 100。
- ERP line_collection.py:1456-1473 未告知的收款结果：7 天、10 笔、4900 字。
- ERP inventory/line_mobile.py:127 进行中的盘点只列 20 份（超过 20 份会被截掉，极少）；:135,210 记录 10 / 5 条；:146 名称搜索 12 个；:206 仓库 200 个。
- DMS out.py:226 结果保留 24 小时，过期回「已过期」（B）；超过 5 条时回 4 条 +【查看更多】（C）。page_reply.py:25 保留 15 分钟。commands.py:23 菜单词容错长度 6。
- 富菜单：发布锁 900 秒（ERP line_menu.py:70、Cowork menu.py:66）；rich_menu.py:24-28 重试 (2,5,15)、限流 (40,60,90)、超时 20 秒；prune.py:106-107 每次删 35 / 90 套（LINE 每频道 1000 套、每小时 100 次是硬约束）。纯运维。
- tutorials.py:44-54：缓存 600 秒、好版本保留 86400 秒、失败后 60 秒不重读；13 个按钮上限在上传时校验（B）。
