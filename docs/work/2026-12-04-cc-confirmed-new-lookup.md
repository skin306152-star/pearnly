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
  经 `orgnum_to_branch5`）。同税号同分店多档 → 核心名精确取唯一，仍多 → ~~`AmbiguousPartyMatch` 转人工~~ 照建（12-05 改，见第三部分）。
  不同分店照建。
- 没税号：核心名精确（去法人前缀 `_strip_prename`、空白归一 `_norm_space`，与 `_find_code` 的名字判据同一个），~~取第一条~~
  只认税号也为空、且唯一的那条（12-05 改，见第三部分）。名字相近但不同照建（人已确认新建，不判疑似重复）。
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

> 12-05 变基到照写后 main：建档点不再自己记，改在 `shared_write.commit` 交成之后按真正追加的主档行记，见第四部分。下表仍是「哪些追加点会被报」的清单。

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

## 第三部分：code-review（medium）五条修复（12-05）

### 1. 人否掉的同名旧档不再被复用（`rejected_codes` + 最低限度规则）

问题：无税号时按规整名称精确比对、不看那条档有没有税号——人选「新建」（意即不是这家）时反而复用被否掉的同名旧档，记错对方。

服务端（共用写账规则，ERP 与 Cowork 同一份映射器，两边一起带）：

- `express_rules/push/choices.py` 新 `rejected_parties(rows, tax, name)`：人选「新建」时账套里已有的同一身份候选——票面 13 位税号
  → 同税号各分店的档；没税号 → 规范名（`norm_name`）相同的档（比桌面版的精确同名宽，只多不少），最多 `MAX_REJECTED = 500` 条。
- `apply_to_payload(payload, applied, parties=None)`：选了「新建」（`confirmed_new`）且有候选时在对方块加 `rejected_codes`；没有候选
  不加这一键（载荷与以前逐字相同）。`mapper.py` 传 `config["reported_suppliers"]`、`sales_mapper.py` 传 `config["reported_customers"]`。
- 账套记忆只存「新建」这个值、不存当时看到的候选，所以候选按备载荷时的目录重算。为了不把「人选新建之后才建出来的那一条」（同一对方
  第二张要认的）也算成否掉的：回执并进目录的行带标 `written: "1"`（`choices.WRITTEN_ROW`，`report_rules.merge_new_rows` 打上；ERP
  `facts.reported` 换成 `reported_*` 时、Cowork 池并进时都经它），`rejected_parties` 不算带标的行；下一次定时读回整张换掉，标随之消失。

桌面版（`master_create._find_confirmed_new`，两者都做；旧服务端不带 `rejected_codes` 时只剩最低限度规则）：

- 载荷 `rejected_codes` 里的编码一律不认（`purchase_adapter.rejected_codes` 解析，进项 `supplier_rejected_codes`、销项
  `customer_rejected_codes`，最多 500 条）。
- 无税号只认 TAXID 也为空的档；同名多条当没找到、照建。
- 名称超 60 字：比对前两边都截到 `_MAX_NAME`（建出的档名就是截过的），税号截到 `_MAX_TAXID`。

### 2. 同税号同分店多档定不出唯一：照建，不抛 `AmbiguousPartyMatch`

原来抛错 → ERP `prepare.party_needed` 出题 → 人选「新建」再带 `confirmed_new` → 又抛同错，死循环。改成返回 None 照建。

### 3. 闸门

- `check-impact`：`companion/src/companion/new_masters.py` 登记进共用件 cc-dbf-write 的 `not_entries`（写账线记新建行的小模块，只借
  `dbf_schema.orgnum_to_branch5`，不读写账套；入口已在本共用件）；第 4、5 条新引入的 `pearnly_core.transaction.conflicts` 调用方
  （Cowork `push/native/service.py`、ERP `express/desktop.py`）登记进共用件 transaction 的 `not_entries`。
- 测试覆盖：`tests/test_cc_new_masters.py` 接进 `.github/workflows/development.yml`（紧跟 `test_cowork_push_ack_created_masters.py` 那一步）。

### 4. `new_masters` 限量、回执 meta 不被撑爆

- 桌面版 `new_masters.MAX_ROWS = 500`（每张表；已记的码重来不算新行），契约测试锁住 = `report_rules.MAX_NEW_MASTERS`。
- ERP `cc_desktop/jobs._meta_json`：存回执 meta 前先净化 `new_masters`（限量、只留目录键）；整份仍超 `META_JSON_LIMIT`（20 万字）就先去掉
  `new_masters` 再存，其余 meta 不丢（原来是直接截断成坏 JSON，整份 meta 读不出）。
- Cowork `push/native/service._response`：带上 `new_masters` 后 `contracts.encode` 拒收（超 8 MB）就先去掉它，回执照收（原来整份回执被拒）。

### 5. 并目录出错不挡回执

- ERP `express/desktop.job_changed`：`facts.add_new_masters` 改捕获全部异常、`frappe.log_error` 记日志，单据状态 / 单号 / 记忆照常写回；
  数据库冲突（`conflicts.is_conflict`）照常往外交给整笔重来。
- Cowork `push/native/service._merge_new_masters`（`ack` 调）：同样兜底，另加保存点——`pool.add_new_masters` 会加锁写账套资料行，出错先
  回到保存点再记日志，回执本身照收；冲突照常往外。

### 同类核对

| 产品 | 写法 | 单据 | 带 rejected 排除 | 新建行限量 / 超长兜底 |
| --- | --- | --- | --- | --- |
| ERP / Cowork | 直写 | 采购（`dbf_writer.write_purchase` → `ensure_supplier`） | 是（`supplier_rejected_codes`） | 是 |
| ERP / Cowork | 直写 | 销售（`dbf_sales.write_sale` → `ensure_customer`） | 是（`customer_rejected_codes`） | 是 |
| ERP / Cowork | 代录 | 采购 / 销售（`express_operator.masters._plan` → 同上建档） | 是（同一个 entry 字段） | 是 |
| ERP | 直写 | 出入库、调拨（`dbf_stock`） | 不涉及：只建物料、不建对方档，没有 `confirmed_new` | 是（物料行同样限量） |
| ERP | 直写 | 收银跨年退货复制客户档（`dbf_refund`） | 不涉及：按原单客户码从上一年度复制，不找同名、没有 `confirmed_new` | 是 |
| ERP / Cowork | 服务端 | 备载荷（共用 `mapper` / `sales_mapper` → `apply_to_payload`） | 两边同一份，ERP `prepare` 与 Cowork 推送准备的 config 都带 `reported_*` | ERP `jobs._meta_json`、Cowork `_response` |
| ERP / Cowork | 服务端 | 收回执并目录 | 带标的行不算否掉（`merge_new_rows`） | ERP `desktop.job_changed`、Cowork `_merge_new_masters` 出错只记日志 |

`confirmed_new` 只在 `choices.apply_to_payload` 一处生成（grep 核过），所以 rejected 也只在这一处加。

### 新的 check-impact 入口清单（36 个）

命中 cc-desktop（15）、express-rules（21，本次新命中：改了 `choices.py` / `mapper.py` / `sales_mapper.py`）、cc-dbf-write（9），去重后：
`erp.cc.connect`、`erp.cc.write`、`erp.cc.masters`、`erp.cc.stock-void`、`cowork.cc.channel`、`cc.operator.page`、`erp.cc.companies`、
`erp.cc.chat-push`、`cc.mrerp-login`、`erp.mrerp.direct`、`cc.desktop.bridge`、`cowork.cc-chat.push`、`erp.collection.server`、
`erp.line.collection`、`cc.desktop.cloud-express`、`erp.cc.stock-entry`、`erp.cc.pos-day`、`erp.cc.pos-refund`、`cowork.express.push`、
`cowork.mrerp.push`、`cowork.companies`、`cowork.connections`、`cowork.history`、`cowork.cc.troubleshooting`、`cowork.line.item-questions`、
`erp.trade.line-stock`、`erp.cc.collection`、`erp.page.collections`、`erp.place.header`、`erp.mrerp.masters`、`cc.operator.start-card`、
`erp.ocr`、`cc.desktop.write`、`cc.desktop.operator`、`erp.cc.stock-transfer`、`cc.desktop.places`。
全部「没测到（本任务不连测试机、不部署）」，随同一次 CC 桌面版发版前在测试机实测。

### 单测（12-05 补）

- `companion/tests/test_master_create.py`：否掉的码不认、之后建出的同一身份照认；无税号不认有税号的同名档；无税号同名多条照建；超长名称截后比对；同税号同分店多档定不出唯一照建。
- `companion/tests/test_dbf_writer.py`：带 `rejected_codes` 的同名旧档不复用、第二张认第一张建的；同税号同分店多档定不出唯一照建不回 AMBIGUOUS。
- `companion/tests/test_dbf_writer_sales.py`、`test_operator_masters.py`：销项直写、代录同样不认否掉的码。
- `companion/tests/test_new_masters.py`：每张表最多 500 行。
- `tests/test_cc_new_masters.py`：`rejected_parties` 候选范围、带标的行不算、`apply_to_payload` 只在新建且有候选时带、进销两个映射器都按目录带；
  ERP 并目录出任何错只记日志、冲突照常往外；`_meta_json` 超长先去 `new_masters`、其余不丢。
- `tests/test_cowork_push_ack_created_masters.py`：`_response` 超长去掉 `new_masters` 其余照留；`_merge_new_masters` 出错回保存点记日志、冲突往外。
- `tests/test_companion_contract.py` `ConfirmedNewSkipsRejectedParties`：键名、上限、标记两边一致，三处写路都传。

### 残留与没做到的

- 只靠目录重算候选：同一对方第一张建出的档在**下一次定时读回之后**就不再带标，若此时账套记忆仍是「新建」（服务端分支
  `pearnly/erp-account-suggest` 的 `written_new_party` 没合入时），第二张会把它算成否掉的、照建一个重复档——方向是「多建一个档」，
  不会记错对方；与 main 现状（`confirmed_new` 一律新建）相同。`written_new_party` 合入后记忆改成那个码，不再走这条路。
- 人在另一张单的题里看到并否掉的恰好是回执并进来的（带标）同名档、而记忆还是「新建」：理论上存在，实际要同一归类键先记过「新建」又出题，
  当前出题条件下碰不到。
- 实机、测试机、Frappe 站点安装未做。

## 第四部分：变基到照写后 main（12-05）

原分支 `pearnly/cc-confirmed-new-lookup`（旧头 `4b3c838e4`，基线 `59f085de7`）原地 `git rebase origin/main`（`e010a378c`，已含「照写」：
companion 建档改成记录式写入 `shared_write`、`master_create._find_code` 多了参数 `rec`）。9 个提交逐个解冲突，冲突一律以 main 为准，
本分支的意图移植到照写后的结构上；另补一个提交（契约、单测、本节）。

### 冲突点与解法

| 提交 | 冲突文件 | 解法 |
| --- | --- | --- |
| 确认新建找已建的 | `master_create.py` | 保留 main 的 `_Row` 与 `_find_code(..., rec)`；`_find_confirmed_new` 改成同 `_find_code` 的写法：盘上的行（`_Row` 包 `S.live_rows`）之后再扫本单待追加的行（`_pending(rec, 表)`，分店按待追加行的 `ORGNUM` 归一），`rec` 不给就取正在记录的（`_active`）；`ensure_supplier / ensure_customer` 两种找法都传 `rec` |
| 同上 | `express_operator/masters.py` | 文件头说明取 main 的照写描述，只换掉 `confirmed_new` 那一句 |
| 写成回执报新建主档 | `master_create.py`、`product_master.py`、`dbf_refund.py` | 三处一律取 main（建档点只把行记进记录器、不再自己落盘读回），**去掉**本分支在建档点加的 `new_masters.note_*`（见下「上报来源」） |
| 同上 | `worker.py` | 取 main 的 `write_once` + `_quick_retry` 结构与导入（`account_lock.busy_tables` 那段 main 已删）；只在 `held(...)` 旁加 `new_masters.recording()`（直写、代录各一处），放进回执的两处照旧 |
| 否掉的码 / 最低限度规则 | `master_create.py` | `_find_confirmed_new` 最终签名 `(…, branch, rejected=(), rec=None)`：`rejected` 排除、税号与名称截到建档长度、无税号只认 TAXID 空且唯一、同税号同分店多档按名定不出唯一照建（回 None），盘上与待追加行同一套判据 |
| 同上 | `scripts/impact/shared-parts.toml` | 取 main 的 `not_entries`（含 `docno.py`），追加 `new_masters.py` 一条（说明改成「`shared_write.commit` 交成之后记」） |

### `rec` 待追加行的处理

- `_find_confirmed_new` 看本单待追加的对方档（同 `_find_code`）：同一个记录器里两次都带 `confirmed_new` 的同一对方，第二次认第一次刚加的
  那行、不重复建；`rejected_codes` 在待追加的行里同样不认；不同分店照建。
- 实际写路里一张单一个记录器、对方档只建一次（直写 `_write_purchase_shared / _write_sale_shared`；代录 `prepare` 每张单一个记录器，
  交成后下一张才开始），所以「同一批两张」在今天的写路上是第二张读到盘上第一张已落盘的那行；待追加行这一支是给同一记录器里多次建档
  的调用方（与 `_find_code` 同口径），由 `companion/tests/test_master_record_ops.py` 新加的两条守住。
- 直写写前的只读找档（`find_confirmed_new_*_code`，在开记录器之前）不传 `rec`；在 `W.recording(rec)` 里调时取当前记录器。

### 上报来源（`new_masters`）：从「建档点」改到「交成之后」

照写之后建档点只是把行记进记录器，没交 runner；记录器可能整份不交（读回不符按撤销日志撤回）、可能被快速重试（`write_retry.quick_retry`，
撞在单号 / 比对后改上本机立即重新计划，**前几轮发过的新码作废、下一轮另发码**）。在建档点记会把没落盘、后来作废的码报进目录。所以改成：

- `shared_write.commit` 在读回通过、`applied.close()` 丢掉撤销日志之后调 `new_masters.note_appended(...)`，按这次真正追加的
  `Append` 里 `APMAS / ARMAS / STMAS` 的行记（供应商 / 客户按 `SUPCOD/CUSCOD`、`SUPNAM/CUSNAM`、`TAXID`、`ORGNUM`；物料同
  `product_row`）；别的表不管；出错只记日志，不改变写入结果（与其后的写后核对同一层兜底）。
- 只在写账线套着 `new_masters.recording()` 时记；建档点不再调 `note_*`（契约测试钉住：三个建档文件里没有 `new_masters.note_`，
  三处主档追加都是记进记录器、没有直接 dbf 追加；`commit` 里恰有一处且在 `applied.close()` 之后）。

### 各写路 `new_masters` 来源核对

| 写路 | 建档 / 追加处（照写后） | 交 runner 处 | 结论 |
| --- | --- | --- | --- |
| 直写进货 | `master_create.ensure_supplier`（`_put` APMAS）、`product_master.ensure_item / ensure_account_item / ensure_stock_item`（`_append` STMAS），都记进 `_write_purchase_shared` 的 `rec` | `dbf_writer.py` `W.commit(rec, verify=readback)` | 交成后记，写成才放回执（`res.ok`） |
| 直写销售 | `ensure_customer`（含现金客户兜底新建）+ 同上物料 | `dbf_sales.py` `W.commit` | 同上 |
| 出入库（领用 / 调整 / 盘点） | `dbf_stock.create_new_items` → `ensure_stock_item(rec=rec)` | `dbf_stock.commit` → `W.commit` | 同上 |
| 调拨 RL | `dbf_transfer` 调同一个 `create_new_items` | `dbf_stock.commit` → `W.commit` | 同上 |
| 科目物料（直接科目行、无明细补行、存量补建） | `ensure_account_item`（`dbf_detail` 内，同一张单的 `rec`） | 随该单 `W.commit` | 同上（`backfill_committed` 只记补建标记，不另写） |
| 跨年退货客户副本 | `dbf_refund` `rec.append("ARMAS", …)` | `dbf_refund.py` `W.commit` | 同上（以前在建档点 `note_party`，现由交成后统一记） |
| 代录开工前建档 | `express_operator.masters._create`（同一组建档函数，`rec`） | `masters.prepare` `W.commit` | 交成后记；不随单回滚，成败都报（`_ack_operator`） |
| 不带记录器单独调建档函数 | `product_master.recorder_for` / `master_create._records` 自己开记录器 | 外壳里 `W.commit` | 套着 `recording()` 才记 |
| 收款 RE、作废、Express 丢行补齐 | 不建主档（收款用 `W.apply`；补齐只补交易行） | — | 无主档追加，不涉及 |

快速重试：撞上的那几轮 `commit` 抛 `Conflict` / 撤回，没走到 `note_appended`，只有最后交成的那一轮记——单测
`test_new_master_rows_are_noted_only_when_a_commit_goes_through` 守住（撤回的一次不记、交成的一次只记主档表）。

### 验证（变基后头）

- companion 全量 `pytest -q tests`：2978 passed, 62 skipped（198.58s）。
- `tests/test_companion_contract.py`（152 通过，`NewMastersReachTheCatalog` 改钉 commit 处）、`tests/test_cc_new_masters.py`（12）、
  `tests/test_cowork_express_account_sets.py`（81）、`tests/test_cowork_push_ack_created_masters.py`（8）全过。
- `check-architecture` 0 违规；`check-impact` 登记表完整，命中 cc-desktop 15 / express-rules 21 / cc-dbf-write 9，去重 36 个入口，同第三部分清单，
  全部「没测到（本任务不连测试机、不部署）」；`check-test-coverage` 通过。
- 没跑：全闸门（主会话跑）、Frappe 单测（本次变基没改 ERP / Cowork app 代码的意图，服务端文件无冲突原样应用）、测试机实测。

### 远端

`origin/pearnly/cc-confirmed-new-lookup` 上有变基前的前 6 个提交（`543e49745`…`75cfad9a4`）。变基后的分支与它分叉，没推送；要推需覆盖
远端任务分支（由主会话定）。

## 第五部分：真机补格与合入小表（12-05 部署窗口）

真机记录 | cowork.line.postback.precheck | 2026-12-05 | 71d46b8d9 | 三星 SM-A146P + 测试机1 testenv（testcowork 挂本工作树） | 通过 | Cowork-test「采购销售录入」→ Express → 70EXP · 9 มานะชัยบริการ → 进项 → 发 R10N-1205-01（卖方「ร้านเครื่องเขียนเด่นทดสอบแปด」无税号，与已有 เ003「บริษัท เครื่องเขียนเด่นทดสอบแปด จำกัด」名称相近，收据 640）→ 对方档题「1. เครื่องเขียนเด่นทดสอบแปด จำกัด / 2. 新建」：已有在前、新建在末且只一项、无推荐标记 → 选 2. 新建 → 科目 วัสดุสิ้นเปลือง → 现金 → 卡上对方「新建」→ 保存回「成功 · HP691205-024」；读回 70EXP\TEST APTRN 第 87 行 SUPCOD เ006（APMAS 第 515 行「ร้าน เครื่องเขียนเด่นทดสอบแปด」新建，未挂 เ003），NETAMT 640、无税；GLJNLIT 52-07-00-00 借 640 / 11-01-01-00 贷 640 平衡

### 合入小表
| 项 | 内容 |
|---|---|
| 改动 | CC 确认新建前先查已建（同批待追加行、排除否掉的码、无税号只认同名唯一、多条照建）；写成回执 new_masters 进目录；无税号相近名对方题两产品不推荐 |
| 同类核对 | ERP / Cowork × 直写 / 代录 × 采购 / 销售 / 出入库 / 跨年退货客户副本，new_masters 来源见第四部分核对表；对方题推荐两产品同改（71d46b8d9） |
| 验证 | 全闸门（除本格产品地图）EXIT=0、Frappe 单测 431、companion 2978；code-review medium 无必修；真机 4 格（拼车 9）+ 本格 Cowork LINE |
| 已知 | new_masters 靠线程本地（nit）；无税号票识别把 VAT 当一行（观察，交下一批） |
