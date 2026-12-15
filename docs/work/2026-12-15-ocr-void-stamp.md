# 盖作废章的票照常识别（2026-12-15）

分支 `pearnly/ocr-void-stamp-be86c1`，叠在识别第三车 `pearnly/ocr-car3-1215-2f16e8`（6b935ad93）之上。真实票面、样本与评测结果只在本机
`~/pearnly-devtools/ocr-void-1215/` 与甲骨文评测目录，不进仓库。

## 1. 现象与原因

- 线上一个租户的销售方向上传 3 页扫描 PDF：三页都是本公司开出的销售税票，版式与同日识别正常的 27 张相同，只是正中多了红字「เอกสารยกเลิก」。
  识别两次都判成非票据（`doc_kind=other_non_invoice`、notes「claude: no document starts on this page」），只读了一次 Haiku。
- 原因：共用识别提示词 `pearnly_core/claude_ocr/spec.py` 写明「documents marked cancelled (ยกเลิก / VOID)」算 not_invoice，
  other_non_invoice 的说明里也有「cancelled document」。10-17 随 Claude 路线（`5edbd5e43`，ADR-022）从评测 v2 提示词照搬，
  口径来自 10-02「作废单据……直接按非发票处理」（记忆 intake-no-post-ocr-hints）。
- 本机复现（6QAA 直连）：现有代码 3 页 → 0 张；同版式无章页 → 1 张；只删掉那半句 → 3 张都读出。

## 2. 口径变更：10-02 → 12-15

- 10-02 口径：作废单据按非发票处理，不录。
- 12-15 用户改口（原话）：「我能想到可靠的方案就是看到作废章的正常录……我不希望增加什么文案提示啥的，我只想业务逻辑闭环」。
- 业务闭环：票照常录、单号连续；用户自己在 Express 里点作废（原生作废只要一个按钮加一次确认，见第 6 节）。
- 12-15 中途评估过「识别出作废时出一道选择、按作废录」（乙）；用户定不做，原话：「把认出作废的机制取消掉……人工自己去第三方 erp 点作废」。
  看过本方案后拍板，原话：「定，就按这个来」——不出选择题、不加任何文案；作废标记只在内部用，让无人值守的自动推送停下、并保持备注干净。

## 3. 改动（主会话 12-15 批「加字段版」，只动提示词这一个变量）

| 位置 | 改动 |
|---|---|
| `claude_ocr/spec.py` | 作废从 not_invoice / other_non_invoice 的列举里去掉，改为「印着作废的照它本来的票种读，entry 与没章时相同」；每张票加必填布尔字段 `marked_cancelled`；要求不在 notes 里提作废；付款章 / 收讫章 / 副本章一律 false |
| `claude_ocr/segments.py` | 跨段续页（`_continue`）、一致性重读替换（`_put`）：哪一次认出作废，整张都带 |
| `claude_ocr/engine.py` | 升级后两次读法按字段合并（`combine`）：任一次认出就带 |
| Cowork `ocr/schema/invoice.py`、`ocr/execution/claude.py` | `ThaiInvoice.marked_cancelled`（默认 False，谷歌路线没有），Claude 结果照搬 |
| Cowork `ocr/pages.py` | 存档的页字段只在 True 时带这个键 |
| Cowork `ocr/grouping.py` | 多页并一张时，任一页带标记，整张就带 |
| Cowork `push/express/automation.py` | `void` 核对项：PDF 文字层有作废字样，或识别给了 `marked_cancelled` → C 类，交人 |

不显示、不进推送载荷、不进 Express 备注：复核页、CC 能改的字段清单（`assistant/tools.EDITABLE`）都没有这个键。
复核页保存时，只写回改过的格子（`intake-upload.js collect_into`），这个键原样保留。
没有在服务端「按存档恢复」：CC 合并原件后重读（`assistant/into_document.merge`）也走同一个保存入口，按存档恢复会用旧标记盖掉新的识别结果。

## 4. 同类核对

| 入口 / 同类 | 结论 |
|---|---|
| Cowork 网页录入、LINE、CC 引导卡 / 直写 / 代录 | 识别共用同一份读法：作废票照常出票，照常进复核，由人提交。已一致 |
| Cowork 文件夹定时任务 / 自动推送（无人值守） | `automation` 的 `void` 项判 C、停下：认出标记或文字层有字样都停。本次一起改。扫描件本来就因 `IMAGES_ALLOWED=False` 判 `image` 停下 |
| ERP 采购 / 销售（网页、LINE、CC） | 同一份读法，作废票照常出单进复核；ERP 没有无人值守写账路径，标记不往下带（有意不同：没有消费方） |
| DMS | 只用 Claude 读身份证（`ocr_id_card`），票据读法不经这份提示词。不涉及 |
| 谷歌路线（Cowork `ocr/engine/prompts.py`） | 提示词里本来就没有作废不录。不涉及；线上租户已全部走 Claude |
| 按租户选「录 / 不录」（`contracts/document_policy`） | 只管转账凭条、预扣税凭证，不涉及作废 |
| 识别后非票据标题规则（`ocr/validation/accounting.py`） | 本来就写明作废章不在其列。已一致 |
| 作废的报价单 / 转账凭条等本来不录的票种 | 照它原来的票种不录（「entry 与没章时相同」） |

## 5. 验证

- 单测：`tests/test_claude_ocr_segments.py`（提示词与字段结构、续页、重读、合并）、`tests/test_cowork_da_automation.py`（`void`）、
  `tests/test_cowork_invoice_grouping.py`（多页并一张）、`tests/test_claude_ocr_products.py`（Claude 结果 → Cowork 页）。
- 本机真读（6QAA 直连，本分支引擎）：
  - 作废原件 3 页 → 3 张，都标作废，notes 为空；作废单页 → 1 张；同版式无章 3 页 → 3 张，都没标。
  - 自造样本：3 种版式，每种 6 类作废标记（红章、斜印大字、手写体、整页划叉、VOID、CANCELLED）+ 4 类反例（PAID、จ่ายแล้ว、ได้รับเงินถูกต้องแล้ว、สำเนา / COPY）+ 原样，共 33 份 × 3 遍。
  - 结果 99 / 99 正确：作废的都读出且标作废；反例和原样都读出、都不标；notes 没有一处提到作废。
- 金标 549 份真读（甲骨文 gate 容器、评测密钥直连）：见第 7 节。

## 6. 原生作废记法（乙方案评估的依据；乙用户定不做，证据存档备用）

见 `~/pearnly-devtools/ocr-void-1215/定因与方案-1215.md` 第七节：
- Express 原生只有「先录、再在单上作废」一条路；作废后单头 C、金额清 0、销项税登记留行清 0，单号保留、不复用；
- 53 本真账里状态 C 的销货单有 1,368 张，作废行金额全部为 0；
- MR.ERP：源码里销货单没有「作废」状态，原生做法是删除（单头、明细、销项税登记、库存流水一起删），作废票在 MR.ERP 里由用户删除或不录。

## 7. 金标

（跑完补）
