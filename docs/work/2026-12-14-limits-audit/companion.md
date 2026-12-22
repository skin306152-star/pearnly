# 限制核查附录：companion（子代理原始结果）

只读核查，2026-12-14，基线 a70570e4a。高、中两级已在总表 [2026-12-14-limits-audit.md](../2026-12-14-limits-audit.md) 复核去重；本附录低级条目为子代理初判，未逐条复核。

**高**
1. `master_create.py:49,126-145,804,882`：新建对方档时地址超 130 字节（50/50/30）把尾部悄悄截掉，邮编常被丢；`ZIPCOD` 栏从来不写。
2. `purchase_adapter.py:43-60`：进项票号超 15 字节时先去分隔符、再丢开头，悄悄改短，网页与回执都不提示（Express 硬约束，服务端 `pushed.py` 另有一份同样的）。

**中**
3. `master_refresh.py:245` + `account_probe.py:424`：某台服务器不在或读一份超 15 秒时，这个数据根报空。完整快照会整份替换，该根下的账套从这台电脑的名单里消失，要等下次重扫。
4. `catalog_probe.py:33`：库存卡只扫开头 10 万行（最老的）。1GB+ 账套「在用的仓」按旧数据算，新启用的仓可能不触发选仓，默认写主仓。
5. `catalog_probe.py:32`：商品/客户/供应商目录超 2 万条直接截掉，网页下拉悄悄不全。
6. `stock_lookup.py:35-46`：品名按栏宽截后比对，两个长名只在栏宽之后不同时并成同一个商品档。
7. `account_probe.py:435`：科目表只报前 3000 个可记账科目，超出的不进下拉，也不提示。
8. `mrerp_operator/draft.py:151,159-160`：MR.ERP 代录的参考号截 20、单号截 18、行说明截 200，悄悄截掉；没有注释说明依据。
9. `express_read.py` + `request_contract.py`（租约 900 秒）：读账整表复制 11 张表（1GB+）。CC 不续租、不查本机剩余空间，大账套加慢网会超时或失败（与在修的重读间隔是同一条链路）。
10. `worker.py:48`：账套被 Express 独占，连等 20 次（约 10 分钟）就转人工，月底大账套重算可能超过，批量单会一起转人工。
11. `folder_fetch.py:32`：对话里取文件夹文件单份上限 40MB，70 页扫描 PDF 可能超，回 `too_large`。
12. `folder_fetch.py:33-35,95-133`：列文件 5 万项或 10 秒就停，「新的在前」只在看过的那部分里排，最新的文件可能不在里面（有「不全」标记，但排序说法不准）。

---

# companion 模块：写死的限制核查

范围：`companion/src/companion/`（相对路径都以此为根）。服务端文件写 `apps/...`。

| 严重 | 值 | 文件:行 | 影响入口 | 依据 | 超出行为(A/B/C/D+说明) | 真实会碰到? | 判断与建议 | 多处重复 |
|---|---|---|---|---|---|---|---|---|
| 高 | 地址三栏 50/50/30 字节（合计 130），按词断行 | master_create.py:49,126-145,804(APMAS),882(ARMAS) | Cowork/ERP 推送、CC 对话/引导写入：凡新建供应商/客户 | 注释称逐栏对真 DATAT gold；Express 栏宽是外部硬约束；随 f1b7ff392 迁入 | A：超出部分（常是府名与邮编）悄悄截掉；按空格断行还会浪费栏位；`ZIPCOD` 不写（express_masters.py:119 读时却拼它） | 会：新户多，泰文全地址 80–150 字常见 | 值合理，处理不合理：先把 5 位邮编拆进 ZIPCOD，再分三栏；截了要在回执 meta 里带「地址被截」 | 地址三栏只此一处 |
| 高 | 进项票号 REFNUM 15 字节：去 `- / . 空格` 后丢开头 | purchase_adapter.py:43,46-60,332；express_operator/draft.py:169-171 | 进项推送（直写与 Express 代录）；所有入口 | Express REFNUM C(15) 硬约束；f0a05ba25（10-09，会计手录也这样缩） | A：悄悄改短，网页与回执都不说写成了什么；开头的簿别前缀可能被丢 | 会（实测 16 位的 G0012-69-0045871） | 值与做法合理，只差告知：回执带写入值、网页显示；销项照旧拦下（dbf_sales，B） | 服务端 apps/pearnly_cowork/.../push/express/pushed.py:27-30 一份同样的；erp_portal stock_entry.py:367,431 `[:15]` 直接截 |
| 中 | 数据根整台服务器跳过：一份账套读超 15 秒（`SLOW_ACCOUNT_SECONDS`），或这台在退避期 | scan_pace.py:39；account_probe.py:424-426；master_refresh.py:243-246；projection_refresh.py:125-134 | 心跳账套名单 → 派活可达、网页「添加公司」 | 54aeaa581（10-18 增量扫描） | A：这个根报 `[]` 并算进完整快照；只有全部为空才沿用上一份，所以一台服务器断开时它下面的账套从名单里消失，直到问通后重扫 | 多数据根且分在不同主机时会（文件服务器晚上关机、无线抖动） | 处理不合理：跳过的根应像 partial 一样沿用上次的行（`merge_partial`），不要报空 | — |
| 中 | 库存卡扫描只读开头 100,000 行 | catalog_probe.py:33,192-231 | 记账指纹（永续/非库存推断）、「在用的仓」→ 网页是否让人选仓 | 注释写「超大账套扫够即止（防拖垮心跳）」 | A：读的是开头（最老）10 万行；新启用的仓不算在用，云端不问就写主仓；比例也按老数据算 | 1GB+ 账套必超；后果要看仓用法有没有变 | 改读尾部（最近）10 万行，或按日期窗口读 | — |
| 中 | 目录每类 20,000 条 | catalog_probe.py:32,85,117,150 | 心跳目录（所选账套每 30 分钟）、按账套读目录 → 网页与 CC 选对方/商品、catalog_resolver | 自定，随 f1b7ff392 迁入 | A：按物理顺序取前 2 万，其余悄悄不报（写入时建档查重读全表，不会重复建） | 大零售/配件账套可能 | 标 truncated 或改分页上报 | — |
| 中 | 品名按 STKDES 实际栏宽截后比对 | stock_lookup.py:35-46；product_master.py:488,590,917 | 推送建商品档、卖库存找档 | 栏宽是外部硬约束，按账套实读；注释称「复用既有档是唯一合理解」 | A：两个只在栏宽之后才不同的长名并成同一档，库存混在一起 | 少见（型号写在名尾的长品名） | 值合理；建议撞上时转人工确认，不要静默复用 | — |
| 中 | 科目表 3000 个（只算可记账、启用的） | account_probe.py:435,480 | 心跳科目表 → 科目映射下拉；express_masters facts.accounts | 自定 | A：悄悄截掉，后面的科目网页选不到 | 少见 | 放宽或标 truncated | 同一函数被 express_masters 复用 |
| 中 | MR.ERP 草稿：ref_no[:20]、docnum[:18]、desc[:200]、date[:10] | mrerp_operator/draft.py:151,159-160 | MR.ERP 代录 | 无注释、无文档；22379e59d | A：悄悄截掉；存后核对用的也是截过的值，必然通过 | 少见 | 查清 MR.ERP 页面真实 maxlength；超长改成 B（转人工说明） | — |
| 中 | 读账（express_read）：整表复制 11 张表、`READS`=3、`COPY_WAITS` (3,10,20)、租约 900 秒（服务端给） | express_read.py:59-72,227-262,554-588；request_contract.py:13-18；request_worker.py:221-246 | CC 对话读账、总账/税报、「推送后改过」差异 | d06f0e90c；12-11 改为只补抄变了的表 | B/D：CC 不续租、不查 %TEMP% 剩余空间（1GB+ 副本）；超时由服务端判，磁盘满报通用 failed | 1GB+ 账套加无线/慢 SMB 时可能 | 加续租或进度心跳、复制前查空间、失败码细分；**重读间隔与读回空卡住已在修** | `JOURNAL_LINES_MAX`、`MAX_BYTES` 见低档 |
| 中 | 等账套连续 20 次（约 10+ 分钟）就转人工（`ACCOUNT_BUSY_TOO_LONG`），计数 30 分钟作废，只存内存 | worker.py:44-49,179-191 | 所有直写推送 | 7399be778（12-04） | B：转人工带原因；CC 重启从头数 | 月底大账套重算/重建索引可能超 10 分钟，同一本整批单转人工 | 值偏短：按账套规模放宽，或改成「等账套」不转人工、只提示 | 服务端 ack_rules.EXPRESS_OPEN_REST_SECONDS 30 秒配合 |
| 中 | 对话取文件单份 40MB | folder_fetch.py:32,183-196；request_contract.py:14 | CC 对话从授权文件夹取文件 | 注释称同对话附件上限 | B：回 too_large | 70 页扫描 PDF 可能超 | 大文件走分块或直传 | 服务端对话附件上限同值 |
| 中 | 列文件：5000 条、50,000 项、10 秒、12 层 | folder_fetch.py:33-36,95-133 | CC 对话列文件夹 | 32e23dcc9 | D：有 truncated 标记，但「新的在前」只在扫到的那部分里排；扫描按字母序，越界的新文件看不到 | 年份多的大共享根目录（如 S:\客户\…）会 | 先按目录修改时间优先走，或说明「不全时不保证最新」 | — |
| 低 | 盯账套最多 50 本 | ledger_watch.py:39,198 | 账本即时同步 | 注释：服务端心跳也只收这么多 | A：第 51 本起不盯，由服务端 10 分钟/每小时兜底 | 42–44 本，余量小 | 先留意；增长后要一起调 | 服务端 ledger_sync/contracts.py:40 MAX_BOOKS=50（cc_desktop/contracts.py:34 另有 2000） |
| 低 | 新对方档 名称 60 / 名称前缀 15 / 税号 15；ISVAT DESCRP 60、GLJNL DESCRP 50、STKDES 50、STCRD REFNUM 15、USERID 8、REMARK 50 | master_create.py:45-47,802-810,880-887；dbf_writer.py:643,648,658；dbf_sales.py:734,739,747；pos_journal.py:39-40；dbf_schema.py:906,957,972,1163；dbf_refund.py:712,742；dbf_transfer.py:286 | 全部写入 | 栏宽，注释称对真 DATAT | A：说明类栏按栏宽截（与 Express 手录一致）；REMARK 超长是 B（dbf_remarks.py:29,87-92） | 长公司名偶有 | 都等于栏宽，不是我们自定更短，合理 | — |
| 低 | 键栏写前校验：REFNUM/SUPCOD/TAXID/ACCNUM 15/10/15/15，销项 YOUREF/REFNUM 取 15，CUSCOD 10，DOCNUM 12 | dbf_writer.py:86-106；dbf_sales.py:96-115,170 | 直写推送 | 栏宽，注释写明「写前拒，绝不截断」 | B | 销项票号超 15 会拦 | 合理 | — |
| 低 | 兜底：照写层任何 C 栏按实际栏宽截 | shared_write.py:262-271,1058,1083 | 全部写入 | 栏宽 | A（兜底，正常走不到） | 极少 | 建议超宽时记一行告警 | — |
| 低 | 收款单最多 300 张发票、20 种付款方式 | dbf_receipt.py:139-140,259-290 | 收款 RE | 自定 | B | 少 | 两边值不一致，应统一 | 服务端 erp_portal collection/contracts.py:39 MAX_INVOICES=50 |
| 低 | 代录指令每次领 20 条，注释称「多的下一拍再领」 | queue_client.py:32,238 | 代录对话里的「继续/停止」 | 注释 | 注释不准：服务端取后即清，多的会丢；但服务端已封顶 20、只留最近 20 条，实际不会超 | 否 | 改注释 | 服务端 queue_contracts.py:38、operator_controls.py:33 |
| 低 | 按需结果交回重试 3 次，之后放弃（只记日志） | request_worker.py:53,277-281 | 所有按需请求 | 注释 | A：结果丢弃，靠服务端租约到期 | 断网时 | 可接受 | — |
| 低 | 按需请求租约（服务端给）：ar_open 180 秒、masters/history 900 秒、doc_check 120 秒等；不续租 | request_contract.py:16-18 | 收款快照、ERP 主档镜像、科目建议 | 与服务端逐值同 | B/D：慢就超时 | ar_open 整份复制 ARTRN，大账套加慢网可能超 | 需实测；统一加续租 | 服务端 cc_desktop/wire/request_contracts.py |
| 低 | 读账：200,000 行分录、结果 50MB、点名单号 2000 个/每个 20 字 | express_read.py:69-71,105-110,465-466；request_contract.py:13-15 | CC 读账 | 自定 | B：too_large / params_invalid | 否 | 合理 | 服务端 readback/contracts.py:33,93 有 `[:DOCNUMS_MAX]` 静默截 |
| 低 | 科目建议：供应商 5000 家、每家 5 个科目、since ≤ 400 天、posting 留 120 秒 | account_history.py:59-66,179,189 | 推送科目建议 | 注释 | A：按单数取前，少用的掉；只是建议 | 否 | 合理 | — |
| 低 | 目录选项：部门 500、仓库 200、存货科目组 20 | catalog_probe.py:34,157,234,418；express_masters.py:52,225 | 网页下拉 | 注释 | A | 否 | 合理 | 20 写了两处 |
| 低 | 按账套读目录超时 300 秒 | projection_refresh.py:14,165-167,245 | 网页「重新读取」某本账套 | 注释 | B：ERR_MASTER_REFRESH_TIMEOUT | 1GB+ 账套整读 APTRN/ARTRN 加慢网时可能 | 观察 | — |
| 低 | 代录（Express）：锁框 120 秒×3、画面/存档 60 秒、开公司 90 秒、人在操作等 60 秒、AI Haiku 8 轮 + Opus 14 轮、每张接手 3 次、max_tokens 2000/8000、单轮 180 秒 | express_operator/engine.py:33-47；session.py:32；presence.py:35-36；helper.py:22,235,269；operator_ai.py:12 | 代录 | 注释都有实测依据 | B：need_human，附原因 | 大账套开公司偶可能超 90 秒 | 合理 | — |
| 低 | 写锁：本机等 30 秒、runner 60 秒（+30+60 放弃）、行锁 10 秒、撞号重试 3 次（1–3 秒） | account_write_lock.py:31-34；shared_write.py:54-60；write_retry.py:18-19 | 直写 | 注释（实测） | B/C：回「等账套」、不烧重试次数 | 是，已兜底 | 合理 | — |
| 低 | 已写任务记最近 1000 个 | task_journal.py:26,62 | 回执丢失后的防重写 | 注释 | A：极端情况下重复写 | 很少（要回执丢失，且重发晚于 1000 张之后） | 可以按时间保留 | — |
| 低 | 文件夹：下拉 3 层/2000 个、名称合计 20,000、根目录 200（旧服务端 20）、稳定 120 秒×3 轮 | folder_plan.py:48-55,404-407；folder_worker.py:59-62 | 文件夹与定时 | 与服务端同值 | A（下拉选不到深层，但扫描本身不限深）/ B（roots_full） | 否 | 合理；上传大小与类型由服务端判，CC 记 rejected、文件不变就不再传 | 服务端 folder_intake/contracts.py |
| 低 | 自动更新：下载失败 10 分钟后重试；装不上 24 小时起翻倍、最多 7 天 | auto_update.py:31-35 | CC 桌面版更新 | 注释 | B（update_block 上报） | 偶发 | 合理 | — |

内部细节（不展开）：
- 发号文件 740 天 / 4000 / 2000（超出会整表重播）：docno.py:61-64
- 补齐：SETTLE 30 秒、历史 5000 张/6 万行、CERTIFY 20、RETRIES 3、落盘 30 天（按设计不提示人）：express_repair.py:48-57,912
- 不平核对回看 2000/300/20000：shared_write.py:1324-1429
- 读预算与内存上限：dbf_schema.py:43-44,283-305
- 发现数据根 60 秒/2 万目录、深扫 20 秒：express_machine.py:135-136、express_locate.py:41-48
- 网卡与主机名：device_facts.py:34-35
- 窗口与托盘：window_link.py、window_main.py、gui_tray.py:116-123、visibility_watch.py、render_safety.py
- 通知：toast.py:26-27、folder_worker.py:70、tomo_bridge.py:195-205
- 日志与记录保留：log_bundle.py、folder_store.py:33,211
- cloud_link 隧道/会话/凭据各上限：tunnel_protocol.py:42-50、cloud_package.py:46、link_store.py:44
- pack_backup.py 的 DISK_MARGIN 没有调用方（死代码）
