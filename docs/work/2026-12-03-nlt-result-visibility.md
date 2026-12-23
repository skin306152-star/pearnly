# NLT 上线问题 #6 #7 #8：结果看得见（2026-12-03，窗口 12）

分支 `pearnly/nlt-result-visibility`，基线 origin/main 969ac4ca7。评估与主会话审定：共享笔记「窗口12-评估-NLT678-1203.md」（主会话 12-03 三点按建议）。

## 做了什么
- **#7 失败原因按码给四语**：收款（网页弹窗、LINE、导出）走 `express.pending.known_label`（同 ERP 单据的 `express.error.<码>`），认不出说「无法录入此收款」，不露 CC 原文；ERP 单据、Cowork 没有词条的「[码] 原文」说状态 / 「失败」。新闸 `scripts/check-express-error-copy.py`（进 Development checks）：CC 桌面版的错误码在 ERP 与 Cowork 都要有四语词条。
- **#6 兜底之后失败推送一次**：`pearnly_core.line_ui.receipt` 回了兜底「录入中」记欠条；结论落库没人在等时，产品判要推的（失败、结果不明、退回草稿）推送一次（带 LINE 去重键），成功不推。接 ERP 收款、ERP 单据 LINE 保存、Cowork LINE 卡片保存三个入口；点【查看结果】、进「收款」列过的销欠条。
- **#8 写入中可撤回**：共用写账件加 `cancel_requested`、`jobs.request_cancel`；收款加 `withdraw_requested`，Cowork 推送记录加 `withdraw_requested`。正在写时点撤回记「撤回中」：这一轮没写进去（要再排、或写前就拒）撤掉不再派，写成照实记成功，丢在电脑手里的不重发、转结果不明。

## 文案（新增，未改已有）
| 键 | 中 | 英 | 泰 | 日 |
|---|---|---|---|---|
| express.error.already_collected 等收款 5 个、express.error.NO_ACCOUNT_SELECTION | 照抄 Cowork 现有 `intake.error.<同码>` 四语 | | | |
| express.error.OPERATOR_ERROR / intake.error.OPERATOR_ERROR | 未能录入 Express | Could not enter this document in Express | บันทึกเอกสารนี้ลงใน Express ไม่สำเร็จ | この伝票を Express に入力できませんでした |
| Withdrawing（共用层） | 撤回中 | Withdrawing | กำลังถอนรายการ | 取り下げ中 |

## 表结构
`Pearnly CC Job.cancel_requested`（Data）、`ERP Collection.withdraw_requested`（Check）、`Cowork Push Record.withdraw_requested`（Check），随 DocType JSON 原生迁移，默认空 / 0，旧数据无感。

## 真机（交窗口 5 拼车）
1. testerp LINE 收款：让一笔必然失败（测试账套里把收款方式科目设成不可记账，或断开账套位置），等兜底「กำลังบันทึก」后看 LINE 收到推送「ไม่สำเร็จ · 原因（泰文）」；再进「收款」不重复列。成功的一笔不推送。
2. 网页「收款」点开失败那笔：原因是泰文 / 中文正式句，不是 CC 中文原文；导出同。
3. 测试机1 CC 桌面版写一笔收款时（Express 开着测试账套让它等 / 或长写入中）网页点撤回 → 显示「撤回中」→ 关掉 Express 后读回「已撤回」，Express 里没有这张 RE。
4. Cowork 录入页同样：推送写入中点撤回 → 「撤回中」→ 读回票回到没推。
5. ERP 单据 LINE 保存后兜底、之后失败 → 收到推送。

## 证据
- 本机全闸门 / 候选离线、GitHub 候选检查：见交付消息（6711eae81 起）；Development checks 只差产品地图要的真机记录。

### 真机（窗口5 接手 2，12-04，车 7251415bf 含 6711eae81 + 7f1dd2345；占表是脚本模拟，非真 Express 窗口）
- #1 通过：收款兜底「录入中」后把 TEST 里该发票余额改 0（模拟被人收清）→ 放开后 LINE 主动推送「失败 · 发票余额少于本次收款」+ 退回确认卡；再进「收款」不重复。
- #2 通过：网页弹窗原因「发票余额少于本次收款」（中文界面）；泰文界面、导出没测到。
- #3 部分通过：占表时网页撤回 → 直接「已取消」（任务还在等锁、写前就撤），放开后无 RE；真正写入中撤回造不出 → 「撤回中」那一步没测到。
- #4 通过：Cowork 占表时撤回 →「已撤回。」、回到没推、70EXP\TEST 无单。
- #5 通过：超量 NLT 销售票 SD-231279，不点【查看结果】，放开后 LINE 主动推送一次「失败 · Express 库存不足」+ 逐件。
- 成功不推 通过：收款 COL261204-2AA5 兜底后写成 RE0000059，没有推送。
- LINE 撤回：兜底后点【撤回】回「撤回中」，服务端随后已撤回，但 LINE 之后没有下文。3581499ea 修：点撤回遇撤回中先三个点等这一轮，回「已取消」或「成功 · RE 号」；等不到回「撤回中」，之后有了结论（已取消 / 成功 / 失败）推送一次。**这一条要按 3581499ea 再上真机看一次**。

真机记录 | erp.line.postback.erp_save | 2026-12-04 | 7f1dd2345 | 三星 ERP-TEST + 测试机1（脚本模拟占表） | 通过 | 超量 NLT 销售票保存→录入中兜底→不点查看结果→放开后 held 库存不足→LINE 主动推送一次「失败 · Express 库存不足」+逐件；收款兜底后成功（RE0000059）不推送
真机记录 | erp.line.postback.erp_cancel | 2026-12-04 | 7f1dd2345 | 三星 ERP-TEST + 测试机1（脚本模拟占表） | 通过 | 收款兜底「录入中」后点撤回→服务端撤回、放开后 TEST 无 RE；当时 LINE 只回「撤回中」无下文，3581499ea 已改为等这一轮回结论，待复测

## 12-04 真机 #5 发现的缺陷与按类排查
- 现象：兜底「录入中」之后单据失败，LINE 没有主动推送（窗口5 接手，车 9b83dac55）；Error Log、RQ 都没有 `resume_owed` 的痕迹。
- 根因：`line_receipt.owes` 用 `RedisWrapper.exists(make_key(…))`，Frappe 的 `exists` 自己再加一次站点前缀，永远查不到 → `wake` 从不排 `resume_owed`。修：直接读键（7f1dd2345）。离线替身改成同 Frappe 的行为，旧写法下 5 项失败。
- 按类排查（主会话 12-04）：Frappe 16 `RedisWrapper` 自己加前缀的方法有 exists / sadd / smembers / hset / hget / hgetall / lpush / set_value 等 30 个。全仓 AST 扫描找到另外 3 处：
  - `line_receipt.start` / `wake_topic` 的主题集合：sadd / smembers 两边都双前缀（能用），但 `expire` 落在单前缀键上，集合永不过期。改为 sadd / smembers 传未加前缀的名、expire 传完整键；测试断言过期落在集合本身。
  - `scripts/acceptance/site/cowork_line_save.py`：`hgetall(make_key(USAGE_HASH))` 读不到 `line._count` 写的用量（永远 0）；`exists(wait_key)` 永远假。改为 `execute_command("HGETALL", …)` 与 `get(...) is not None`。
- 闸门：`scripts/check-redis-prefix.py`（+ `tests/test_check_redis_prefix.py`）接进 Development checks：已 make_key 的键（含同函数里由它赋值的变量、经同模块函数参数转交的）交给上面这类方法就拦；`pearnly/guide-wait-reasons`（e3226038c）的 `_join` 会被拦，它变基到本分支后要改；确需的行尾写 `# redis-prefix: <原因>`。

## 12-04 真机 #8 补测（窗口5 接手 3，d6b407cba）
真机记录 | erp.line.postback.erp_cancel | 2026-12-04 | d6b407cba | 三星 LINE ERP-TEST（testerp 单独挂 d6b407cba）+ 测试机1 CC 1.12.27 | 没测到：55 秒「撤回中」这条（原写「部分通过」，通过的一半在下一行） | 步骤见下一行
真机记录 | erp.line.postback.erp_cancel | 2026-12-04 | d6b407cba | 三星 LINE ERP-TEST（testerp 单独挂 d6b407cba）+ 测试机1 CC 1.12.27 | 通过 | 只算「立即撤回」这条。收款录入 → Pearnly → 客户 2222222222222 → IV0000076 → 现金 117.70 → 确认卡 COL261204-C9F4 → 脚本占 69EXP\TEST 写表 → 点保存 → 兜底「录入中」带【查看结果】【撤回】→ 占表期间点撤回 → 4 秒内同一条回复「COL261204-C9F4 · 已取消」→ 放开占用后 Express 没多收款单、ERP Collection status=withdrawn

- 没测到的那条（CC 正在写到一半时撤回，等过 55 秒先回「撤回中」，这一轮落定后推送一次结论）：账套被占时 CC 不接手，凑不出「写到一半」。
  主会话 12-04 定：记没测到，由单测覆盖——`tests/test_erp_collection_line.py` 的
  `test_withdraw_while_it_is_being_written_says_withdrawing`（电脑已领走正在写：先三个点等这一轮结论，撤掉后用点撤回那次的令牌回「已取消」，不推送）、
  `test_withdrawn_after_the_withdrawing_reply_is_pushed_once`（模拟慢写入：领走后等过兜底回「撤回中」，之后撤成只推送一次「已取消」）、
  `test_written_after_the_withdrawing_reply_is_pushed_once`（同上，撤不及写成了只推送一次「成功 · RE 号」）。
