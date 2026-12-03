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
（检查结果、SHA 见交付消息；真机结果窗口 5 交回后补在这里。）

## 12-04 真机 #5 发现的缺陷与按类排查
- 现象：兜底「录入中」之后单据失败，LINE 没有主动推送（窗口5 接手，车 9b83dac55）；Error Log、RQ 都没有 `resume_owed` 的痕迹。
- 根因：`line_receipt.owes` 用 `RedisWrapper.exists(make_key(…))`，Frappe 的 `exists` 自己再加一次站点前缀，永远查不到 → `wake` 从不排 `resume_owed`。修：直接读键（7f1dd2345）。离线替身改成同 Frappe 的行为，旧写法下 5 项失败。
- 按类排查（主会话 12-04）：Frappe 16 `RedisWrapper` 自己加前缀的方法有 exists / sadd / smembers / hset / hget / hgetall / lpush / set_value 等 30 个。全仓 AST 扫描找到另外 3 处：
  - `line_receipt.start` / `wake_topic` 的主题集合：sadd / smembers 两边都双前缀（能用），但 `expire` 落在单前缀键上，集合永不过期。改为 sadd / smembers 传未加前缀的名、expire 传完整键；测试断言过期落在集合本身。
  - `scripts/acceptance/site/cowork_line_save.py`：`hgetall(make_key(USAGE_HASH))` 读不到 `line._count` 写的用量（永远 0）；`exists(wait_key)` 永远假。改为 `execute_command("HGETALL", …)` 与 `get(...) is not None`。
- 闸门：`scripts/check-redis-prefix.py`（+ `tests/test_check_redis_prefix.py`）接进 Development checks：已 make_key 的键（含同函数里由它赋值的变量、经同模块函数参数转交的）交给上面这类方法就拦；`pearnly/guide-wait-reasons`（e3226038c）的 `_join` 会被拦，它变基到本分支后要改；确需的行尾写 `# redis-prefix: <原因>`。
