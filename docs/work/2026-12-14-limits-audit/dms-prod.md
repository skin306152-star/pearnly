# 限制核查附录：dms-prod（子代理原始结果）

只读核查，2026-12-14，基线 a70570e4a。高、中两级已在总表 [2026-12-14-limits-audit.md](../2026-12-14-limits-audit.md) 复核去重；本附录低级条目为子代理初判，未逐条复核。

## 高
1. `snapshots/store.py:32` 客户快照上限 24MB 压缩前算，最大租户 最大的 DMS 租户 9 月实测已 22MB（约 1.6 万客户就会超）。超了夜间重读失败、只留旧数据，白天增量写也被吞掉，LINE 端不知道。
2. `pearnly_core/billing_www.py:189-191` 「导出全量明细」每张表最多取 5000 行，超出直接丢、没有任何提示；按 44 本账套 × 300 张/月，几个月就会超过（这个文件不在原定范围，属于计费导出，顺带列入）。

## 中
3. `snapshots/store.py:33` 每个业务员 7 天内最多 32 组不同的查询条件，登记的条件不会自动释放。满了就拒绝，提示只说「稍后重试」，实际最长要等 7 天。
4. `query/snapshot_sync.py:25-31` 销售列表或排行超过 4000 行，整次查询失败，提示「请稍后再试」，不会自动重试，手动重试也必然再失败。
5. `scripts/production/activate-product.sh:58` 部署时停 worker 只给 660 秒，Cowork 对账任务默认 1800 秒、ERP 主档同步 3900 秒，会被中途强杀。Cowork 有接着续做的机制，ERP 主档要请对应模块核实。
6. 上传上限 40MB（各层一致，nginx 是 41m）：按 11-10 实测 50 页 27.7MB 推算，70 页约 39MB，正好卡边。超了会明确拦下并说明原因。

---

| 严重 | 值 | 文件:行 | 影响入口 | 依据 | 超出行为(A/B/C/D+说明) | 真实会碰到? | 判断与建议 | 多处重复 |
|---|---|---|---|---|---|---|---|---|
| 高 | MAX_BYTES=24MB（压缩前） | apps/pearnly_dms/pearnly_dms/snapshots/store.py:32（检查在 :154、:173） | DMS×LINE 查重/建档/订车选客户、编辑页、凌晨 3:00/4:30 全量重读、白天增量同步 | 注释：最大的 DMS 租户 15,135 客户 = 22MB，从 8MB 提到 24MB；commit 663e3a3fe「let a large customer group finish in one pass」 | A：整组重读写检查点时抛 ERR_DMS_SNAPSHOT_INCOMPLETE，不在自动重试列表里，只保留上一代；`verified_customer` 每写一位客户都把整份 payload 重新序列化，超限后被 `snapshot_writeback.customer` 静默吞掉（只记一条 warning），新客户/改动进不了缓存；业务员不知道，管理端只看到错误码 | 会。每客户约 1.3–1.5KB，约 1.6–1.8 万客户触顶，最大的 DMS 租户 9 月已占 92% | 值不合理，而且和同链路其它上限不一致：max_customers=30000、TOTAL_SECONDS 够约 2.9 万、内存注释写「约 4 万前够用」。建议改按压缩后大小限制，或拆开存（按客户分片）；超限要告警租户管理员 | max_customers 30000（snapshot_reader.py:58）、compose 内存注释，三处各写一套 |
| 高 | export 每表 limit=5000 | apps/pearnly_core/pearnly_core/billing_www.py:189-191（billing_api.py:223 也把 limit 封顶在 5000） | ERP/Cowork/DMS 网页「订阅与计费→记录明细→导出」 | commit f6f954f68 首次引入；没有注释说明理由 | A：扣费、充值、识别三张表各只取最新 5000 行，xlsx 里没有任何「已截断」提示，文档字符串还写着「导出全量明细」 | 会。事务所 44 本账套 × 300 张/月，按「全部」区间导出几个月就会超过 | 不合理。超过同步阈值（1000 行）的本来就排后台，建议后台分页 offset 读完；最少也要在文件里写明截断 | 页面列表 limit ≤5000（billing_www.py:131）同一个数 |
| 中 | MAX_REQUESTS=32 / REQUEST_TTL=7 天 | apps/pearnly_dms/pearnly_dms/snapshots/store.py:33-34、:520-521 | DMS×LINE 菜单 5「查询」（按单号/客户/车型等搜索、排行） | commit 58ea02a58；没有注释说明理由 | D：每组不同的「字段 + 状态 + 搜索词」或排行日期区间算一个 dataset，request_json 从不清除，7 天内第 33 组新条件被拒，提示「已登记的查询条件过多，请稍后重试」，「稍后」最长是 7 天 | 会。活跃业务员每天搜 5 个不同客户名，一周就满 | 值合理但处理不合理：改成满了淘汰最旧的一组，或者查完就释放；提示写清楚什么时候恢复 | — |
| 中 | PAGE_SIZE 200 × MAX_PAGES 20 = 4000 行；MAX_TOP_ROWS 4000；MAX_SCAN_SECONDS 240；MAX_READS 600；32MB | apps/pearnly_dms/pearnly_dms/query/snapshot_sync.py:25-31、:122、:170 | DMS×LINE 菜单 5 查询（records / top） | 模块文档：「Bounds … fail the entire dataset」；commit 58ea02a58 | D：超出就整组失败（不截断），manual 的重试列表不含 INCOMPLETE；推送「本次读取失败，请稍后再试」，可再试必然一样 | 可能。状态选「全部」且不带搜索词时，经理账号多年累计的订单可能超过 4000 | 「宁失败不截断」是对的，但提示要说「结果太多，请加条件缩小范围」；不要叫人稍后再试 | — |
| 中 | docker stop -t 660 | scripts/production/activate-product.sh:58 | 每次部署：Cowork long（对账）、ERP erp_masters（主档同步）、DMS dms_sync/long | commit 5b7181ace 按 DMS 的 600 秒任务定的；之后把 cowork-long-worker、erp-masters-worker 也加进来，宽限没跟着改 | 超过 660 秒的任务被 SIGKILL。Cowork 对账有 `resume_if_abandoned` 续做（C）；ERP 主档 3900 秒（configure-erp-runtime.py:19）需对应模块核实有没有续做和告知；DMS 都 ≤600 秒或分步可续（C） | 会。对账最长约 25 分钟，账套 1GB+ 的主档同步可达一小时 | 值与任务时长不匹配。建议部署前等 long/erp_masters 队列空，或按队列分别给宽限 | compose.yml:361 注释的「25 分钟」、configure-erp-runtime 的 3900 |
| 中 | UPLOAD_MAX_BYTES=40MB；请求体 41MB；gunicorn --timeout=120；租户 nginx proxy_read_timeout 120s | apps/pearnly_core/pearnly_core/originals/rules.py:30-31；infrastructure/production/provision-agent.py:231/244/258；infrastructure/production/compose.yml:200 等；deploy-readback.sh:93-116 核对 | ERP/Cowork 网页上传、CC 附件、代录资料区（DMS 编辑页扫描图同受 41m 限制） | 注释：11-10 压测 50 页 27.7MB；硬上限是原件服务 60MB JSON（文件约 44MB）；tests/test_upload_limits.py 守着各层一致 | B：超限回 upload.tooLarge 并写明 40MB；各层一致，不会在半路 413 | 卡边。70 页按 0.55MB/页约 39MB；扫描更密或 300dpi 彩扫会超 | 值可接受、处理清楚。建议提示里加「可拆成两份」；若要放宽只能到约 44MB（原件服务上限） | 前端 JS、CC 契约、开户脚本各写一份（有测试核对） |
| 低 | ATTEMPT_TIMEOUT_MS 30/60/90 秒、MAX_ATTEMPTS 3、BACKGROUND 90 秒、熔断冷却 60/300/900/1800 秒 | apps/pearnly_dms/pearnly_dms/config/pacing.py:48-80 | DMS×LINE 全部写读动作、后台同步 | 详细注释（对方建连接 6–16 秒） | B：带重试按钮，第三次失败说「联系管理员」 | 会 | 合理 | — |
| 低 | long 队列 timeout=600；WORKER_GRACE 660 | apps/pearnly_dms/pearnly_dms/line/out.py:214；booking/recovery.py:35、:95、:283；intake/customer_attempt.py:28；booking/delivery.py:316 | DMS×LINE 订车、建档/改档、回执 | 注释 | C：任务被杀后由 recovery 只读核对，核不到则转 Review 并告知 | 少见 | 合理 | 600 写在 5 处 |
| 低 | FOREGROUND_LOCK_WAIT 180 秒；READ_LOCK 10 秒；READ_DEFER 30 秒 | apps/pearnly_dms/pearnly_dms/adapter/session.py:41-47 | DMS×LINE 共用账号排队 | 注释 | B：ERR_DMS_BUSY 带重试 | 多人共用一个账号时会碰到 | 合理 | — |
| 低 | 后台快照每步 timeout=420，MAX_RETRIES 5，BUSY_ATTEMPTS 3；TOTAL_SECONDS 7200 | snapshots/manual.py:26、:156；client/catalogue_reader.py:27；scripts/production/configure-dms-runtime.py:17 | 凌晨全量、绑定时首读 | 注释（客户组 50–85 分钟） | C：分步续读；超总时长整代失败保留旧代 | 约 2.9 万客户以上才会碰到 | 合理（先撞上的是 MAX_BYTES） | — |
| 低 | 增量同步 PULL 6 秒/90 请求、MAX_NEW_PAGES 4、PENDING_MAX 10/1800 秒；白天窗口 6–22 点 | adapter/change_sync.py:71-97；adapter/live_sync.py:38-43 | 白天客户/车型增量 | 详细注释、ADR-013/014 | C：积压就登记整组重读 | — | 合理 | — |
| 低 | 主档翻页 200×20，超出返回 None | client/client_ops.py:51、:457-480 | 订车选顾问/车型 | 注释「半份名册比取不到更危险」 | B：fail closed | 否 | 合理 | — |
| 低 | 同名客户搜索 limit=10（模糊） | client/client_intake.py:531 | DMS×LINE 建档撞同名 | — | D：同名客户排在前 10 条之外时列不出可认领的人，但照样拒收 | 少见 | 可改成精确搜索或翻页 | — |
| 低 | 身份证号搜索满 10 行就报错 | client/client_intake.py:183 | 建档查重 | 注释 | B | 否 | 合理 | — |
| 低 | 库存报表 MAX_IMAGES 3 × 60 行；MAX_URL 900；LINK 24 小时 | query/stock_render.py:23-27；query/stock_files.py:20-22 | DMS×LINE 库存停放报表 | LINE 5 条消息/1000 字限制 | D/C：超出部分最后一张图标「还有 N 行」，PDF/Excel 完整 | 否（约 50 行） | 合理 | — |
| 低 | 赠品卡 CARD_LIMIT 15 | booking/car_freebies.py:22；booking/conversation/qa_cards.py:443/459 | 订车卡 | 注释 | D：显示「另有 N 项」，合计按全部算 | 否 | 合理 | — |
| 低 | 快捷按钮 13/11 分页、标签 [:20]、MAX_CHOICES 13 | qa_cards.py:128-134；intake/ask_missing.py:34、:93、:113 | DMS×LINE | LINE 13 按钮/20 字外部限制 | C：分页；称谓只列 13 个，可打字补 | — | 合理 | 多处 |
| 低 | review_fix 输入截断 [:200] | booking/conversation/review_fix.py:44、:184 | 订车核对编辑页 | — | A：超 200 字静默截断后写回 DMS | 极少 | 改成报错提示 | — |
| 低 | 登记名 ≤120 字 | booking/conversation/booking_qa.py:60、:324 | 订车问答 | — | D：重问但不说原因 | 极少 | 补一句原因 | — |
| 低 | MAX_AMOUNT 99,999,999 | booking/conversation/qa_util.py:15 | 订车金额 | — | B | 否 | 合理 | — |
| 低 | 回执 23 小时窗口、REPAIR_LIMIT 6、扫描每 5 分钟 50 条 | booking/delivery.py:35-41、:315；booking/recovery.py:37-39 | 订车回执/附件补传 | LINE 重试键 24 小时 | C/B：超时转 Review 并告知 | 少见 | 合理 | — |
| 低 | 回读 30×2 页、60 个候选、3 次 | booking/booking_submit.py:64-65；booking/booking_readback.py:42-46 | 订车核对 | 注释 | C：核不到转 recovery | 否 | 合理 | — |
| 低 | 取号 25 次、列表 100×100 | client/docno.py:36-38 | 订车单号 | — | B | 否 | 合理 | — |
| 低 | 列表 page_length ≤2500 | query/records.py:65；operators/roster.py:181 | DMS 网页 | — | B，有翻页 | — | 合理 | — |
| 低 | 转账凭证 10MB | apps/pearnly_core/pearnly_core/payments/proof.py:8 | 计费充值 | — | B：有明确提示 | 否 | 合理 | — |
| 低 | 批量删除记录 ≤2500 | payments/history.py:15 | 计费记录删除 | — | D：「Invalid value」 | 很少 | 提示写清上限 | — |
| 低 | 控制面钱包流水 20 条、充值 20/10 条 | apps/pearnly_control/pearnly_control/billing.py:473；billing_api.py:178、:204 | 计费首页 | — | 首页摘要，完整的在记录页（有翻页） | — | 合理 | — |
| 低 | 拆租户时查共用登录 limit=50 | pearnly_control/teardown.py:328 | 拆除租户 | — | A：同一登录挂超过 50 张发号单时可能误判成「没人用」 | 极少 | 改 count 或 limit 0 | — |
| 低 | LIFF LIMIT 30、Keycloak/LINE 超时 15–20 秒、provision-runner 2400 秒 | pearnly_control/onboarding/line_liff.py:34-36；pearnly_core/keycloak_admin.py:27；scripts/production/provision-runner.py:41 | 开户 | LINE 外部限制 | B | 否 | 合理 | — |
| 低 | test_credentials 同步真登录（受 gunicorn 120 秒限制） | connections/api.py:88 | 旧客户端 | 连接页已改走后台（connections/background.py JOB_TIMEOUT 600） | B/超时 502 | 否，页面已不用 | 可下线 | — |

只列名、不展开（内部细节）：push_log 截断 20000/2000、各处错误信息 [:300]/[:200]、scan 清理每次 200 个/7 天、stock_files 每次清理 500、session_cache 600/180/900 秒、masters_cache 12 小时、parallel_reads 8 线程/30 秒、editor ticket 30 分钟、scan 1 小时、retry 按钮 30 分钟、核心定时任务（导出 1 小时过期、LINE 事件/电脑日志 7 天）、auth/fatcc 的 nginx 1m。

范围外未深挖：识别任务 `pearnly_core/execution/work.py:24` 的 JOB_TIMEOUT 600 属于识别执行模块。
