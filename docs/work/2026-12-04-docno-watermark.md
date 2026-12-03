# 发号水位（方案 F，12-04，W1）

照写第二轮读表提速：真账套 ARTRN / APTRN / STTRN 的 DOCNUM 标签全带 `FOR .NOT.DELETED()`，按索引拿不到软删行（方案 D 作废）；
发号又必须连软删行算。主会话与 A 层定方案 F：账套目录放 `PEARNLY.DOCNO`，只读上次之后新增的行。

## 落点
- `companion/src/companion/docno.py`（W1 写、归 W1）：
  - `next_number(account_dir, table, head, *, field="DOCNUM", opened=None, pending=(), width=3)` / `max_used(...)`：「前缀+佛历日期-序号」取号（DOCNUM、GLJNL.VOUCHER）。
  - `counter_number(account_dir, table, prefix, current, *, field="DOCNUM", opened=None, fits=…, batch=20, limit=10000)` → `(单号, 计数器下一个号) | None`：ISRUN 计数器出号判占用（收款 RE、库存单 / 调拨原生流水号）。文件只记「编号 ≥ 记录时计数器」的号（连软删行）；占用 = 文件 ∪ 水位后新增段 ∪ 索引未删行命中；计数器比记录时小 → 整表重播。
  - `collect(account_dir, table, part, pick, *, field, opened=None, seed=None)`：通用「从水位之后的新增段收集」（`writer_id.cc_vouchers` 用，整表重播用它原来的按字节快读）。
  - `scan_max(rows, head, field)`：整表扫判据（标准答案）。
- `dbf_writer._next_docnum(table, prefix, docdate_be, *, account_dir=None, name=)`：给了 `account_dir` 走 `docno.next_number`，没给整表扫。
- 调用方：进货（W1）、收款 `dbf_receipt._next_docnum` 与 `writer_id.cc_vouchers`（A 层授权 W1 改）已接；销货 / POS（W2，`pos_journal._next_voucher` 改调 `docno.next_number(field="VOUCHER")`）、退货（W3）、库存单 STTRN 日期格式号与原生流水号（W4，`dbf_stock.native_docnum` 改调 `docno.counter_number`）各自改调用点。

## 文件
`{"v":1,"tables":{"APTRN":{"max:DOCNUM":{"rows":水位,"tail":水位那行的号,"max":{"RR690531-":7}}},"ARTRN":{"run:DOCNUM:RE":{"rows","tail","floor":计数器,"items":[…]}},"GLJNL":{"max:VOUCHER":{…},"set:cc":{"rows","tail","items":[…]}}}}`
- 每个用途各自一个水位；只记盘上已有行的事实（不含本次要发的号），一张单写成 / 撤回 / 失败都不用改它。
- 取号 = max(文件里到水位的最大号 ∪ 水位之后新增行（连软删行）, 索引里未删行的最大号, 本单待落盘的号) + 1。
- 整表重播：文件没有 / 坏 / 版本不符 / 行数 < 水位 / 水位那行的号换了（PACK、ZAP）。
- 写回：临时文件 + `os.replace`，调用方持 PEARNLY.LCK；写不了只记日志、照常发号。
- 「拒写后目录不变」类比对排除这个文件（单测 `_state`、三个旧回归脚本、照写回归 b2e258ab1）。

## 已知极端
Express 把水位之前的某行原地改成我方格式号再删 → 会再发一次（Express 原生不会，手工改库才有）。`collect` 的集合只增不减。已记入共享「已知问题与结论.md」。

## 验证
`companion/tests/test_docno.py`：每个情形与整表扫比（播种、只读新增行、旧 CC 写了未更新文件、撤回留删除行、Express 删单、PACK 后追加、PACK 变少、ZAP、坏文件、前缀 / 日期 / 表互不干扰、索引找回改号、目录写不了、VOUCHER 与待落盘号、取号与收集各自水位、收集只读新增段与 PACK 重播、收集用调用方自己的整表读播种）。真账套新旧发号逐一比对由 A 层在测试机2 做（100+4 套与 BIGA/BIGB）。
