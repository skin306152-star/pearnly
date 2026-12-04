# 照写全路径集成（Express 开着窗口也照写，2026-12-04）

用户 12-03 晚定：CC 直写本地 / 云端 Express 的全部路径都要「Express 开着窗口也照写」，本批一起上，不能比旧写法慢、不能降质量。
做法：A 层「记录式写入」（`companion/src/companion/shared_write.py`）+ 各类单据改走记录器，整体一次进 main。

## 组成（集成分支 `pearnly/write-while-open-integration`，按这个顺序摘）

| 段 | 来源 | 内容 |
|---|---|---|
| A | `pearnly/write-while-open-core` | 记录器 / `commit`（写前探独占 → APPLY → 读回不符按撤销日志撤回 → 写后借贷核对）、`W.recording` 上下文 + `W.pending`、Delete、机器闸、通用回归框架；含分支二与收款提速 |
| W5 | `pearnly/shared-write-masters-*` | 主档与附属（product_master / master_create / dbf_detail / dbf_remarks / 代录建主档） |
| W1 | `pearnly/shared-write-purchase-*` | 进货 RR / HP；dbf_writer 共用旧件（备份 / 拷回 / 整表重建）删除 |
| W4 | `pearnly/shared-write-stock-*` | 库存单 OU / JU / TK、调拨 RL、作废 |
| W3 | `pearnly/shared-write-refund-*` | 退货日汇总 SR（含跨年复制客户档） |
| W2 | `pearnly/shared-write-sales-*` | 销货 IV / HS、收银日汇总凭证、库存结存 |
| 收尾 | 集成窗口 | worker 不再写前探共享占用（`busy_tables` 删）、不再批末重建主档索引（`IndexBatch` 删，领取恒报空 `index_pending`）；机器闸零容忍（无基线）；`glbal_mark.mark`、`cdx_reindex.reindex` 删；架构文档「直写 Express 一律走记录式写入」一节；共用件登记补 shared_write / account_lock / dbf_remarks |
| 分支一 | `pearnly/nlt-write-timeout`（并入，不单独进 main） | 保留：同一张单连续第 20 次「等账套」转人工（`ACCOUNT_BUSY_TOO_LONG`），直写期间旁路刷新存活时标（上限 30 分钟）；删掉：「重建索引超时不当占用」（照写后不再重建索引） |

## 独占检测保留

`commit` 写前探 `account_lock.exclusive_tables`：Express 重算 / 期末 / 重建索引 / PACK 独占打开 → `W.Busy` → 「等账套」，一个字节不动；
同一张单连续第 20 次转人工。Express 单据窗口共享打开照写。

## A 层 12-04 修的缺陷

- 开发执行器 Swap 写字符栏没右对齐（W4 报，STTRN.NXTSEQ）；撤回改为写回写前整行原字节。
- 真 runner 把「空数字值」写成 0：追加时 None 数字栏不进清单；runner 比对后改 / 撤回时数字栏值为空按字节写空格
  （作废 GLJNLIT.AMOUNT、跨年复制客户档的空 TAXRAT）。runner 重编：1,274,377 字节、sha256 前缀 `c1616562d59b36ae`。

## 验证

- companion 全量单测、本机闸门（与 Development checks 同名）：结果见交付说明（绑定 SHA）。
- 测试机2 真 runner 插件回归（`scripts/express-shared-write-regression.py --type <类型>`，四项：新旧逐字节、索引 = 整表重建、强制读回撤回、CALSTA），
  账套：3 本（TEST / TEST 备份 / NLTTEST 副本）、真 Express CDX 4 本（69EXP\TEST、TEST2、NLTTEST、70EXP\test，带 FOR .NOT.DELETED()）、100 套 T 账套副本。
- 分支一真机（测试机1，12-04 01:07，窗口5 接手 2）：脚本模拟占 69EXP\TEST，第 20 次转人工 `ACCOUNT_BUSY_TOO_LONG`，没有写出 RE；
  原因正式句因 ERP 车没有该分支服务端词条未验（本集成已带词条）。
- 两台同时存（测试机1 + 测试机2）、Express 重算期间写：见交付说明。

## 外层超时改法（A 层接手 4，12-04，74b5efffc，runner a2fa80a2）

- companion：APPLY / UNDO 到 60 秒不再结束 runner（结束可能落在写页面中途），记「结果待定」等它自己结束，结果照常按输出与读回定
  （`shared_write._run_runner`，`Applied.late`）。
- runner：一次 APPLY 里所有等锁（探表头 / 索引、等行锁、整批试锁、表头写回）累计最多 30 秒（`WaitMs()`），额度用完每把锁只试一次、
  拿不到回「撞上」撤回、稍后重写；撤回另给 30 秒，保证撤得完。最坏情况 runner 约 60 多秒自己结束。
- 单测：test_shared_write 26 过（超时不结束、超时后按输出定结果 / 撞上 / 没输出照日志撤、runner 等锁上限静态核），companion 全量 2819 过。
- 真机（测试机1 锁、测试机2 写 69EXP\TEST，Express 开着）：
  - L1 锁 GLJNLIT 表头 45 秒：第一次 10 秒探锁失败 → `header or index busy GLJNLIT`、撤回；放锁后重写成 RR690115-121。
  - L2 runner 在追加与改已有行之间停 70 秒（只供实测的 PEARNLY_RUNNER_PAUSE_MS）：60 秒记「结果待定」、未结束 runner，
    runner 过时限 15.3 秒自己结束，读回一致写成 RR690115-122（额度已用完时改已有行一次试锁即成）。
  - 之后 TEST 逐表「增量索引 = 整表重建」0 处不一致（vL12）。

## 共用件连带回归（A 层接手 4，12-04 13:05–13:22，CC 测试包 74b5efffc = companion-build 47277076323，runner a2fa80a2）

环境：testerp / testcowork 挂集成工作树源码（服务端与 74b5efffc 相同）；测试机1 skin3 装上述测试包（companion.exe 65BEB83F…）。
测试机1 CC 原来只报办公室服务器 70EXP 两本（testerp 没有对应公司），为实测临时加两个只选一本的位置：69EXP\TEST 只给 ERP（testerp
CO-140489 บริษัท Pearnly，只连这一本）、C:\PearnlyExpress\70EXP\T9NIEXCP 只给 Cowork；用完还原（备份 companion-before-A4.json）。
建单用 `scripts/smoke/express_flow.py` 的同法脚本（只认 69EXP\TEST）与收银 / 作废 / 调拨小脚本（测试用，不进仓库）。

### cc-dbf-write（9 个）

| 入口 | 结果 | 证据 |
|---|---|---|
| `cc.desktop.write` | 通过 | ERP 推 PUR-2026-231362 → HP691204-008（69EXP\TEST，读回 ok）；Cowork 推 SMOKE-1796365260 → HP691204-001（C:\PearnlyExpress\70EXP\T9NIEXCP，读回 ok） |
| `erp.cc.write` | 通过 | 采购 PUR-2026-231362 → HP691204-008；销售 SD-231364 → HS0000090，均读回 ok |
| `erp.cc.stock-entry` | 通过 | 入库 STE-2026-231370 → PI0000004；出库 STE-2026-231372 → OU0000003（物料 PN00047；默认第一个物料 11-04-02-00 不是库存品，按设计停在 STOCK_ITEM_NOT_FOUND） |
| `erp.cc.stock-void` | 通过 | 出库 STE-2026-231374 → OU0000004 写成，作废后原生作废件 success、单据 voided |
| `erp.cc.stock-transfer` | 通过 | 调拨 01→02 STE-2026-231377 → RL0000003 写成，作废 success、voided |
| `erp.cc.pos-day` | 通过 | 12-02 两张小票（现金 + PromptPay）→ PDS-2026-231392 → HS691202-001 读回 ok；第一次停在收款科目选择（choice_needed:receipt，按弹窗接口答一次后记住），另一张 PDS-2026-231387 重发 → HS691202-002 读回 ok |
| `erp.cc.pos-refund` | 通过 | 12-03 退 SALE-2026-231388 的一件 → PDS-2026-231395 → SR691203-001 写成 |
| `cowork.cc.channel` | 通过（部分） | 推送回执、心跳、账套上报（只报所选一本）见上；文件夹录入、心跳版本提示没测到（本分支未改这两处） |
| `cc.desktop.operator` | 通过（离线 + 建主档回归） | companion 全量 2819 过；`express-operator-masters-regression.py --runner` 测试机1 C 盘 T9[A-G]* 9 本全过（脚本已跟上 prepare 去掉 before_create，0c7251b71）；Express 界面代录实机没测到（本分支未改代录录入，只改建主档写法，已由回归覆盖） |
| `cc.desktop.places`（只改到调用方） | 通过 | 位置选一本账套：ERP 只报 69EXP\TEST、Cowork 只报 T9NIEXCP，各自只领本成员的单 |

收银：CO-140489 的收银与收银台 TERM-231216 平时关着，脚本里临时打开、跑完还原（pos_enabled=0、is_active=0 已回读）。

### express-rules（21 个）

本分支对 `express_rules` 只在 `push/common.py` 加一个回执净化键（`express_unbalanced`，8 行）；窗口4 express-unbalanced-notice
改同一段且是超集（`express_unbalanced` + `express_no_lines`）。主会话定窗口4 先进，本分支变基后以 main 为准、此处零改动，
届时 express-rules 不再命中。能测的已测：`cowork.express.push` 通过（上）、`erp.cc.write` 通过（上）、`erp.page.collections` 自动冒烟通过（1.9 秒）。
其余 18 个（Cowork 公司 / 连接 / 识别记录 / CC 对话推送 / 排障 / LINE 按行追问 / MR.ERP 推送、ERP 按行入库 / 收款 CC / 行仓 / MR.ERP 主档 /
识别、代录页与开始卡）没测到：原因同上（只命中一处净化键，变基后零改动，按窗口4 的清单测）。

## 撞号修复（A层接手5，12-04 晚）

现象：碰撞统计 C1/C2（17:10–17:50，69EXP\TEST）CC 销货 SWI2C1000 → IV0000133、SWI2C1001 → IV0000141，与 Express 同时段存的两张同号。
对时间线（录单器日志 oC2 + 驱动 runs）：Express 存 IV0000133 约 17:39:22，CC 那次写入 17:39:30–35；CC 的号是动手前取的（ISRUN 133），
Express 的行在 ARTRN 里在前；CC 对 ISRUN:25:DOCNUM 的比对后改却通过了——说明 Express 推进计数器晚于它追加并填号，比对计数器拦不住。
代码里不存在跨尝试沿用预留号：每次重写都重新取号；漏洞在「取号之后、写成之前别人新存的同号单」没人核（commit 的读回起点是动手时的行数，
不是取号时的行数）。

改法（按主会话原则：每一次尝试在最终持锁段复核、取到的号只作提示）：

- 新操作 `U|表|取号时行数|字段=号`（`shared_write.Unique`）：`docno.next_number` / `counter_number` 在记录期间取到号就记一条（收款自己拼清单，
  `dbf_receipt._ops` 显式加）。runner 在⓪预检与②最终持锁段（计数器那一行已锁住）核「取号之后别人新追加的行（不含本批的）里这一栏
  等于本单号（含软删）或还是空白（别人正在存：Express 先追加空白行再填号）」，有就 conflict= 撤回、稍后重写，重写时重新取号。
- 写完读回再核一次（`shared_write.check_unique`）：兜住 Express 查重在我们写之前、追加与填号在我们放锁之后那一种；尾部有空白行等 1 秒再看、
  最多 3 次。撞上抛 `NumberTaken`（Conflict 子类）→ 撤回、等账套；撤不干净转 `ApplyError(undone=False)`。
- 覆盖（单测探针逐条核过）：销货 IV/HS 计数器号与日期序号、进货 RR/HP、收款 RE、退货 SR、POS 凭证号 JV、库存单 OU/PI/JU/TK、调拨 RL。
  不核：票面号直接当单号的（用户 2026-09-30 定照写不查重）、凭证号就是单号的（单号已核）。
- 单测：`tests/test_docno_unique.py`（取号登记、取号后写前被占→⓪不写且重写换号、写后才出现→读回撤回且重写换号、空白行等、别的号不挡、
  读回等空白行填号）、`test_dbf_receipt.py` 收款同类一条。

### 撞在单号上本机立即重试（主会话 12-04 晚定，本批做；锁内定号排下一批）

- 现象：自动补齐连录（Express 每半分钟存一张同簿 IV）CC 在 ISRUN 第 25 行反复撞上，按「撤回 → 回服务端歇 30 秒 → 重派」一张最多 10 轮约 5 分钟。
- 改：`worker._quick_retry`——写路回「等账套」且原因是单号计数器（`ISRUN:n:DOCNUM`）或单号被占（`:DOCNUM/VOUCHER taken|pending`）时，
  持着本机写者锁 PEARNLY.LCK 随机歇 1–3 秒、重新计划再写，最多 3 次；撞上时一个字节没留（撤不干净的不是「等账套」，不重试）；等待时
  不持任何 Express 也用的锁。被独占、行 / 索引 / 表头一直被占照旧回服务端；任一栏比对后改撞上（结存 / 批次链 / 主档空栏 / 作废原单那一栏，12-05 主会话定）同样本机立即重新计划。科目余额未标格只取最后一次尝试的。
- 单测：`test_express_open_no_touch.py` 撞号五种原因各重试成功、3 次后回服务端、别的原因不重试、只回最后一次的未标格。
- 锁内定号评估（排下一批）：单号写进 ARTRN/STCRD/ISVAT/GLJNL/GLJNLIT/ARTRNRM/ARRCPIT/ARRCPCQ 多表多栏、POS 一笔连号多张凭证，要么持
  ISRUN 行锁跨整个追加（跨网 3–5 秒，Express 抢该行锁失败的行为未实测），要么锁内二次改写已进索引的键（锁窗口变长）；估 8–10 小时，
  先实测「Express 抢 ISRUN 行锁失败时的行为」再定。

### 12-04 晚实测与 code-review（A层接手5）

- 撞号定向实验（测试机2 Express + 只读探针）：Express 不是开单定号，是录第一行明细时锁住计数器那一行、读当前值、推进，0.5 秒内把带号单头写进 ARTRN；抢不到计数器行锁时弹框排队等（不跳过、不丢）。Express 取号只认计数器、不查单据表，所以由 CC 在持锁段核计数器与「取号后新追加的行」并让号。
- 碰撞复跑 D1（1a418677f）/ D2（f98ce5093，含自动补齐）：两轮各 CC 112 张全写成，撞号 0（上一轮 2），结存无偏差；D1 一张由 CC 撤回让号（IV0000264，软删留痕），无同号未删单。写成耗时中位约 20 秒（上一轮 58.5），一张最多 4–6 轮（上一轮 9）。D1 Express 自己丢的一行（IV0000230）用最终头补上，与同内容 IV0000231 三表各栏一致；两轮后索引 = 整表重建 0 差。D2 中 Express 没丢行，「碰撞中补写不引发新丢失」未直接测到。
- 自动补齐拣入（13a1acc23 的 6 个提交）；第 5 条写后核对不再把刚补平的凭证报不平（039a195e1）；第 6 条排队落盘、启动 / 下次照写续排（f98ce5093）。
- code-review medium（合包相对 main）11 条，修 10 条（1–9、11）：启动恢复接到正式入口 run_forever、撤回出错报未撤干净、恢复前核行、提交标记、没撤干净保留日志、撤回改索引先探锁不死等、首建 STLOC / GLBAL 多栏键防重、等锁额度按累计等锁时间、写成后步骤不影响结果、LASRCV 取较晚；runner 重编 4a3e0100。第 10 条与原有问题 A（写成后记本地日志前崩溃会重派写第二张）排下一批，见已知问题。
- 试变基到 origin/main 4ebec552c：3 处机械冲突，全闸门 314、候选离线 118 组过（pearnly/wwo-rebase-trial 4599bbbd5）。
- 待测（最终头 d036eceb7）：8 点真机、全类型回归（small 已开跑、b62）、最终 runner 碰撞复跑、五类真丢重测、68NLTB 锁内 I/O 与索引 = 重建、9 入口实测；之后正式变基、code-review、合入。

### 12-04 夜–12-05 A层接手6 / 7（最终头 pearnly/wwo-rebase-trial）

- 提交（在试变基头之上）：f67d4c2c9 启动恢复 min_age=0 不看年龄；0355eda3d 不满 60 秒的遗留等满再撤、撤干净先打 undone 标记；
  cc694c714 + cfea416a7 runner 打开表前「立即失败」探 CDX 锁（Harbour USE 会不限时等索引头读锁，Procmon 实测 50 / 75 秒），等不到回
  index busy，runner 153e637148d3121d；af299ec0b 比对后改撞上纳入本机立即重新计划，代录建主档同一重试；00b9a5619 撞上 / 读回不符且已撤干净
  也按写前起点排一轮 Express 丢行补齐（shared_write.commit、收款两处）；3f4fbf3a0 连着并进来的补齐从第一次排起最多推 120 秒（code-review）；
  ac9313f32 随单新建的库存品收入按科目组记（item_group_accounts 合并记录器待追加的 STMAS / ISACC；b62 sales_new 4 本）；59554ce91 索引查询
  有值没命中退回整表读（前导空格码「 00139」索引查不到，b62 T8MRR 盘点 / 调整结存与仓行记错），发号查重、补齐查漏除外。
- 真机：8 点（新 runner 整轮）全过；small 32/32；68NLTB 锁内读 −58%、总 I/O −33%、索引 = 重建；碰撞 D3 / D4 / D5 / D6 撞号 0、核对 0 问题，
  D5 碰撞中补齐当场补上两张，D6（00b9a5619，同 D3 强度）最长写成 167 / 127 秒（D3 810 / 147）、MREMBAL 回服务端 1 次（D3 27 次）。
- 五类真丢（59554ce91，测试机2 Express 存单 + 测试机1 持锁，69EXP\TEST）：锁 GLJNL 表头 → HS0000181 丢单头，补齐判出补上；锁 ISVAT.CDX →
  HS0000183 丢税行补上；长锁 GLJNLIT.CDX（脉冲 60 秒）→ IV0000577 丢分录补上；三张与同内容标准单 HS0000182 / HS0000184 / IV0000576 三表逐栏一致。
  整段锁 GLJNLIT.CDX 60 秒（RR0000627）与短脉冲（IV0000576）两轮 Express 没丢行，补齐判定无丢、未动账。
- b62 新旧不同两处（sales_new 4 本、T8MRR 盘点 / 调整）判为新写法缺陷、已修（上两条提交），测试机2 用 59554ce91 复跑这 4 条全过（逐字节同旧写法、
  索引 = 重建、撤回、待重算标记）；其余失败是数据条件（ITEM_GROUP_ACCOUNT_MISSING、5110-00 不可记账），新旧一致。
- 检查（59554ce91）：本机全闸门 317（00b9a5619）+ companion 全量 2945 过；候选离线 118 组 LANE EXIT 0；分支 Development / Companion / 候选 / Flows 全绿。
- 同类核对：比对后改的栏（ISRUN.DOCNUM、STMAS 结存 / 批次链、STLOC 仓链、STMAS 补空栏、作废原单各栏、唯一键）全部走本机重新计划；
  直写各路与代录建主档同一个 _quick_retry；runner 写路径打开表只有 OpenTable 一处。按码读主档合并本单待追加行：对方档、单位、商品主档、
  收入科目组（本次补）；读回在落盘后读不涉及。按码 / 单号走索引的读法全部经 cdx_lookup 默认「没命中整表读」，查不到是常态的两类除外。
- 已知问题（下一批）：崩溃恢复核行只核追加行；撤回时「关表落盘」等锁仍走 Harbour 不限时；原有问题 A（写成后记本地日志前崩溃重写一张）；
  前导空格码的 STCRD 明细写成去空格的码（新旧相同）。

### 共用件连带回归 cc-dbf-write 9 个入口（A层接手7，12-05 03:1x–04:0x，CC 测试包 59554ce91 = companion-build 47412079509，exe 845295D7）

环境：testerp / testcowork 挂本工作树源码（testenv live，不带 LOCAL_SPA：本批前端只动智能体页 desktop.ts，与这 9 个入口无关）；测试机1 skin3 装上述测试包，
位置与配置不改（ERP、Cowork 两档本来都连 办公室服务器 70EXP\TEST，在允许写的测试账套内）。脚本同 `scripts/smoke/express_flow.py`、
`cowork_express_flow.py` 与收银 / 作废 / 调拨小脚本，副本只放行 70EXP\TEST（不进仓库）。测完测试机1 装回 74b5efffc（exe 65BEB83F、配置哈希与备份一致、
testerp 账套表 2 行），收银开关、收银台、公司接上时间脚本结束还原并回读。

| 入口 | 结果 | 证据 |
|---|---|---|
| `cc.desktop.write` | 通过 | ERP 推 PUR-2026-232919 → HP691205-010；Cowork 推 SMOKE-1796415288 → HP691205-011，均 CC 读回 ok |
| `erp.cc.write` | 通过 | 采购 PUR-2026-232919 → HP691205-010；销售 SD-232921 → HS0000056，读回 ok |
| `erp.cc.stock-entry` | 通过 | 入库 STE-2026-232923 → PI0000002；出库 STE-2026-232925 → OU0000002 |
| `erp.cc.stock-void` | 通过 | 出库 STE-2026-232927 → OU0000003 写成，作废 voided、原生作废件 success |
| `erp.cc.stock-transfer` | 通过 | 调拨 01→02 STE-2026-232930 → RL0000004 写成，作废 voided |
| `erp.cc.pos-day` | 通过 | 两张小票（现金 + PromptPay）→ PDS-2026-232944 → HS691202-001 读回 ok；PromptPay 收款科目按弹窗接口答一次（11-01-01-00，公司记住） |
| `erp.cc.pos-refund` | 通过 | 次日退一件 → PDS-2026-232947 → SR691203-001 写成 |
| `cowork.cc.channel` | 通过（部分） | 推送回执、读回见上；文件夹录入、心跳版本提示没测到（本批未改这两处） |
| `cc.desktop.operator` | 通过（离线 + 建主档回归） | companion 全量 2945 过；测试机2 新头 small 回归 operator_masters 3/3（及其余 15 类全过）；Express 界面代录实机没测到（本批只改建主档的撞上重试，回归覆盖） |

