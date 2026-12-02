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
- 旧键下记的答案不兜底（主会话 12-02 定）；这一段 pearnly_core 不改，Cowork 不受影响。

## 验证

- 单测 `express/test_party_identity.py`（10 条，旧代码全不过）；加进候选离线车道。
- 流程 `erp.express.walkin-choice`（`scripts/flows/erp_express_walkin_choice.py`）：散客按名称认到 13 个 0 税号的档 + 新物料 →
  预检答完 → 提交 → 推送排出写账件、不停在要人选。
- 流程两格入口：网页表单（`api.preflight` → `sales.entry.post`）与 LINE 收单（散客 `@any` → 「全部新建并出库」→ `intake.save_card`）。
- 表单里的两种小分叉（选了无税号客户但识别读出税号；散客 + 有税号未建档）各有一条单测。

## 线上已被这个缺陷卡住的单怎么找（只读）

ERP 采购 / 销售单（`ERP Sales Document`、`Purchase Document`）：`ledger_state = 'held'` 且 `ledger_reason LIKE 'choice_needed:%'`，
且 `Pearnly CC Job` 里没有 `source_doctype` / `source_name` 指向它的件；`ledger_needed` 里的 `subject` 是 13 位税号开头
（`sales|<13 位>|…` / `purchase|<13 位>|…`），同公司 `ERP Express Choice` 里却只有 `…|name:<名称>|…` 的同品名答案的，基本就是这一类。
处理：单据页（或 LINE「编辑」打开的页面）重答一次即排件；不读旧键兜底（主会话 12-02 定）。

## 同批两个小现象（12-02 真机 04v / 04t，主会话定这批一起做）

- 物料题（打字查）预选「新建」时快捷按钮露出「__new__」：`line_ask._snapshot` 补进去的预选项按选项同一规则取标签（`guide.option.new`）。
- 存货科目组题在 LINE 上没有题目：LINE 题目取 `guide.q.<kind>`，没有就退回项名。按类补齐 11 个没有题目词条的题
  （department、exempt_mode、mrerp_default、mrerp_menu、operator_dialog、operator_form、posting_kind、receipt、refund、
  stock_group、vat_registered），四语照 CC 前端 `precheck.kind` 现有叫法。新增词条 11 条，`check-copy` 拦截 0。

## B1：LINE 结果里「要人选」的原因（改已有文案，待用户点头；单独一个提交，不同意整笔拿掉）

改动点：`integrations/line_cards.result` → `choice_reason` 只在 `ledger_state = held` 且原因 `choice_needed:*` 时，把原因从
「待处理」换成「待选择」+ 要选的项（题目词条 + 项名，同一类最多列 3 个，多了「…」）；状态词（「失败」）与按钮【编辑】不变；
读不到要选的项时照旧。网页列表的「待处理」不动。全用现成词条（`guide.reason.held`、`guide.q.<kind>`），不新造状态词。

| 语言 | 改前 | 改后（例：两件新物料要选） |
| --- | --- | --- |
| 中文 | 失败 · 待处理 | 失败 · 待选择 · 物料 น้ำแข็งหลอด, ของใหม่ขายทดสอบ 1202C |
| 泰文 | ไม่สำเร็จ · รอดำเนินการ | ไม่สำเร็จ · ต้องเลือก · สินค้า น้ำแข็งหลอด, ของใหม่ขายทดสอบ 1202C |
| 英文 | Failed · Pending | Failed · Needs a choice · Product น้ำแข็งหลอด, ของใหม่ขายทดสอบ 1202C |
| 日文 | 失敗 · 保留中 | 失敗 · 選択待ち · 商品 น้ำแข็งหลอด, ของใหม่ขายทดสอบ 1202C |

用户 12-02 同意（原话「文案同意」，经主会话转达；给用户看的是「失败 · 待处理」→「失败 · 待选择 · 物料 <项名>」，按钮仍是「编辑」，
只在 choice_needed 时变，网页列表不动）。已登记 `scripts/i18n/copy-approved.tsv`（`pearnly_core:guide.reason.held`）。

## 真机记录（train-1202，C 窗口 12-02 做，经拼车窗口写入）

真机记录 | erp.line.postback.erp_save | 2026-12-02 | 075d7573b | 三星 SM-A146P · LINE · ERP-TEST · testerp 副本（测试机1） | 通过 | 散客 + 新物料「全部新建并出库」→ 存货科目组题有题目「存货科目组」、物料题快捷按钮「新建」（不露 __new__）→ 保存 → 排出 CC 任务并被领取；69EXP\NLTTEST 停在「失败 · Express 库存不足」（负库存规则，主会话判通过），69EXP\TEST 成功 HS0000020，账套读回一致
真机记录 | erp.line.postback.erp_cancel | 2026-12-02 | 075d7573b | 三星 SM-A146P · LINE · ERP-TEST · testerp 副本（测试机1） | 通过 | 出卡后「取消」→ 已取消；再点同卡「保存」只回已取消、未提交
真机记录 | cowork.line.postback.precheck | 2026-12-02 | 075d7573b | 三星 SM-A146P · LINE · Cowork-test · testcowork 副本（测试机1） | 通过 | 69EXP\NLTTEST 销项发票：出卡前一题一条消息，第二行题目名「账套」、按钮正常，答完出复核卡；69EXP\TEST 无题直接出卡；均取消未推送
