# CC 桌面版：确认新建的对方档先认已建的（2026-12-04）

分支 `pearnly/cc-confirmed-new-lookup`，基线 `59f085de7`（origin/main）。只改 `companion/`，不改版本号（随 1.12.27 统一）。

## 现象

服务端交给 CC 桌面版的写账载荷里，对方块（`supplier` / `customer`）带 `confirmed_new: true`（人在复核里选了「新建对方档」）时，
桌面版跳过找档直接新建。同一对方连着交两张、第一张还在排队或正在写时，服务端还不知道第一张建出的编码，第二张同样带
`confirmed_new`；桌面版一件一件写，第二张写时第一张的档已经在了，但仍跳过找档，账套里建出两个重复对方档。

## 改法

`confirmed_new` 时不再「什么都不找」，改成只认「要建的这一条已经在了」（`master_create._find_confirmed_new`，对外
`find_confirmed_new_supplier_code` / `find_confirmed_new_customer_code`）：

- 有税号：同税号 + 同分店。分店照建档同一口径规整（载荷经 `_branch_no` 成 5 位，没给 = 总店 `00000`；档上 `ORGNUM`
  经 `orgnum_to_branch5`）。同税号同分店多档 → 核心名精确取唯一，仍多 → `AmbiguousPartyMatch` 转人工（同现有口径）。
  不同分店照建。
- 没税号：核心名精确（去法人前缀 `_strip_prename`、空白归一 `_norm_space`，与 `_find_code` 的名字判据同一个），取第一条。
  名字相近但不同照建（人已确认新建，不判疑似重复）。
- 只认还算数的档（`S.live_rows`）。

有就用那个编码、不新建；回执里照常带回实际用的 `party_code`（直写 `DbfWriteResult.party_code`，代录 `written_codes`）。
没有才新建。没带 `confirmed_new` 时 `_find_code` / `_find_suspected_dup` 的判定与拒写一行不变。

原子性：两条写路都在 worker 持着账套写者锁 `PEARNLY.LCK`（`account_write_lock.held`）时调用找档与建档，同一台电脑本来是
单线程一件一件写；找与建之间别的电脑的 CC 桌面版写不进来。

## 覆盖的写路

| 写路 | 文件:函数 | 改动 |
| --- | --- | --- |
| 直写进货 | `companion/src/companion/dbf_writer.py:write_purchase` | 写前找档：`confirmed_new` 走 `find_confirmed_new_supplier_code` |
| 直写销售 | `companion/src/companion/dbf_sales.py:write_sale` | 写前找档：`confirmed_new` 走 `find_confirmed_new_customer_code` |
| 建档（直写与代录共用） | `companion/src/companion/master_create.py:ensure_supplier` / `ensure_customer` | 事务内建档前同样只认已在的那一条 |
| 代录随单建主档 | `companion/src/companion/express_operator/masters.py:_plan`（`prepare` 调） | `confirmed` 时走确认新建的找法 |

持锁调用点：`companion/src/companion/worker.py` 直写分支（`with held(st.account_dir)` 内调 `write_purchase` / `write_sale`）、
`_handle_operator_task`（`with held(...)` 内调 `operator_masters.prepare`）。`confirmed_new` 只出现在这几处（grep 核过）。

## 单测

- `companion/tests/test_dbf_writer.py`：两张同一供应商都带 `confirmed_new` → 只建一个档、第二张用第一张的码；有税号不同分店
  → 照建（没给分店 = 总店 → 复用总店档）；无税号完全同名（含不换行空格）→ 复用；无税号名字相近不同 → 照建；
  没带 `confirmed_new` 名字相近税号不同 → 照旧疑似重复转人工。
- `companion/tests/test_dbf_writer_sales.py`：两张同一客户都带 `confirmed_new` → 只建一个档。
- `companion/tests/test_master_create.py`：找法本身（税号 + 分店、有税号不认别的税号的同名档、同税号同分店多档按名定唯一否则转人工、
  无税号只认精确同名）。
- `companion/tests/test_operator_masters.py`：代录两张同一供应商都带 `confirmed_new` → 第二张用第一张的码、不再建，
  `written_codes` 带回该码。

## 与服务端分支的关系

服务端分支 `pearnly/erp-account-suggest`（`choices.written_new_party`，ERP 与 Cowork 收回执时把记忆里同一对方的「新建」改记成
回执带回的码）解决「第一张写完以后」的单不再带 `confirmed_new`。本分支堵的是之前那个窗口：第一张还在排队或正在写时已派出的
第二张。两边互补，各自独立可合入；回执里 `party_code` 的形状不变，服务端那边不用跟改。

## 合入顺序

companion 写路正由「照写集成分支」（A 层接手 6，尚未合入 main）大改。本分支合入顺序排在照写之后；变基冲突以照写为准，
再把上表四处的「`confirmed_new` 走确认新建的找法」重新落到照写后的对应位置，并重跑上面的单测。

## 第二部分：写成回执立刻回报新建的主档行（12-05）

### 现象

CC 桌面版写账时新建的主档（供应商 / 客户 / 物料）要等下一次定时读回，服务端目录（`reported_suppliers / reported_customers /
reported_products`）才看得到。这段窗口里同名 / 相似判定（`express_rules.push.choices`，读的就是这几张目录）看不到刚建的档：出卡前
判不出「相似」，到桌面版写时才按 `*_DUP_SUSPECTED` 拒写（真机：网页刚推两家相近的新供应商，几秒后 LINE 再推一家相近的被拦）；
「新建」也可能对着已经建出来的对方再来一次。

### 改法（主会话定：本批随同一次 CC 桌面版发版，版本号不改）

**CC 桌面版**（`companion/src/companion/new_masters.py`，新）：所有真正往主档表追加一行的地方建成后记下那一行，写账线套一层记录，
写成后放进回执 `meta.new_masters`。

| 建档点（追加一行的地方） | 文件:函数 | 覆盖的写路 |
| --- | --- | --- |
| 供应商 APMAS | `master_create.py:ensure_supplier` | 直写进货、代录随单建主档 |
| 客户 ARMAS | `master_create.py:ensure_customer` | 直写销货（含现金客户兜底新建）、代录随单建主档 |
| 非库存品 STMAS | `product_master.py:ensure_item` | 直写进货 / 销货的非库存行、代录随单建主档 |
| 编码 = 科目码的服务品 STMAS | `product_master.py:ensure_account_item` | 直写直接科目行、没有明细的票补的那一行、存量补建（`backfill_account_items`）、代录 |
| 库存品 STMAS | `product_master.py:ensure_stock_item` | 直写进货 / 销货的库存行、库存单（领用 / 调整 / 盘点）与调拨 RL 随单新建（`dbf_stock.create_new_items`）、代录 |
| 退货从原年度复制的客户档 ARMAS | `dbf_refund.py:write_refund`（`copied`） | 收银跨天退货 SR |

写账线（`worker.py`）：直写在持锁那一段外面套 `new_masters.recording()`，**只在写成时**放进回执（没写成整单回滚，建的档也撤了）；
同一任务重发走 `task_journal`，照上次回执原样带回。代录在 `held(...)` 外面套同一个记录，开工前建的档不随单回滚，**录没录成都报**
（`_ack_operator` 成功、转人工、等账套的回执都带 meta）。

没覆盖、也不需要：收款单 RE（`dbf_receipt`）不建客户（客户不在 ARMAS 直接 `CUSTOMER_NOT_IN_ARMAS`）；作废（`dbf_void`）不建档；
MR.ERP 代录不碰 Express 主档。科目组 ISACC（`_ensure_acccod`）不在三张目录里，不报。

### 契约（`tests/test_companion_contract.py` `NewMastersReachTheCatalog` 锁住）

- 回执 `meta.new_masters = {suppliers: [...], customers: [...], products: [...]}`，只带有行的那几张；键名与三张表名 = 共用层
  `report_rules.NEW_MASTERS_META` / `NEW_MASTER_LISTS`，三张表名与心跳目录 `catalog` 的键同名。
- 行形状 = 定时读回上报的目录行（`catalog_probe`）：供应商、客户 `{code, name, tax_id, branch}`（分店同一个 `orgnum_to_branch5`），
  物料 `{code, name, kind}`（`kind` 同一个 STKTYP 判据）。读回才有的 `srv` / `ivt` 不报（读回为准）。
- 不另起格式：`party_code` / `created_supplier` / `meta.operator.masters` / `line_modes.created` 原样保留，它们只有编码、没有
  目录要的名称 / 税号 / 分店，扩不成目录行；`new_masters` 是给目录的那一份。
- 契约也钉住：建档点的记录调用数、主档表 `append` 处数（新加一处要同时记下）、写账线两处记录与两处放进回执、服务端三处收法。

**服务端**（只在共用的目录 / 账套资料层加「增量合并」，不依赖 `pearnly/erp-account-suggest`）：

- 共用纯规则 `pearnly_core/cc_desktop/wire/report_rules.py`：`sanitize_new_masters`（同目录净化，只留带编码的行，限 500 行）、
  `merge_new_rows`（按编码，已有的码不动——读回那一行为准、它还带 `srv` / `ivt`；同批重复只加一次；**没读过的目录不建**，只有几条的
  目录会被当成整份；没有要加的回 None）。
- ERP：共用通道视图 `cc_desktop/jobs.view` 带出净化后的 `new_masters`；`express/desktop.job_changed`（所有 ERP 写账件的回执入口，
  在 `push.job_changed` 之前）调 `express/facts.add_new_masters(book_key, ...)`。账套资料是文件，并进的行另存一键 `written_masters`，
  只在换成 `reported_*` 时并进（`facts.reported`），落进 ERP 主档（`masters.apply`）只用读回那几张；下一次读回整份存下就换掉。
  读改写与读回整份存下用账套资料旁的锁文件排队（`facts._locked`，`save` 也走它）。
- Cowork：`push/native/service._response` 把净化后的 `new_masters` 留在回执 meta；`ack` 收回执时（成功、转人工都算，回执里有行才调）
  经 `completion.new_masters` → `connections/stock_effects.add_new_masters` → `connections/pool.add_new_masters`：加锁读账套资料行
  （`for_update`，同 `add_stock_masters`），按编码并进 `reported_*`，不改读到的时间与来源；登记的规范根与推送时冻结的不同回
  `target_changed`。下一次读回 `put_facts` 整张换掉，不重复。

幂等：同一份回执再来（重发、迟到）两边都按编码去重，不再写（ERP 回 0、Cowork 回 `unchanged`）。

### 与 `pearnly/erp-account-suggest` 的 `written_new_party` 的关系

那边改的是**账套记忆**（同一对方记成「新建」的改记成回执带回的码；ERP 在 `push.job_changed`，Cowork 在 `completion.success`）；
这里改的是**目录**（`reported_*`）。两份存储不同、各自幂等，合并后两者都在时顺序是：ERP `desktop.job_changed` 先并目录、再进
`push.job_changed` 改记忆；Cowork `ack` 先 `completion.new_masters` 并目录、再 `completion.success` 改记忆。谁先谁后结果一样、不冲突。
两者还互补：`choices.resolve` 认记住的码要求它在目录里（`value in _codes(rows)`），记忆改成新码以后，目录里要有这个码才不重问——
这一部分正好让它立刻在。合并时 `completion.py` 两边都加了函数和导入，文本冲突按两边都留解决。

### 单测

- `companion/tests/test_new_masters.py`：直写进货新建供应商 + 非库存品、库存行新建库存品、销货新建客户，行与 `catalog_probe`
  读回的那一行逐键相同；复用的档、没套记录时都不报；库存单 / 科目服务品建档也记；同件两行只记一次、外层套过沿用；写账线写成时
  回执带 `new_masters`，读回校验失败整单回滚时不带、建的档也撤了。
- `companion/tests/test_operator_masters.py`：代录开工前建的供应商与物料按读回形状记下，复用时不记。
- `companion/tests/test_dbf_refund.py`：跨年度退货复制过来的客户档也记下。
- `tests/test_cc_new_masters.py`：净化与合并纯规则；ERP 账套资料并进后 `reported_*` 有新行、读回那行不动、重发幂等、没读过 / 旧版
  没报供应商不建、下一次读回整份换掉不重复；共用通道视图带出、`desktop.job_changed` 并进；并进前后 `choices.resolve`（引导式）
  对同名新档从「不出题」变成「选已有或新建」。
- `tests/test_cowork_express_account_sets.py`：Cowork 池并进、已有码不动、没读过的目录不建、重发 `unchanged`、根不同
  `target_changed`、下一次读回不重复。
- `tests/test_cowork_push_ack_created_masters.py`：`_response` 成功 / 失败都留净化后的 `new_masters`，没报就没有这一键。

### 检查与没做到的

- 实机：本任务不连测试机，`check-impact` 列出的 24 个入口（`cc.desktop.write`、`cc.desktop.operator`、`erp.cc.write`、
  `cowork.express.push` 等）都是「没测到（本任务不连测试机、不部署）」，随同一次 CC 桌面版发版前在测试机实测。
- 时序上的残留：ERP 写成后本来就丢掉写单前发起的读取（`masters.forget`）；Cowork 若有一次在写单之前读、写单之后才到的心跳目录，
  会把并进的行盖掉，到再下一次读回才回来（窗口回到改前那样，不会错判成别的档）。
