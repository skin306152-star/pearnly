# 散客销售新物料保存后停在「要人选」（12-02 真机 SI2569-000014）

- 分支：`pearnly/party-identity-choices`，基线 origin/main = 587b7b06b。
- 现象：线上 testerp，LINE 销售 → นิว ลิงค์（69EXP\NLTTEST）→ 散客 → 已付现金 → 两件新物料答「全部新建并出库」→ 保存后
  「失败 · 待处理」、无原因，CC 没收到任务。生产只读：`ledger_state=held`、`ledger_reason=choice_needed:item`；答案记在
  `sales|name:ลูกค้าทั่วไป|…`，推送找 `sales|0000000000000|…`。

## 根因（证实）

提交前的写账判定（`express/push.py:form_document`，网页 / LINE / CC 代录收单都走它）只看表单选了的客户 / 供应商；提交时
`sales/entry.py:_buyer`、`purchasing/entry.py:_supplier` 再按税号 → 名称认一次档。推送 `push._party` 取认到的那份档的税号。
两处认法不同 → `choices.item_subject` 等归类键不同 → 推送当没答过。

| 入口 | 判定用的对方 | 推送用的对方 | 修前 |
| --- | --- | --- | --- |
| 网页采购 / 销售表单（`api.preflight`） | 表单选的档 + 票面税号兜底 | 提交时认到的档 | 不一致 |
| LINE 收单出卡前 / 保存（`build_payload` → `collect_form` / `preflight`） | 同上 | 同上 | 不一致 |
| CC 代录收单记录（`operator.intake_payload` → `collect_form`） | 同上 | 同上 | 不一致 |
| CC 直写 / 代录开录前、单据页答题（存下的单，`collect_document`） | 单上的档 | 单上的档 | 一致 |
| Cowork（识别字段直接取） | 识别字段 | 同一份识别字段 | 一致（推断） |

同类小分叉：选了没税号的客户但识别读出税号；随单将建的个人客户（落库不存税号）——修前判定按税号、推送按空。

## 修法

- `sales.entry.submitted_customer` / `purchasing.entry.submitted_supplier`：提交时同一个认法（`_customer_key` / `_supplier_key`，
  `_buyer` / `_supplier` 也改用它），只查不建、账套那条不认领（`book_match.party_values`）；随单将建的客户按落库归一推算
  （`erp_customer.normalize`，DocType 的 validate 改用同一函数）。
- `push.party_of`：推送（`_party`）与判定（`form_document`）都从这里取对方。
- 旧键下记的答案不兜底（待主会话定）；pearnly_core 不改，Cowork 不受影响。

## 验证

- 单测 `express/test_party_identity.py`（9 条，旧代码全不过）；加进候选离线车道。
- 流程 `erp.express.walkin-choice`（`scripts/flows/erp_express_walkin_choice.py`）：散客按名称认到 13 个 0 税号的档 + 新物料 →
  预检答完 → 提交 → 推送排出写账件、不停在要人选。
