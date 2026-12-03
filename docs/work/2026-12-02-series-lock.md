# 取号等锁：长事务分段提交 + 建单入口等锁重来（施工记录）

- 评估（已审定）：`pearnly/series-lock-assessment` dd4b31ced 的 `docs/work/2026-12-02-series-lock-评估.md`（第 15、16 节）；证据 `~/pearnly-devtools/handoff-1202/调拨失败-生产只读.txt`。
- 分支 `pearnly/series-lock`，基线 origin/main = 587b7b06b。只做第一步（分段提交 / 预留号段）+ 三层交互闭环 + 防复发闸门；不做「30 个 DocType 分计数器」。

## 复现与前后对比（本机实验栈 pearnly-lock-erp，线上镜像 328ff208 + 本分支实时源码）

脚本 `scripts/regression/series_lock_stress.py`（只在实验栈跑，跑前跑后删自建的两家 LAB 公司）：一家新公司首次主档同步（或一张 1000 行调整单），
同时 10 个人在另一家公司轮流建入库 / 出库 / 调拨 / 调整 / 销售 / 采购 / 新建物料（各自一行结存，人与人只共用编号计数器）。
「进行中」= 与同步 / 大单那段有重叠的建单。结果 JSON 在 `~/pearnly-devtools/handoff-1202/series-lock-runs2/`。

| 档 | 修前：同步 / 大单 | 修前：进行中建单 p95 / 最长 / 1205 | 修后：同步 / 大单 | 修后：进行中建单 p95 / 最长 / 1205 |
|---|---|---|---|---|
| 2000 件 × 20 新仓（对齐 CO-198854） | 10.2 秒 | 8.30 / 8.34 秒 / 0 | 11.4 秒 | 0.84 / 2.22 秒 / 0 |
| 15000 件 × 20 新仓（本机打出 1205 的规模） | 168 秒 | 1.75 / 99.9 秒 / **25** | 109 秒 | 0.86 / 4.94 秒 / **0** |
| 1000 行调整单一次过账 | 9.7 秒 | 6.94 / 7.30 秒 / 0 | 9.9 秒 | 7.11 / 7.47 秒 / 0 |

- 本机写一笔约 4 毫秒，生产 1753 笔就超过 50 秒（约 30 毫秒以上一笔）：等待 = 持锁时长，所以本机要到 15000 件才打出 1205；分段按时间封顶（0.5 秒）就是为了生产慢机也只拿锁一小段。
- 修后最长的几秒在销售 / 采购：两者本来就有全站一把「提交锁」（`erp-sales-post` / `erp-purchase-post`）串行，加上分段的 0.5 秒。
- **单张大单**（第三行）第一步不管（一张单一个事务不拆）：别的类型建单仍等约 7 秒（同为共用计数器）。要不要做第二步（按前缀分计数器）由主会话定。
- 顺带看到的存量问题（不在本任务）：多人同时新建物料偶尔撞 `code_key` 唯一（自动编码 `P-0000xx` 并发撞号，`products.service._allocate_code`），修前修后都有。

### 第二轮（主会话 12-02：第二步不做；单张大单先预留号段；物料编码撞号纳入本任务）

修后数字（`~/pearnly-devtools/handoff-1202/series-lock-runs3/`）：

| 档 | 修前 | 修后 |
|---|---|---|
| 1000 行调整单过账期间，别的类型建单 | 入库 / 出库 / 调拨 / 采购 / 新建物料 p95 约 7 秒 | 入库 0.07、出库 0.08、调拨 0.09、采购 0.14、新建物料 0.04、销售 0.35 秒 |
| 同上，**同为调整单** | 约 7 秒 | 约 7.8 秒（不变，见下） |
| 10 人同时只新建物料 / 客户 30 秒 | 物料 1375 次里 **405 次撞号失败**（`code_key` 唯一） | 1377 次 **0 撞号**，p95 0.04 秒 |
| 2000 件首次同步期间（回归） | — | p95 0.80 秒，最长 3.7 秒（销售），0 个 1205 |

- 大单剩下的等待：同为调整单（单号 IA…）等的是**按类型的单据号**（`numbering.allocate`，`ERP Doc Sequence` 里这一类全站一行，`FOR UPDATE` 到本单提交）。
  这是同类单据号连续发号的正常互斥；要消除只能把单据号也放到独立连接上取——大单失败时 IA 单号会跳号。由主会话定。
- 销售 / 采购各有一把全站提交锁（`erp-sales-post` / `erp-purchase-post`，`blocking_timeout` 20 秒）本来就串行：修后最长 2–5 秒的来源，不在本批改。
- 物料编码按类核过：只有物料是「取已有最大号 +1」自动发号（客户、供应商、仓库的编码不是系统发的；单据号走 `numbering` 本来就加锁）。

改动：
- `express/bulk.reserve_aside` / `hold` / `take` / `release`：在**独立短连接**上预留并提交（不碰调用方事务；本事务已拿着计数器时 2 秒等不到就回 None，照旧逐条取号）。
  `inventory/documents`：一张单 20 笔流水起（`RESERVE_FROM`），新建并过账时在插入单据之前预留单号与流水号，草稿过账时在过账开头预留流水号；`stock.apply_movement` 先领预留的号。用剩的留空号。
- `express/bulk.counter_aside`：自用计数器（`tabSeries` 里 `pearnly-product-code` 一行）独立短连接加一并提交，第一次从已有最大号接上；`products.service._allocate_code` 用它发号（只读预览 `take=False` 不占号）。
  十线程实测：先 `insert ignore` 再加锁读会让两个会话互等排他锁成死锁（退回旧算法、仍撞号），改成先加锁读、没有这一行才插，并在冲突时重试——200 个号 200 个不同。

### 主会话第三轮定（12-02）

- **同类单据号保持现状**：对外单据号（IR / IS / TF / IA / 采购 / 销售…，`numbering.allocate`）在本单事务里连续发、不预留、不跳号；
  同类大单并发时等几秒可以接受。预留号段**只用于内部编号**（库存单 / 流水的文档名，留空号可接受）：`express.bulk.RESERVABLE` 只认这两种，
  代码注释写明；断言 `tests/test_series_lock_boundaries.py`（调用方只预留文档名 / 流水名、`allocate` 仍在本单事务里加锁连续发且不另提交）。
- **物料编码计数器第一次用时从已有最大号接上**：含手工录过的更大编码；别的格式的旧编码（`P00012`、`PRD-9`、`P-12`）不算号也撞不上（新号只有 `P-` 加六位一种形状，
  发出前仍核没被占用）。离线断言同上；真实站点核对 `scripts/regression/product_code_counter_check.py`（删计数器行模拟已有租户第一次用：
  第一次发号 = 手工最大号 + 1，十线程 200 个全不同、没撞已有、预览不占号）——实验栈通过。
- 线上已有租户的只读核实方法（由主会话排，连生产不在本窗口）：每个 ERP 站点
  `select count(*), max(cast(substring(code, 3) as unsigned)) from `tabERP Product` where code regexp '^P-[0-9]+$'`（第一次发号 = 这个最大值 + 1）、
  `select current from tabSeries where name = 'pearnly-product-code'`（应没有这一行）、
  `select code from `tabERP Product` where code like 'P-%' and code not regexp '^P-[0-9]+$'`（怪形状编码，确认不是 `P-` 加六位数字）。

## 改动（第一步 + 闸门 + 入口第一层）

1. 共用 `pearnly_core/transaction/segments.py`：长事务分段提交（满条数或拿锁满 0.5 秒先到为准，提交后可重新拿锁）。
2. 主档同步 `express/masters.py`：`_written`（主档、仓库）与 `_stock`（库存对齐，每段 ≤200 笔）经它分段；MR.ERP 同一个 `apply`。可重入：按编码认领、按「目标 − 当前结存」算差。
3. 盘点上传导入 `inventory/count.apply_import`：每段提交后重新锁住这份盘点；行按幂等锚覆盖，中途失败再传一次补齐。
4. 期初批量 `inventory/opening_batch._submit(segmented=True)`（只网页批量；建商品顺手放的期初、旧报表接口照旧一个事务）：每段提交后重新锁住剩下的物料、开新保存点；中途失败重新预览，已放的显示为已有（跳过），再交只放剩下的。
5. `express/bulk.reserve` 认带年份的 `XXX-{YYYY}-{#####}`（库存流水 / 库存单 / 序列号）。
6. 共用 `transaction/conflicts`：`busy=True` 认 1205——本次调用锁等待 8 秒、整笔回滚重来最多 3 次（封顶约 25 秒）、结束复原；不带的照旧不重来。
7. 入口第一层：网页采购 / 销售 / 收款（`_fresh`）、收款 LINE / CC（`collection.service._retried`）、网页库存单。
8. 网页库存单：打开时生成幂等键 `web:<号>`（弹窗与整页），服务端按 `dedupe_key` 加锁读查重；建单与挂附件同一事务、只提交一次；整页防连点。收款网页新建查重改加锁读。
9. 防复发 `scripts/check-series-lock.py` + `scripts/series-lock-baseline.json`（15 处、13 个文件，只许减少），接进 Development checks；`inventory/stock.py` 三处一张单的明细标 `series-ok`。

## 同步做到一半的可见状态（结论）

- 分段后同步途中结存逐段对齐；公司页沿用 `express_sync_state`「落库中」，不加文案。
- 落库中照常能开单：开单按当时结存核，对齐写的是调整流水；同一物料 × 仓的结存行锁保证不串，最多等一段（≤0.5 秒 + 一笔）。
- 同步中途失败：已对齐的段留着，下一次同步只补剩下的（按「目标 − 当前结存」算差，天然可重入）。断言：压测脚本修后每次都把 15000 件全部对齐（`heavy.counts.stock`），建单无 1205。

## ④ CC 引导卡（已做；与 D 的 cc-menu-one-rule 核过不重叠）

- `transaction/conflicts.is_busy`：1205，或 `busy` 重来用尽后回的「请稍后重试」。
- `assistant/guide/run.confirm` / `_confirm_documents`：撞上这一种不记 FAILED——回到确定前的状态、**留着这次的同意键**（再点「确定」用同一个键交，库存单 `dedupe_key` 同一个，只出一张），回 `outcome: busy` 与现成「请稍后重试」。
- `inventory/stock_guide.confirm`：等锁超时原样抛给引导（不当成哪一步填错退回）。
- 前端 `guide-run-card.tsx`：回来是 busy 就把那句放进卡上现成的失败提示条；复核卡照旧、「确定」照旧可点。

## ⑤⑥ 续做（12-03，窗口 11；变基到 origin/main 8cc7980d0，列车已在 main）

照已审定评估第 15.3 节，先做不依赖 E（`pearnly/ledger-book-on-document`）的部分：

- ⑤ LINE 卡片：ERP `integrations/handlers._save_card` 包 `conflicts.retried(busy=True)`（第一层：等锁 8 秒、整笔重来 ≤3 次）；
  用尽 / 回滚失败回 `line_cards.busy`：「失败 · 请稍后重试」+ 快捷回复同一个按钮（保存 / 取消，postback 与卡片同一个，请求号
  `line-intake:<记录>` 防重，只出一张）。Cowork `line/save._save`：1205、冲突用尽回 `_busy`（同形状，`cowork_save` / `cowork_cancel`）。
  Cowork 不建 ERP 单、推送有自己的写者锁重来，不另包第一层（评估「按类一起改」只到回话）。文案全是现成词条（Failed、Please try again later、Save、Cancel），`check-copy` 新增 0。
- ⑥ Cowork 自动推（`push/automation/sweep.run`）：一张撞 1205 / 冲突不记 failed，判定清回空（`auto_checked_at` 空，`_later`），下一轮照常再判再推；
  推送记录已提交到票上的不清；别的意外照旧记 failed。
- ⑥ CC 对话直写（`express/cc_tools._push_one`）：交直写撞 1205 / 冲突整笔回滚后，还停在排队中 / 停下、没有件、账本是 Express 的单标回
  「排队中、还没交进队列」（`push.requeue`，锁内按现值），对话里照「录入中」（queued），每分钟巡检（`push._polled`）自己再交；
  「再写一次」等别的状态照实回「请稍后重试」。注意：巡检交单不带对话上下文，账套按单上记的（E 的单上记账套合入后才完整）。
- 测试：`tests/test_series_lock_entries.py`（新，接进 Development checks 同一步）、`test_cowork_da_tiers`（自动推 1205 行为）、
  `test_erp_cc_chat_push`（直写 1205 → queued / 再写一次 → 请稍后重试）。

## ⑥ 补齐（12-03 晚，E `ledger-book-on-document` 已在 main da7dd74d7；本分支变基到它）

- 变基冲突两处：CC 引导卡 `guide-run-card.tsx`（main 新加「刚点过」标记 `acted`，本分支的等锁分支照它也清掉标记）；
  `shared-parts.toml` 事务件的 `not_entries`（两边各加了几项，取并集）。
- 每分钟巡检 `express/push.poll`：逐单接住等锁超时（1205）与冲突——只回滚这一张、单子停在原处，下一分钟再交；这一轮照常往下走
  （代录叫醒 `tasks.wake_waiting`、MR.ERP 巡检照跑）。每张之前先提交前面记下的「为什么还没写」。别的错误照旧抛。
- 代录交单 `express/operator.submit` / `_submit_intake`：建单取号或交单撞等锁 / 冲突 → 这一张回「等电脑」（`WAITING_FOR_CC`），
  任务照排着，每分钟巡检叫醒任务再交（`tasks.settle` → `_resubmit`）；不再整批报错、连累同批后面几张。
  877-879 的中间态：Express 的项 `_remember` 在交单前已提交（记在公司名下，再交时不用再答）；收单记录这条，开始前卡片答的行选择、
  付款现在在建单前先提交（叫醒再交不带答案，原来一起回滚会丢）；连带：建单被业务校验拒（如缺供应商）时这些答案也留在记录上，下次交单沿用（code-review 记）。仍有的边角：收单记录还没建成单时答的 Express 项（`rest`）只能记在
  建成的单上，这一张撞等锁时这几项不保留，再交时停在要人选、照现有原因请人答一次。
- 测试：`tests/test_erp_express_direct.py`（巡检里一张 1205 不停整轮、单子停在原处、别的错误照抛）、
  `express/test_operator_intake.py`（建单 / 交单 1205 → 等电脑、答案先落库）。

### ⑥ 补齐后回归压测（12-03 22:17–22:21，本机实验栈 pearnly-lock-erp，线上镜像 eeaa9170 + 本分支 54b78a874 实时源码；结果 `~/pearnly-devtools/handoff-1202/series-lock-runs4/`）

| 档 | 本次 | 第二轮修后（对照） |
|---|---|---|
| 2000 件 × 20 新仓首次同步期间别人建单 | 同步 10.5 秒；进行中 203 次 p95 0.75 秒、最长 2.46 秒（销售），0 个 1205 / 0 错误 | p95 0.80 秒，最长 3.7 秒，0 个 1205 |
| 1000 行调整单过账期间 | 入库 / 出库 / 调拨 p95 0.05 秒、采购 0.35、销售 0.34；同为调整单 7.5 秒（按类型单据号，已知、不做） | 0.07–0.35 秒；同为调整单约 7.8 秒 |
| 10 人同时只新建物料 / 客户 30 秒 | 1369 次 0 撞号，p95 0.04 秒 | 1377 次 0 撞号 |

- 基线段（大活开始前 5 秒、10 人同时起步）的 6 / 14 次 1213 死锁：修前修后每一轮都有（7–15 次），是压测脚本起步时的存量现象，不是本次改动带来的；进行中段 0 错误。
- 收尾：`maclab.sh reset erp --yes`，容器 / 卷 / 网络回读 0；`~/.config/pearnly-lock`、`~/.pearnly-lock` 已删。

## 还没做（等 E 合入后变基）

- ~~⑥ push.poll 逐单接异常、代录交单接 1205~~：已在上一节补齐。
- 真机：`erp.line.postback.erp_save` / `erp_cancel` 被改到，要真机记录（三星 + testerp，主会话排）。等锁超时在真机上造不出，真机只核正常保存 / 取消照旧；1205 分支离线断言。
- 检查：全闸门、完整候选离线、共用件逐入口实测、code-review medium。

## 真机（窗口 5 ERP 拼车，12-03；testerp 测试环境、三星 ERP-TEST、公司 Pearnly、写办公室服务器上的测试账套；截图 `~/pearnly-devtools/train-1203/erp/`）

真机记录 | erp.line.postback.erp_save | 2026-12-03 | cc10aea05 | 三星 ERP-TEST | 通过 | 18:57 LINE 发 W5E4-1203-01（现金 160.50）→ 复核卡「保存」连点两下 → 只回一次「成功 · HP691203-003」，服务端只有一张 PUR-2026-231186、已写进 Express；18:58 再点同一张卡「保存」仍回同一个号，没建第二张
真机记录 | erp.line.postback.erp_cancel | 2026-12-03 | cc10aea05 | 三星 ERP-TEST | 通过 | 19:05 W5E4-1203-02 复核卡点「取消」→「已取消」；再点同一张卡「保存」仍回「已取消」，服务端没有这张单

- 没测到：清单 #5 CC 对话推已提交的采购单（CC 直写采购卡「已识别 1 · 已跳过 1」，写入按钮灰、不给原因，是另一处已知缺陷，在修，不是本分支引入）。写入路径另由代录（HP0000169 / 170）和上面 LINE 保存覆盖。Cowork 车结果另记。
