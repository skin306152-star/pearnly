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

## 7. 金标（549 份真读，甲骨文 gate 容器、评测密钥直连，$5.67）

base = 识别第三车（r1214car3gold，多页换成 r1214car3gold2）；new = 本分支（r1215void）。

**作废标记**：549 份共标出 12 张，全部是真的作废票：金标组 4 份（6901892、6901893、6901895、6901896）和 Express 组 6901915 里的 8 张同一客户作废税票。
其余 537 份（含付款章、收据、副本）一张都没标，没有误标。

**金标组 4 份作废样本**：原标「作废、不录」（decision cancelled_invoice_not_entered），按新口径改为「录」。新代码四份都读出：
- 四份都读出了单号与金额（6901895 除外，见下），都标了作废；
- 6901895 是糊照片，金标备注本来就写着金额读不出，这次金额也为空。

| 组 / 产品 | 印了的读错 | 真票被拒 | 非票据被录 | 备注 |
|---|---|---|---|---|
| 金标 215 / Cowork，原标 | 22/1273 → 28/1258 | 2 → 4 | 1 → 4 | 非票据被录 +3 是作废样本被录 |
| 金标 215 / Cowork，4 份改标 | 同上 | 6 → 4 | 1 → 0 | |
| 金标 215 / ERP，原标 | 106/1273 → 111/1258 | 2 → 4 | 6 → 9 | |
| 金标 215 / ERP，4 份改标 | 同上 | 6 → 4 | 6 → 5 | |
| Express 250 / Cowork | 4/1024 → 35/1088 | — | — | 32 格是 6901915（见下）；除去它 4 → 3 |
| Express 247 / ERP | 12/990 → 38/1038 | — | — | 同上 |
| 热敏 86 / 两产品 | 1/238 → 0/238 | 0 → 0 | — | |

- **Express 组 6901915**：8 张盖作废章的销售税票（与线上案例同一客户、同一版式）。
  - 改前 8 张都没读出（判非票据）；改后 8 张都读出，并都标作废。
  - Express 账上这 8 张已原生作废、金额清 0，所以「票面 286.76 vs 账上 0」被打分工具记成读错，「客户分店 00002 vs 00000」同理。这正是想要的结果。
- **「原来对、改后错」**（两产品同一份读法，所以相同）：
  - 作废样本 4 份；
  - 2 份真票被拒，都是读法波动：
    - 6700542 是社保工伤基金缴费通知，main 基线 r1214basegold 也判了不录；
    - 6901074 是 3 页文件，第三车第一遍同样判成转账凭条，是补跑升级 Opus 才录的；
  - 字段 14 格，同组「原来错、改后对」7 格。字段这 14 格都不在作废票上，标记相关代码碰不到它们。
  - 第三车同口径是 11 格对 18 格，方向相反、量级相同，按读法波动看。
- 每页成本：金标 ฿0.299 → ฿0.296；Express ฿0.164 → ฿0.146。

## 8. 真实入口点验（12-15，测试机 1，合并头 pearnly/ocr-party-void-1215 cdb5ea270）

识别只给评测密钥本机直连，不经甲骨文生产服务。样本全是自造票面，不用真实客户票面。

| 入口 | 样本 | 结果 |
|---|---|---|
| Cowork 网页上传 | 3 张带章（红框章、斜印、手写）+ 1 张「จ่ายแล้ว」反例 | 4 张都出票，复核页没有新文字；存档里 3 张带章的有内部标记，反例没有；备注都为空 |
| Cowork 网页提交 | 带章税票，对方是测试账套已有供应商 | **没成**：报「目录证据无效，请刷新后重新选择」（见下） |
| ERP 网页采购上传 | VOID 章 | 照常进编辑页，字段与票面一致，没有新文字；没提交 |
| ERP LINE（三星） | 整页划叉 + ยกเลิก | 依次问公司、供应商、已付 / 未付，问完出卡，保存「成功」 |
| Cowork LINE（三星） | 带章税票 | 依次问科目、记账方式、现 / 赊，问完出卡，保存「成功」，写进测试账套 70EXP\TEST 为一张进货单；推送记录 success、读回 ok，载荷不带标记 |
| 文件夹定时任务 | 电子 PDF：E1 章是图片，E2 文字层里有作废字样 | 没测到（时间），排在下次补 |

**网页提交那句「目录证据无效」**：
- 出处：`targets/freeze.py` 冻结推送目标时，所选账套的根目录得不到当前目录证据的证明，就抛 `catalog_refresh_invalid`。
  证据来源三处：目录快照、CC 上报的账套根、LINE 已核过的选择；原因码三种：frozen_root_missing / mismatch / unproven。
- 这次记录只存了文案、没存原因码，判不出是哪一种。
- 当时的情况：
  - 测试租户刚按 REFRESH 从线上重导；
  - 网页上传时没在页面选推送目标，沿用的是导入数据里线上留下的上次选择；
  - 同一份账套经 LINE「上次使用」（走已核过的选择那条路）写入成功，说明连接与账套本身可用。
- 所以判为重导后的测试环境状态，但**没有证实**。线上用户在 CC 换了账套目录、或目录重读后用旧选择提交，也可能遇到这句：
  - 文案让「刷新后重新选择」；
  - 网页上提交时能不能就地重选、会不会无从下手，没核。

**定因与修法（12-15 接手窗口 opv-merge-next，main 原有问题）**：
- 测试环境只读核（testcowork 副本，4 次查询）：连接配置里**没有**旧账套名单；目录 495 本都带程序目录，逐本跑冻结 **495 本全过**。
  记着这句的票只有一张（14:47），票上推送连接、账套都是空的。
- 真正的触发：**提交没带账套键** → 证据校验回 `selection_invalid`，借用 `catalog_refresh_invalid` 的码 → 出这句。
  网页提交只对去向记成 Express / MR.ERP 的票拦「请先选择年度和账套」（9-27 `f9152f1b1` 起），「仅识别」等没记去向的票空键发出去；
  同一张单经 LINE 保存带了「上次使用」的账套键，所以成功。MR.ERP 同样空键会落到连接默认账套 6:1（违反 12-01「写账必须带明确账套」）。
- 潜在的第二条（这次没触发，同批修掉）：池化（10-15 `38773dba8`，多台电脑第 2 批）后心跳不再写连接配置，配置里旧账套名单只剩残留，
  目录证据却仍优先拿它的程序目录；那份名单与登记的写法不一（换电脑、重装 CC、程序目录搬家、重导）时每次提交 `root_mismatch`。
- 修法：
  1. 推送准备（`push/application/service.prepare`）：Express / MR.ERP 没带账套键一律先拦，回已有文案「请先选择年度和账套」；
  2. 网页提交按要推往的连接判，不只看票上记的去向；
  3. `connections/model.pool_config` 读 Express 配置时去掉池化前的旧账套名单（`reported_account_sets`、`account_sets_seen_at`），
     目录证据、冻结、选项兜底只认池目录（登记 / 目录快照）的程序目录；数据不改、不迁移（连接设置一保存就整份替换掉）。
- 用例：`tests/test_cowork_express_account_sets.py::LegacyListAndMissingKey`（换电脑 / 目录搬家 / 重导 / 两种写法无名单都能冻结；
  目录没有程序目录照旧拒；空键在冻结与 MR.ERP 之前拦；网页按连接拦）。两种写法由各台电脑自己的写法写，已有用例
  `test_two_computers_mapping_one_share_as_different_drives_are_one_account_set`、`test_each_computer_writes_with_its_own_spelling`。
- 闭环（主会话 12-15 定「做」）：编辑页「提交」遇到没记账套的票，当场弹「新建录入」同一个弹窗（`intake-choices.js` 的 `account_only`，
  同一份字段声明：以后加的格，例如在途的「部门」，自然跟上；这批票已有的进项 / 销项、入账方式不问）。票上记了连接就锁住那条
  （不一定是主连接，`targets.state(fixed)`）；没记连接时摆 ERP 卡（不含仅识别、自动录入规则）。同一条连接（没定连接的算一组）一次
  提交只问一次；选完「继续」这一下就推出去，去向由账本投影抄到票上（`push_state.mirror`：推成 / 排队 / 停在要人处理都记，推不成票不变，
  同 CC 待处理 `choose_account_set`）。关掉弹窗 = 这一组不推、票不变。一批里已记账套的票照旧按票上的推，不受影响。
  不新增文案（弹窗标题用现有的「账套」）。票上记的连接已停用 / 不在了：当没记连接处理，摆 ERP 卡让人就地重选，推成后去向改记成选的那条。
  选 MR.ERP 时不问付款方式：编辑页本身有这一格，没填走现有默认路由，同别的入口进来的票。「仅识别」的票编辑页是「导出」（9-26 口径：识别后导出、不推送），不在此列；它们之后再推走 CC 待处理。
- `selection_invalid`（没选账套 / 连接类型不对）不再借「目录证据无效」的码，改回「此账套不可用」（`erp.account_set_unavailable`）。
- 流程用例 `cowork.intake.submit-pick-account`：LINE 传进来只记了连接 / 连接也没记 / 刷新页面后再提交 / 关掉弹窗，四张票。

同类核对（10 个入口各自从哪里取账套键与程序目录）：

| 入口 | 账套键 | 没键时 | 程序目录 | 这次 |
|---|---|---|---|---|
| Cowork 网页编辑页「提交」`intake-upload.js` | 票上 push_account_set → 本页新上传那一轮的选择 | 以前：只拦去向记成 ERP 的票，其余空键发出 → 目录证据无效；现在：当场弹窗选 | 池目录（目录快照登记根） | **修** |
| LINE 保存（含「上次使用」）`card_save.py` | 票上 push_account_set | 停下「请先选择年度和账套」 | 同上 | 不变 |
| CC 引导卡直写 / 代录 `assistant/tools._submit_one`、`operator_source` | 对话所选账套 / 公司种子 | needs_choice 卡片 | 同上 | 不变 |
| CC 对话与待处理里人点推送 `pending_api.choose_account_set` | 会计员选的 | 回「待选账套」 | 同上 | 不变 |
| 文件夹定时任务 `folder_intake/push.py` | 任务规则的账套 | 停下等人 | 同上 | 不变 |
| 自动推送扫描 `push/automation/sweep.py` | 判定出的账套 | choice_needed | 同上 | 不变 |
| 领单重核 `push/native/service.py` | 推送记录冻结的 account_key | — | 同上 | 不变 |
| 读回 `push/native/completion.py` 等 | 推送记录 | — | 电脑自己的写法（可达行） | 不变 |
| 推送准备（所有入口汇合）`push/application/service.prepare` | 调用方给的 | 以前：Express 目录证据无效、MR.ERP 落默认 6:1；现在：一律「请先选择年度和账套」 | 证据侧以前优先读连接配置里的旧名单，现在只认池目录 | **修** |
| ERP `express/prepare.py` 及 ERP 各入口 | `target.pick` 按公司与单据日期挑 | 停下：没有账套 / 同期几份在单据上选（用例 `test_cc_conversation_ledger_erp.py`、`test_erp_mrerp_direct.py::test_no_account_set_for_the_date_holds_without_importing`） | 同一行账套的 root | 一致，不改 |

两台电脑写法不同（一台 `S:\…`、一台 `\\服务器\…`）：选的、冻结的都是池里的规范键与登记根，与哪台电脑报的写法无关；领单时
交给那台电脑它自己的写法（`writable_reach`）。用例：`test_two_computers_mapping_one_share_as_different_drives_are_one_account_set`、
`test_each_computer_writes_with_its_own_spelling`、`test_2_a_remapped_drive_never_rebinds_a_registration`，本次加的
`LegacyListAndMissingKey`（换电脑 / 目录搬家 / 重导 / 两种写法无名单都能冻结）。

线上只读（主会话 12-15 跑 `prod-ro-root-mismatch.py`）：三个 Cowork 站连接配置都没有旧名单、不一致 0 本、票上记着这句原因的 0 张——线上没发生过。
MR.ERP 空键落默认账套是否写进过单：主会话 12-15 生产只读（`prod-ro-mrerp-default.py`）——三个 Cowork 站推往 MR.ERP 的推送记录都是 0 条，没有票被写进默认账套。
  - 已单列报主会话。

### 8.1 真机记录（三星，合并头）
真机记录 | erp.line.postback.precheck | 2026-12-15 | cdb5ea270 | 三星 SM-A146P + testerp 测试环境（测试机1，REFRESH 重导） | 通过 | ERP-TEST 发自造整页划叉 + ยกเลิก 的税票照片 → 选「采购录入」→ 选公司 mr.erp → 出卡前依次问「请选择供应商」（按票面识别 / 一般供应商 / 已有档）、「已付 / 未付」、「新物料」（全部只记账）→ 问完才出卡（14 行、合计 114,961.87、未付，没有新文字）→ 保存回「成功 · PE2569-000052」
真机记录 | cowork.line.postback.precheck | 2026-12-15 | cdb5ea270 | 三星 SM-A146P + testcowork 测试环境（测试机1，REFRESH 重导）+ 测试机1 CC | 通过 | Cowork-test 菜单「采购销售录入」→ Express → 上次使用 70EXP → 进项 → 发自造带「เอกสารยกเลิก」章的税票（对方为账套已有供应商）→ 出卡前依次问科目（推荐项排第一）、权责发生 / 收付实现、赊账 / 现金 → 问完才出卡（535.00，没有新文字）→ 保存回「成功 · RR691210-001」，推送记录 success、读回 ok；出卡前发的另一张照片停在科目题上没答、没写
