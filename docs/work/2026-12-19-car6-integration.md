# 2026-12-19 集成车 car6（pearnly/car6-1219）

集成窗口 integ-1219 的任务记录。拼车顺序、各线证据与合入小表见本机 ~/pearnly-devtools/1219/（不入库）；本文件只留随代码走的部分。

## 一、拼车与接缝

| # | 线 | 拣入 | 冲突与合法 | 词条（core/Cowork/ERP） |
|---|---|---|---|---|
| 1 | 允许负库存 | 22 | 无 | 1268 / 2595 / 2474（+3 core） |
| 2 | CC 卡片车 1 | 7 | 无；assistant 前端 build 过 | 同上 |
| — | 推送 | ab329e177 | 公开扫描拦截 0 | |
| 3 | 7-11 缺口 | 11 | 载荷：集合 {…,24,25,26}、STOCK_NEGALLOW=25、SERVICE_CHOICE=26，上限测试拒 27（payload_contract / worker_payload_gate / operator_host / dbf_stock / dbf_receipt）；companion_contract 两个版本测试都留；choices.py apply_to_payload 两块都留、import 合并 | 1268 / 2596 / 2475 |
| 4 | 账套同步缺口 | 13 | intake-folders.js：service_vat 采购销售都显示 + 部门用 main 的 departments_web | 1269 / 2596 / 2475 |
| 5 | LINE 不推送 | 16 | core messages.tsv 两边都留；test_cowork_line_ask 打桩两边都留 | 1272 / 2596 / 2474 |
| 6 | LINE 选一个 | 5 + 回归测试 af45777b8 | **语义接缝**：main 提问重做（描述句 / 单据行 / choice.ask.* 标题 / 明细）× 选一个「选择{label}」第一行。合法：版式用提问重做，12 上限与打字查找用选一个；标题已是 choice.ask.* 不再套（防「选择选择商品」）。Cowork 选仓 = 描述句 + 单据行 + choice.ask.location + 选一个第二行；「选已有存货」用 _pick_question（旧词条 cowork.line.items.type 已删），「新建」仍先问允许负库存。shared-parts.toml line-more / line-outbox / line-pick 都留；cowork.toml where 两句合一 | 1280 / 2599 / 2476 |
| 7 | ERP LINE 选账套跟进 | 4 | line_collection / line_flow：保留 pick.ask / pick.results，账套按钮只放序号 | 同上 |
| 8 | 代录填部门格 | 2 | 无 | 1281 / 2599 / 2476 |


## 二、文案：Cowork LINE「商品 / 存货」统一成「物料」

用户 12-19 原话（主会话转达）：「统一成物料」——Cowork 的 LINE 里这几步的「商品」「存货」全部统一成「物料」（与 ERP、CC 一致），四语一起。
泰 / 英 / 日照 ERP 现有「物料」的译法：泰 สินค้า（不变）、英 item、日 品目（ERP 的 choice.why.erp_item、Choose the item、erp.line.items.pick 都用 品目）。
集成分支 pearnly/car6-1219。只改译文列与英文原文列，不改词条键与代码。

### 一、要改的 9 行

| # | 词条（文件 · 键） | 现文案 中 / 英 / 泰 / 日 | 新文案 中 / 英 / 泰 / 日 | 出现在哪一步 |
|---|---|---|---|---|
| 1 | core · `choice.ask.item` | 选择商品 / Select product / เลือกสินค้า / 商品を選択 | **选择物料 / Select item** / เลือกสินค้า（不变）/ **品目を選択** | Cowork LINE 识别后物料题第一行（`line/items.py:110`，共用出题器在 Cowork 侧的物料题标题） |
| 2 | core · `choice.why.item` | 账套里没有与票面品名对应的商品，请选择对应商品或新建。/ No product in this account set matches the name on the document. Select a product or create one. / ไม่พบสินค้าในชุดบัญชีที่ตรงกับชื่อในเอกสาร กรุณาเลือกสินค้าหรือสร้างใหม่ / 伝票の品名に一致する商品がありません。商品を選択するか新規作成してください。 | **账套里没有与票面品名对应的物料，请选择对应物料或新建。/ No item in this account set matches the name on the document. Select an item or create one.** / 泰不变 / **伝票の品名に一致する品目がありません。品目を選択するか新規作成してください。**（四语与 ERP `choice.why.erp_item` 逐字相同） | 物料题描述句（不能记费用的那种） |
| 3 | core · `choice.why.item_expense` | 账套里没有与票面品名对应的商品，请选择对应商品、新建或记为费用。/ No product … Select a product, create one, or record it as an expense. / 泰 … / 伝票の品名に一致する商品がありません。商品を選択、新規作成、または経費として計上してください。 | **…对应的物料，请选择对应物料、新建或记为费用。/ No item … Select an item, create one, or record it as an expense.** / 泰不变 / **…品目がありません。品目を選択、新規作成、または経費として計上してください。**（同 ERP `choice.why.erp_item_expense`） | 物料题描述句（可记费用的那种，Cowork LINE 第一条物料题就是这句） |
| 4 | core · `choice.why.location` | 此账套有多个仓库，请选择这一行商品的仓库。/ This account set has several warehouses. Select the warehouse for this line. / … คลังของสินค้ารายการนี้ / …この明細の倉庫を選択してください。 | **此账套有多个仓库，请选择这一行物料的仓库。** / 英泰日不变（本来就没有「商品」） | 选仓描述句（Cowork LINE 选仓、共用出题器的仓库题） |
| 5 | Cowork · `cowork.line.items.allNew` | 全部新建存货 / All new stock items / สร้างใหม่ทั้งหมด / すべて新規在庫品 | **全部新建物料 / All new items** / 泰不变 / **すべて新規品目** | 物料题按钮 |
| 6 | Cowork · `cowork.line.items.newOne` | 新建存货 / New stock item / สร้างสินค้าใหม่ / 新規在庫品 | **新建物料 / New item** / 泰不变 / **新規品目** | 逐项那步的按钮；答完卡上「答过的结果」也显示这个词（`items.py:279/289`） |
| 7 | Cowork · `cowork.line.items.pick` | 选已有存货 / Existing item / เลือกสินค้าที่มี / 既存の品目 | **选已有物料** / 英泰日不变（同 ERP `erp.line.items.pick`） | 逐项那步的按钮 |
| 8 | Cowork · `Choose the item`（无键行） | 选择存货 / Choose the item / เลือกสินค้า / 品目を選択 | **选择物料** / 英泰日不变（同 ERP 同句） | 点「选已有物料」后那条的第一行（`items.py:213`） |
| 9 | Cowork · `Type the item name or code to find it`（无键行） | 输入存货名称或编码查找 / … / พิมพ์ชื่อหรือรหัสสินค้าเพื่อค้นหา / 品目名またはコードを入力して検索 | **输入物料名称或编码查找** / 英泰日不变 | 账套物料多于 12 件时第二行 |

### 二、同类核对（同一键别处也在用：一起变）

| 键 | 除 Cowork LINE 外还在哪用 | 是否一起变 |
|---|---|---|
| `choice.ask.item` | 网页选择弹窗标题（`pearnly_core/public/desk/choice-dialog.js:13`，Cowork 提交 / 复核页的弹窗）；CC 卡片题名（`write_precheck/guide.py:104`，Cowork 的 CC 引导 / 代录卡） | **一起变**（同一键）。ERP 不受影响：ERP 写 Express 的物料题在 `express/prepare.py:261` 改用 `erp_item` 那组 |
| `choice.why.item` / `choice.why.item_expense` | 网页弹窗描述句、CC 卡左上角描述句（`question_context.prompt`，Cowork） | **一起变**；ERP 同上用 `erp_item` 那组，不受影响 |
| `choice.why.location` | 网页弹窗与 CC 卡的仓库题描述句，**Cowork 与 ERP 都用**（ERP 写 Express 的仓库题也走这句） | **一起变**，ERP 也变成「这一行物料的仓库」——与 ERP 本来的叫法一致 |
| `cowork.line.items.*`、两句无键行 | 只有 Cowork LINE（`line/items.py`） | — |

### 三、看了但不改（请确认）

- Cowork `cowork.choice.item`「存货」（Stock item）：文件夹任务的默认值标签（`folder_intake/briefs.py:154`，网页 / 文件夹任务，不在 LINE）。不在本次范围，未改；要不要一起改请定。
- 「存货科目组」（core `guide.q.stock_group`、Cowork 多处）：Express 会计科目组的专名，不改。
- 「服务或存货」（core `guide.q.posting_kind`、Cowork「请选择服务或存货」）：这里是「服务 vs 库存」的会计分类，不是品名叫法，不改；要改请定。
- ERP 已是「物料」的都不动。附带看到一个原有问题（不是本次引入、没改）：core `choice.ask.erp_item` 英文原文是「Select product (ERP)」，英文界面会原样显示带「(ERP)」。

### 四、check-copy 报告

改动提交后附（见 docs/work 记录同名一节）。

### check-copy --report 第 1 节（本次 9 行里报为改动的部分）

| 来源·键 | 角色 | 中文 旧 → 新 | English | ไทย | 日本語 | 标记 | 登记 |
|---|---|---|---|---|---|---|---|
| pearnly_core·choice.ask.item | 未知 | 选择商品 → 选择物料 | Select product → Select item | เลือกสินค้า | 商品を選択 → 品目を選択 | R-ALIGN | 未登记 |
| pearnly_core·choice.why.item | 未知 | 账套里没有与票面品名对应的商品，请选择对应商品或新建。 → 账套里没有与票面品名对应的物料，请选择对应物料或新建。 | No product in this account se… → No item in this account set matches the name on the document. Select an item or create one. | ไม่พบสินค้าในชุดบัญชีที่ตรงกับชื่อในเอกสาร กรุณาเลือกสินค้า… | 伝票の品名に一致する商品がありません。商品を選択するか新規… → 伝票の品名に一致する品目がありません。品目を選択するか新規作成してください。 | R-LEN↑ R-SENT R-ALIGN | 未登记 |
| pearnly_core·choice.why.item_expense | 未知 | 账套里没有与票面品名对应的商品，请选择对应商品、新建或记为… → 账套里没有与票面品名对应的物料，请选择对应物料、新建或记为费用。 | No product in this account se… → No item in this account set matches the name on the document. Select an item, create one, or record it as an expense. | ไม่พบสินค้าในชุดบัญชีที่ตรงกับชื่อในเอกสาร กรุณาเลือกสินค้า… | 伝票の品名に一致する商品がありません。商品を選択、新規作成… → 伝票の品名に一致する品目がありません。品目を選択、新規作成、または経費として計上してください。 | R-LEN↑ R-SENT R-ALIGN | 未登记 |
| pearnly_core·choice.why.location | 未知 | 此账套有多个仓库，请选择这一行商品的仓库。 → 此账套有多个仓库，请选择这一行物料的仓库。 | This account set has several warehouses. Select the warehou… | ชุดบัญชีนี้มีหลายคลัง กรุณาเลือกคลังของสินค้ารายการนี้ | この会計データには倉庫が複数あります。この明細の倉庫を選択してください。 | R-LEN↑ R-SENT R-ALIGN | 未登记 |
| pearnly_cowork·cowork.line.items.allNew | 未知 | 全部新建存货 → 全部新建物料 | All new stock items → All new items | สร้างใหม่ทั้งหมด | すべて新規在庫品 → すべて新規品目 | R-ALIGN | 未登记 |
| pearnly_cowork·cowork.line.items.newOne | 未知 | 新建存货 → 新建物料 | New stock item → New item | สร้างสินค้าใหม่ | 新規在庫品 → 新規品目 | R-ALIGN | 未登记 |
| pearnly_cowork·cowork.line.items.pick | 未知 | 选已有存货 → 选已有物料 | Existing item | เลือกสินค้าที่มี | 既存の品目 | R-ALIGN | 未登记 |
| pearnly_cowork·Choose the item | LINE | 选择存货 → 选择物料 | Choose the item | เลือกสินค้า | 品目を選択 | R-CHG | 2026-12-19 本记录 |

### 用户 12-19 一并同意的两处（主会话转达：「文案没问题」，并同意这两处）

| 来源·键 | 中文 旧 → 新 | English | ไทย | 日本語 | 用在 |
|---|---|---|---|---|---|
| pearnly_cowork·cowork.choice.item | 存货 → 物料 | Stock item → Item | สินค้าคงเหลือ（不变） | 在庫品目 → 品目 | Cowork 文件夹任务默认值标签（`folder_intake/briefs.py:154`） |
| pearnly_core·choice.ask.erp_item | 选择物料（不变） | Select product (ERP) → Select item | เลือกสินค้า（不变） | 商品を選択（不变） | ERP 物料题题名（网页弹窗、CC 卡、LINE）；代码只按键引用，无调用方用英文原文 |

「存货科目组」「服务或存货」不改。

## 三、文案：CC 网页（frontend/assistant）「商品 / 存货」统一成「物料」

用户 12-19 看过清单（~/pearnly-devtools/1219/文案清单-CC网页统一物料-1219.md）后回「可以」（主会话转达）：清单 6 条 + 组件库展示页示例 2 处 + 服务端 core `operator.report.reason.item_missing`；「免税商品写法」（exempt_mode，网页与服务端）不改。泰不变、英 item、日 品目。

check-copy --report 第 1 节：

| 来源·键 | 角色 | 中文 旧 → 新 | English | ไทย | 日本語 | 标记 | 登记 |
|---|---|---|---|---|---|---|---|
| assistant·COMPANY.kind.item | 未知 | 存货 → 物料 | Stock item → Item | สินค้าคงเหลือ | 在庫品目 → 品目 | R-ALIGN | 未登记 |
| assistant·OPERATOR.kind.item | 未知 | 商品 → 物料 | Items | สินค้า | 商品 → 品目 | R-ALIGN | 未登记 |
| assistant·OPERATOR.option.newItem | 未知 | 库存（新建） → 新建物料 | New stock item → New item | สินค้าคงคลัง (สร้างใหม่) | 在庫（新規作成） → 新規品目 | R-ALIGN | 未登记 |
| assistant·OPERATOR.precheck.kind.item | 未知 | 存货 → 物料 | Stock item → Item | สินค้า | 在庫品目 → 品目 | R-ALIGN | 未登记 |
| assistant·OPERATOR.reason.item_missing | 出错 | Express 中没有此商品 → Express 中没有此物料 | Item not in Express | ไม่มีสินค้านี้ใน Express | Express にこの商品がありません → Express にこの品目がありません | R-ALIGN | 未登记 |
| pearnly_core·operator.report.reason.item_missing | 出错 | Express 中没有此商品 → Express 中没有此物料 | Item not in Express | ไม่มีสินค้านี้ใน Express | Express に商品がありません → Express に品目がありません | R-ALIGN | 未登记 |
