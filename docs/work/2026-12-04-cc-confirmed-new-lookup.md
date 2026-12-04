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
