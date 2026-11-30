# CC 补齐 ERP · P3：手工新建、修改（作废重开）、共用复核卡加行 / 删行（2026-11-30）

分支 `pearnly/cc-erp-documents-manual`，基 `origin/pearnly/cc-erp-documents-void-print` @192edf0d2（P2 合入 main 后变基一次）。
评估：[单据与往来类](2026-11-30-cc-erp-parity-docs.md) P3（在 `pearnly/cc-erp-party-guide`）；主会话 11-30 审定三块范围。

## 做了什么

1. **共用复核卡加一行 / 删一行**（共用件 `write-precheck`、`assistant`）
   - 契约 `pearnly_core/write_precheck/review.py`：`edit` 多两个操作 `lines.add`（末尾加空行）、`lines.<行>.remove`（删那一行），
     与改一格同形（纯函数，回新票面与新标记）；`line_op` 认这两个操作。
   - 前端 `guide-review.tsx`：产品在行的 `editable` 里给了 `lines.add` 就在明细末尾出「添加」（Plus 图标），给了 `lines.<行>.remove`
     就在那一行说明格右边出删除（Trash 图标，读屏名「删除」）；调同一个 `guide_edit`。词用已有的 `co.add`、`t("delete")`，不加新文案。
   - ERP（`express/guide_documents.py`）：加行默认「数量 1、单价 0」（同网页新明细），每行的选择（`line_choices`）跟着对齐——加的行还没名称
     不选不问，写了名称按识别时同一个预选（`line_memory.suggest`）补上，删的行选择一起删；判定卡的行题按新的行问。
     LINE 收单的 `integrations/line_items.py` 不改（对齐写在 CC 引导模块里，只读调它的取选择 / 对方 / 预填仓）。
   - Cowork（`assistant/guide_documents.py`）：加行 / 删行写回单据主页、记改动（同改明细的格），改识别结果同样能用。
2. **手工新建**：「单据」卡加操作「新建」→ 方向（采购 / 销售）→ 确定 → 建一条没有文件的收单记录（`intake.receive_blank`：来源 cc、
   单据日期今天、销售先显示将分配的单号、付款同网页新建「已付、现金」）→ 交采购 / 销售引导 `run.start(at="fill")`。
3. **修改（采购作废重开）**：「单据」卡加操作「修改」→ 方向只有采购（网页销售没有「修改」）→ 只列同作废判据的单（已提交、还没写进账本、
   写账件没被电脑领走，`guide_pending.amendable`）→ 确定 → 一条记着原单的收单记录（新字段 `ERP LINE Intake.amends`，`intake.receive_amend`：
   票面从原单来，原单每行的物料 / 只记账、付款、仓库记成已定，判定卡不再问）→ 交采购引导 `at="fill"`。
   提交时（`intake.submit_chat` 同一个函数）：载荷 = 原单的网页表单等价载荷（`purchasing/amendment.form_payload`，`entry.post` 读的单头键与
   每行 `LINE_FIELDS`，附件空：原单凭据由 `_post` 带过去）**只覆盖复核卡上改过的格**（单号、对方、税号、分店、日期，行的说明 / 数量 / 单价；
   删掉的行不带，加的行按卡上那行的选择补），`entry.post(amended_from=原单)` = 网页「修改」同一个调用；来源沿用原单；提交那一刻再按作废判据核原单，
   这期间写进了账本的不改（原句「此单据已不可用」）。改了对方的不再挂原供应商档，按改后的税号 / 名称认或新建（同新录入）。
4. **引擎 `at="fill"`**（共用件 `assistant`，`pearnly_core/assistant/guide/documents.py` + `run.py`）：交进来的单先在复核卡上填票面——不判定
   （空白票判不出写账项）、复核卡列交进来的全部单、主按钮叫「确定」；确定时不写，把这次改成从判定接着走（出判定卡 → 复核 →「写入」）；
   写不进账本的格还空着的不放过去。ERP 的手工新建 / 修改票没有对方（采购）或没有一行有名称的明细时也算挡（网页入账函数这两样必填）。
   交接原设想「复核卡填票面 → 判定卡」引擎原来不支持（交进来的单先判定），所以加这一档；`at=asking / review` 原有行为不变。

## 闭环口径（流程里断言的应有状态）

- 新建：收单记录没有文件、来源 cc、已提交出采购单；**网页采购列表里有它、已提交**，单号 / 供应商 / 行与卡上填的一致；**网页「作废」同一个函数作废得了**。
- 修改：原单已作废（作废原因「修改」）；新单已提交、`corrected_from` = 原单、来源同原单、付款同原单；**行上的物料、分类、预扣税、仓库、入不入库与原单一致，
  只有改过的数量变了**；新单网页「作废」作废得了。
- Cowork 加删行：单据主页上的明细就是卡上留下的那一行，运行 done、照常推向本对话账套。

## 新增文案

无。操作名用已有 `New`、`Amend`（网页同词），按钮用已有「添加」「删除」「确定」。DocType 新字段标签用已有 `Amend`。

## 验证

（施工中，见下方更新）

## 真机清单（交主会话并进下次真机，本窗口不做）

1. **LINE 真机（合 main 前必须）**：本分支改了共用件 write-precheck（`review.py`），产品地图把它挂在 `cowork.line.postback.precheck`（device_only）。
   步骤照地图那一行：部署后在 testcowork（Cowork-test 官方号，三星 LINE）「发单据进 ERP」选 Express 测试账套 → 拍一张有新物料、要选对方 / 科目的票 →
   先问新物料 → 一题一题问 → 最后出卡 →「บันทึก」；答到一半再拍一张；题里点「ยกเลิก」；「仅识别」直接出卡。记录写进本文件：
   `真机记录 | cowork.line.postback.precheck | <日期> | <SHA> | <设备> | 通过 / …`。
2. **测试机 Express 真写**（TEST 账套，先问主会话占用测试机；避开 NLT6010018，另选客户、新建单据）：
   - CC 直写对话「单据」→ 新建 → 采购：填单号、供应商（另选测试供应商）、一行物料 → 判定卡 → 写入 → Express 里读回这张 RR / HP；
   - 同样新建 → 销售：另选客户 → 写入 → Express 读回；
   - 新建一张采购但别让电脑写（关 CC 桌面版或在电脑写之前）→「单据」→ 修改这张 → 改数量 → 写入 → 新单写进 Express、原单不写（原单排队件已撤）。
