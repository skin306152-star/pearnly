# 照写全路径 W3：退货日汇总 SR 接记录式写入（2026-12-04）

- 范围：`companion/src/companion/dbf_refund.py`（盘点 #3 的 SR 部分），基于 A 层 `pearnly/write-while-open-core`（f3add10d2）。
- 做法：整张退货单记进 `shared_write.Recorder`，一次 `W.commit`（探独占 → APPLY → 读回，不符按撤销日志撤回）；去掉整表备份 / 拷回 / 重建索引。
  依赖接口：W1 `_bump_isrun` / `record_locations`（rec）、W2 `move_stmas` / `pos_journal.write`（rec、`lines_out`）/ `arbal_ops`、
  W5 `move_party_balance` / `dbf_remarks.write`（rec）/ `created_parties` / `verify_created` / `CodeTakenMeanwhile`。
- 错误码：独占、比对冲突、同一刻同码客户 → `ACCOUNT_BUSY_LOCKED`；缺 runner → `REINDEX_UNAVAILABLE`；写失败撤干净 → `DBF_WRITE_FAILED`；
  没撤干净（含读回失败、同码）→ `WRITE_UNDO_INCOMPLETE`。写后核对 Express 同时存的凭证借贷并进回执 `notes.express_unbalanced`。
- 跨年复制客户档只抄 runner 能写的栏（备注 / 通用栏跳过并记日志）。

## 证据（Mac，开发回落，W1–W5 分支合在一起的集成树）
- `tests/test_dbf_refund.py` 全过；`test_recorder.py`、`test_dbf_remarks.py`、`test_dbf_writer_sales.py`、`test_pos_sales_writer.py`、
  `test_stock_location.py`、`test_worker_payload_gate.py`、`test_multi_profile_worker.py` 共 211 项通过；`tests/test_companion_contract.py` OK。
- 新旧逐字节：同一合成账套 7 个场景（基本、退款转账凭证、同单第二张、混合免税、免税金额栏、跨年复制客户档、按台号码）旧写法与新写法
  25 张 DBF 逐条记录原始字节全同（录入时刻固定）。
- 回归插件 `scripts/express_regression_types/refund.py`（挑现成现销 HS 退 1 个）与 `refund_cross_year.py`（已知问题 #1：工作副本旁建期间前移一年、带分店号新客户档的原年度账套，跨年退货复制客户档）：合成账套各 1/1 ok（无 runner，索引与 CALSTA 未核）。

## 未做 / 待验
- 测试机2 的 100 套 T 副本 + TEST / d2bak / NLTTEST 真 runner 回归（新旧逐字节 / 索引 = 整表重建 / 强制撤回 / CALSTA）：排期由窗口3 接手统一安排。
- 两台同时存实测由窗口3 接手统一排。
- 插件只挑账套里现成的现销 HS；跳过多时再改为先用新写法垫一张 HS。
