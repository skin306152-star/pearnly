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

## 四、真机记录

真机记录 | cowork.line.postback.cowork_save | 2026-12-19 | 552d277e8 | 三星 SM-A146P · Cowork-test + CC 1.12.43（e2ecowork） | 通过 | 69EXP\TEST · 销项 · 不记部门，SL-6912-1921：客户档选 ZC5B → 物料题「全部新建物料」→ 允许负库存「是」→ 仓库题选 คลังสำนักงานใหญ่ → 出卡（卡顶列答过的四项，付款「现金」）→ 点「保存」→「成功 · HS0000185」；推送记录 success、verify_state ok；读回 STMAS「สินค้าทดสอบ ZC5B」PN00079 NEGALLOW = Y（device-line-2；8d3379ed7 上 device-1219 那次只到卡片、写入没测到）
真机记录 | cowork.line.postback.cowork_cancel | 2026-12-19 | 8d3379ed7 | 三星 SM-A146P · Cowork-test | 通过 | PU-6912-1909 出卡 → 点「取消」回「已取消」→ 再点「取消」「保存」都回「已取消」；testcowork 无这张的录入记录、什么都没推（device-1219）
真机记录 | erp.line.postback.erp_save | 2026-12-19 | 8d3379ed7 | 三星 SM-A146P · ERP-TEST | 通过 | 采购录入 · 上传识别 · Pearnly · 按票面 · 未付，PU-6912-1911：物料题「全部只记账」→ 科目题（打 52-02 选 1）→ 出卡、「保存」在「编辑」上方 → 点「保存」→「成功 · RR691219-001」（测试机 2 CC 写进 69EXP\TEST），再点只回同一句；网页采购列表新单 PE2569-000059。销售服务单「服务税口径」列项那半没测到（device-1219）
真机记录 | erp.line.postback.erp_cancel | 2026-12-19 | 8d3379ed7 | 三星 SM-A146P · ERP-TEST | 通过 | PU-6912-1910 出卡 →「取消」回「已取消」→「保存」仍回「已取消」→「编辑」打开网页「未找到 · 该单据已不可用」，采购列表无新单（device-1219）
真机记录 | erp.line.menu.manual | 2026-12-19 | 8d3379ed7 | 三星 SM-A146P · ERP-TEST（手机中文） | 通过 | 富菜单「使用手册」→「选择一项继续 / 1 收款录入」+ 1 个快捷按钮 → 点它回三个主题 + 3 个快捷按钮 → 逐个打开 YouTube ตอนที่ 9 / 10 / 11。只测了手机中文界面：泰 / 英 / 日三种手机语言与「收款答到一半点手册」没测到（device-1219）
真机记录 | dms.line.menu.manual | 2026-12-19 | 45f22ad11 | 三星 SM-A146P · DMS-TEST（testdms 测试环境） | 通过 | 菜单态打「6」→ 一条文字「选择一个主题播放教程视频 / 1 首次设置 / 2 建立客户资料 / 3 新建订车单」+ 3 个快捷按钮，无卡片 → 逐个点开 YouTube 是 DMS ตอนที่ 1 / 2 / 3；订车逐问中途点菜单卡「使用手册」→ 出主题，之后订车那题照常重出、点答后接着问车型。没测到：泰 / 英 / 日（LINE 报的语言跟手机系统语言走，今晚不改系统语言）、10 月旧聊天的 6.x 按钮。；用户 12-19 定 DMS 真机不再测
真机记录 | cowork.cc.action.guide-menu | 2026-12-20 | fc7e8ba0b | 测试机 1 · CC 1.12.45 · e2ecowork@testcowork | 通过 | 新建不选公司 → 更多无「公司资料」「预扣税」；选 Pearnly → 有「公司资料」→ 添加笔记 → 复核 → 写入「成功」；没挂公司的旧对话（A5-6912-1901）更多无公司资料。预扣税不在菜单是 e2ecowork 无 Cowork Tax Filing 角色
真机记录 | erp.cc.action.guide-menu | 2026-12-20 | fc7e8ba0b | 测试机 2 · CC 1.12.45 · e2eerp@testerp | 通过 | 选 Pearnly 更多有「公司资料」；不选公司更多无公司资料、「添加公司」在
真机记录 | cowork.cc.action.guide-run | 2026-12-20 | 3691a4156 | 测试机 1 · CC 1.12.45 · e2ecowork · Pearnly 69EXP\TEST | 通过 | 引导卡费用科目「其他」：默认下拉 5 字头在前；打「53」编码开头在前；只打字提交灰；选中后写入 RR691220-001
真机记录 | cowork.cc.operator.precheck | 2026-12-20 | 3691a4156 | 测试机 1 · CC 1.12.45 · e2ecowork · Pearnly 69EXP\TEST | 通过 | 代录开始卡费用科目「其他」+ 结果卡：代录开始卡科目「其他」默认 5 字头在前；写入 RR0000648，结果卡「成功」无第二轮
真机记录 | cowork.cc.action.guide-run | 2026-12-20 | 3691a4156 | 测试机 1 · CC 1.12.45 · e2ecowork · Pearnly 69EXP\TEST | 通过 | 票面无付款条件 → 付款题列赊账 / 现金两项（Cowork Express 付款口径）
真机记录 | erp.cc.action.guide-run | 2026-12-20 | c776dce07 | 测试机 1 + 测试机 2 · CC 1.12.46 · e2eerp · Pearnly \\<ACCSRV>…69exp\test | 通过 | ERP 直写采购「新建并入库」：「新建并入库」→ 入库仓题 → 提交直接复核，不再补出无出路的 Express 物料题；写入 RR691220-002（STCRD LOCCOD 01）/ RR691220-003（选第 2 仓，LOCCOD 02），按人选的仓写，测试机 2 两份账套键不少问仓、不按默认仓
真机记录 | erp.cc.action.guide-run | 2026-12-20 | 28af0fcd1 | 测试机 1 · CC 1.12.46 · e2eerp · นิว ลิงค์ NLTTEST | 通过 | >12 项仓库题前 4 项 + 其他：直写销售与代录开始卡仓库题都只列 4 项 +「其他」；「其他」打「VAN」出候选，只打字下一步灰；选中后鼠标点下一步交上，付款题 5 项全列，到复核
真机记录 | cowork.desk.pearnly-intake | 2026-12-20 | 28af0fcd1 | 三星 SM-A146P · Chrome · testcowork /desk/pearnly-intake | 通过 | 弹窗下拉空间不够时向上展开：新建录入 → Express → 70EXP 9.ข้อมูลทดสอบ → ซื้อ → 点「แผนก」：列表在输入框上方展开，键盘弹起后整张可见、能滚、选中 07 · กรุงไทย 生效（电脑尺寸由 device-1220-b 测）
真机记录 | cowork.cc.operator.submit | 2026-12-20 | 28af0fcd1 | 测试机 1 · CC 1.12.46 · e2ecowork · มานะชัย 70EXP\TEST | 通过 | 代录四种单不记部门 · 一张开始卡：HP0000158 / HS0000070 / IV0000059 / RR0000063 都只一张开始卡、结果卡成功，读回 APTRN / ARTRN / ISVAT DEPCOD 全空；代录 HS / IV YOUREF = 票号、ISVAT.REFNUM = 本单号（YOUREF 完整复验见 device-1220-b）
真机记录 | erp.cc.operator.submit | 2026-12-20 | 28af0fcd1 + CC 1.12.48 | 测试机 1 · e2eerp · ERP 代录 · นิว ลิงค์ NLTTEST | 通过 | 记住的单据簿开错窗口退回重问，未最大化布局：记住 OTHER-IO → 开错 → 退回「单据菜单 · IV」题，候选无 OTHER-IO，批次 reason=menu_choice、无 AI 调用；选前 ARTRN 748 / STCRD 993 不变（不占号）；选 STOCK-CP-IV 同一张接着录。（之后 item_missing 作废 IV2300005 是线上既有问题，另记）
真机记录 | cowork.cc.operator.submit | 2026-12-20 | 28af0fcd1 + CC 1.12.48 | 测试机 1 · 70 窗口 70EXP\TEST · Cowork 代录 | 通过 | 开工前用户手开的半张单不被关：手开 IV**NEW**（客户 001、อ้างอิง HALF220，未存，子窗口未最大化）→ 代录 HP-6912-2002 写成 HP0000159 → 半单原样在、没被关、没弹 1312；ARTRN 前后 122
真机记录 | dms.line.stock-report | 2026-12-20 | 75536961f | 三星 SM-A146P · DMS-TEST 官方号 · testdms 测试环境副本（操作员临时用 dmstest） | 通过 | 菜单卡 5 → 1 库存停放报表 → 全部：汇总图 8 行合计 9 台，与 DMS 网页原生导出逐行一致；卡「9 台 · 下载文件」；下载页 4 个文件，三星下载后原件 Excel 7,748 B 与网页导出同大小。没测到：空车 / 未分配团队两个范围、超过 5 条翻页（这条报表不走翻页）
真机记录 | cowork.desk.pearnly-intake | 2026-12-20 | c776dce07 | 本机无头 Chromium 1280 宽 · e2ecowork@testcowork（测试环境） | 通过 | 新建录入 → Express ในเครื่อง → 69EXP\TEST → ซื้อ →「แผนก」194 项：高 600 / 650 / 700 列表在输入框上方、整张可见、可滚到底，鼠标选第 4 项值 0022 生效；高 1300 照旧向下（275d728be 弹窗下拉向上展开，device-1220-b）
真机记录 | erp.cc.action.guide-menu | 2026-12-20 | 28af0fcd1 | 本机无头 Chromium（网页 CC，e2eerp）+ 测试机 2 CC 1.12.46（walk1210p@testerp） | 通过 | 新建页不选公司 →「更多」无「公司资料」；选 บริษัท Pearnly → 出「ข้อมูลบริษัท」；只开菜单（网页那次在 fc7e8ba0b，测试机 2 那次在 28af0fcd1；device-1220-b）
真机记录 | cowork.cc.operator.submit | 2026-12-20 | 75536961f | 测试机 2 · CC 1.12.48 · e2ecowork@testcowork · 直写采购 · มานะชัย · 70EXP\TEST（执行电脑未单独核） | 通过 | 新供应商先写 RR691220-001（53-03-02-00），紧接着同供应商第二张卡：部门不记 → 科目「其他」搜 53 选 53-01-03-00 → 等 50 秒提交 → 不回第 1 题 → RR691220-002 GLJNLIT 费用行 = 53-01-03-00、APTRN.DEPCOD 空；第三张选 53-01-01-00 → RR691220-003 = 53-01-01-00（换科目修复，device-1220-b）
真机记录 | cowork.desk.pearnly-intake.action.cowork.folder.new | 2026-12-20 | c776dce07 | 本机无头 Chromium 1280 宽 + Pixel 7 390 宽触屏 · e2ecowork@testcowork | 通过 | 定时任务新建 →「เวลาทำงาน」48 项：电脑高 900 / 600 向上、1400 向下，鼠标选中 02:30 生效；手机 390×844、390×520（键盘弹起）向上且整张可见；没保存（device-1220-b）
真机记录 | erp.desk.pearnly-products | 2026-12-20 | c776dce07 | 本机无头 Chromium 1280 宽 + 390×844 · e2eerp@testerp | 通过 | 新建物料「หมวดหมู่」高 330 向上、900 / 1400 向下；期初表格「仓库」行内格高 900 / 560 向上、1400 向下、手机向上（Pearnly 是 Express 公司不出期初表，只在页面内存把当前公司视作非 Express 测下拉位置，真实非 Express 公司入口没测到）；没保存（device-1220-b）
真机记录 | erp.desk.pearnly-stock-in | 2026-12-20 | c776dce07 | 本机无头 Chromium 1280 宽 · e2eerp@testerp | 通过 | 新建入库「用途」高 560 向上、900 / 1400 向下，整张可见；没保存（device-1220-b）
真机记录 | erp.desk.pearnly-stock-transfer | 2026-12-20 | c776dce07 | 本机无头 Chromium 1280 宽，假摄像头 · e2eerp@testerp | 通过 | 新建调拨「สินค้า」Link 12 项：高 560 向上、900 / 1400 向下；物料格右侧扫码按钮 → 叠出「สแกนโค้ด」、画面 1920×1080 在播 → 关掉后相机流停、调拨弹窗还在；没读码、没保存（device-1220-b）
真机记录 | erp.desk.pearnly-suppliers | 2026-12-20 | c776dce07 | 本机无头 Chromium 1280 宽 + 390×844 · e2eerp@testerp | 通过 | 新建供应商「分支类型」高 380 向上、900 / 1400 / 手机向下（放得下）；没保存（device-1220-b）
真机记录 | erp.cc.action.guide-run | 2026-12-20 | 28af0fcd1 | 测试机 2 上的 CC 1.12.46 卡片（写入执行电脑未核） · walk1210p@testerp · 直写采购 · Pearnly · \\<ACCSRV>…69exp\test | 通过 | CA-6912-2101（已有 ERP 物料 TRMB09、没挂 Express 码）：卡先问仓 → 选仓后同卡就地出 Express 物料题，有候选、能翻页、打「PN」能搜、末尾「新建」→ 选 PN00085 → 仓库答案没被清空、没回第 1 项 → 复核 → RR691220-004（STCRD PN00085 仓 01 ×2）；CA-6912-2102 只记账：卡由 3 项变 2 项，不问仓、不冒 Express 物料题 → RR691220-005（device-1220-b）
真机记录 | erp.cc.operator.submit | 2026-12-20 | 28af0fcd1 | 测试机 1 执行（CC 1.12.48，任务由测试机 2 上 walk1210p@testerp 发起，派发到 69EXP\TEST 唯一在线的执行电脑）· 代录 · Pearnly · 69EXP\TEST | 通过 | 代录销售 IV0000585 YOUREF = SI2569-000033、HS0000189 YOUREF = SI2569-000034（同直写口径：ERP 单号），ISVAT.REFNUM = 本单号；IV0000586 YOUREF = SI2569-000035（修前 IV0000582 YOUREF 空）（device-1220-b）
真机记录 | cowork.cc.action.guide-run | 2026-12-20 | 75536961f | 测试机 2 · CC 1.12.48 · e2ecowork@testcowork · 直写销售 · Pearnly · 69EXP\TEST2 | 通过 | 收入科目题「其他」默认 41-01 / 41-02 / 41-03 / 42-01 / 42-02（4 字头在前）、打「42」编码开头在前、只打字不选「下一步」灰；没写入（device-1220-b）
真机记录 | erp.cc.action.guide-run | 2026-12-20 | 75536961f | 测试机 2 · CC 1.12.48 · walk1210p@testerp · 直写采购 · Pearnly · 69EXP\TEST2 | 通过 | CA-6912-2108 只记账 → 复核 → RR691220-001 读回 APTRN / GLJNLIT 正确，testerp Error Log 无 offset-naive（e7ff0ece5 回归；老写法 read_at 那支没撞到，见没测到）（device-1220-b）
