# 发号水位（方案 F，12-04，W1）

照写第二轮读表提速：真账套 ARTRN / APTRN / STTRN 的 DOCNUM 标签全带 `FOR .NOT.DELETED()`，按索引拿不到软删行（方案 D 作废）；
发号又必须连软删行算。主会话与 A 层定方案 F：账套目录放 `PEARNLY.DOCNO`，只读上次之后新增的行。

## 落点
- `companion/src/companion/docno.py`（W1 写、归 W1）：
  - `next_number(account_dir, table, head, *, field="DOCNUM", opened=None, pending=(), width=3)` / `max_used(...)`：「前缀+佛历日期-序号」取号（DOCNUM、GLJNL.VOUCHER）。
  - `counter_number(account_dir, table, prefix, current, *, field="DOCNUM", opened=None, fits=…, batch=20, limit=10000)` → `(单号, 计数器下一个号) | None`：ISRUN 计数器出号判占用（收款 RE、库存单 / 调拨原生流水号）。文件只记「编号 ≥ 记录时计数器」的号（连软删行）；占用 = 文件 ∪ 水位后新增段 ∪ 索引未删行命中；计数器比记录时小 → 整表重播。
  - `collect(account_dir, table, part, pick, *, field, opened=None, seed=None)`：通用「从水位之后的新增段收集」（退货 `dbf_refund` 用；集合整份读写，只给值很少的用途）。
  - `scan_max(rows, head, field)`：整表扫判据（标准答案）。
- `dbf_writer._next_docnum(table, prefix, docdate_be, *, account_dir=None, name=)`：给了 `account_dir` 走 `docno.next_number`，没给整表扫。
- 调用方：进货（W1）、收款 `dbf_receipt._next_docnum`（A 层授权 W1 改）已接；销货 / POS（W2，`pos_journal._next_voucher` 改调 `docno.next_number(field="VOUCHER")`）、退货（W3）、库存单 STTRN 日期格式号与原生流水号（W4，`dbf_stock.native_docnum` 改调 `docno.counter_number`）各自改调用点。

## 文件
`{"v":1,"tables":{"APTRN":{"max:DOCNUM":{"rows":水位,"tail":水位那行的号,"max":{"RR690531-":7}}},"ARTRN":{"run:DOCNUM:RE":{"rows","tail","floor":计数器,"items":[…]}},"GLJNL":{"max:VOUCHER":{…}}}}`
- 每个用途各自一个水位；只记盘上已有行的事实（不含本次要发的号），一张单写成 / 撤回 / 失败都不用改它。
- 取号 = max(文件里到水位的最大号 ∪ 水位之后新增行（连软删行）, 索引里未删行的最大号, 本单待落盘的号) + 1。
- 整表重播：文件没有 / 坏 / 版本不符 / 行数 < 水位 / 水位那行的号换了（PACK、ZAP）。
- 写回：临时文件 + `os.replace`，调用方持 PEARNLY.LCK；写不了只记日志、照常发号。
- 「拒写后目录不变」类比对排除这个文件（单测 `_state`、三个旧回归脚本、照写回归 b2e258ab1）。

## 已知极端
Express 把水位之前的某行原地改成我方格式号再删 → 会再发一次（Express 原生不会，手工改库才有）。`collect` 的集合只增不减。已记入共享「已知问题与结论.md」。

## 验证
`companion/tests/test_docno.py`：每个情形与整表扫比（播种、只读新增行、旧 CC 写了未更新文件、撤回留删除行、Express 删单、PACK 后追加、PACK 变少、ZAP、坏文件、前缀 / 日期 / 表互不干扰、索引找回改号、目录写不了、VOUCHER 与待落盘号、取号与收集各自水位、收集只读新增段与 PACK 重播、收集用调用方自己的整表读播种）。真账套新旧发号逐一比对由 A 层在测试机2 做（100+4 套与 BIGA/BIGB）。

## 12-04 提速验收后：不再存「CC 写过的全部凭证号」

测试机2 实测 BIGA 的 PEARNLY.DOCNO 4.4 MB、BIGB 12.5 MB，几乎全是 `GLJNL` 的 `set:cc`（`writer_id.cc_vouchers` 经 `docno.collect` 存的全量集合），随 CC 写的凭证一直涨，每次水位前进整份读写（NLT 一读一写约 3 秒）。改法：

- 新增 `writer_id.cc_written(account_dir, vouchers)`：只判断给定的这几张凭证是不是 CC 写的，按 `GLJNL.VOUCHER` 索引只读这几张凭证头的 CREBY；用不了索引、候选超过 500 张、读坏了 → 整表按字节快读（`_scan_cc_vouchers`，标准答案）取交集。
- 调用方：`service_vat.history` 只对新读到的候选单问一次；`product_master` 补建（按索引那条路）只问单头录入人不是 PEARNLY 的几张。`cc_vouchers` 退回整表快读（整表读那条路与标准答案用）。
- `docno` 不再有 `set:cc`：旧文件里读到即丢，下一次写回时去掉（即使本用途水位没变也写一次）。

## 12-04 主会话定：文件大小与历史无关、写回加锁

- **大小上限**：
  - 取号段 `max:*` 只记日期在「今天往前 740 天」之后的「前缀+日期-」，用 `since` 记从哪天起是全的；最多 4000 个，超了从最早的日期整天整天地丢，`since` 跟着往后挪。更早日期的号被请求时整表扫（标准答案），不写回。
  - 计数器段 `run:*`、集合段 `set:*` 超过 2000 个就不记，下次整表重播。
  - 实测 99,000 张、三年多的单：文件小于 100 KB；一次读加写回（新增 1 行）小于 0.5 秒（单测里约 0.15 秒）。
- **旧文件**：带 `set:cc`、没有 `since`、超量的段在读到时就地裁剪（`_migrate`），不报错；下一次写回时整份重写一次。
- **锁**：`_save` 在锁内重读文件，只换自己用途的段再写回，两台 CC 或两个线程同时写不会互相盖掉。
  - Windows（生产）锁的是 `PEARNLY.LCK` 第 2 个字节的字节锁，经 SMB 对别的电脑同样有效。账套写者锁 `account_write_lock.held` 锁第 1 个字节，两者互不相挡，所以锁外的读路径也能写。
  - 本进程内另有线程锁。
  - 开发机（mac / Linux）上 flock 与字节锁会互相挡，改锁账套目录本身。
  - 锁不到（3 秒）这次就不写，只记日志，下次多读几行，不会发重号。
