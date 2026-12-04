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
   复核卡上**加一行 / 删一行**之后这次也转成先填票面：新行填到一半就会判出新题（物料、入不入账），原来会立刻跳回题卡打断人；
   现在填完点「确定」再问。改一格照旧留在复核（Cowork 改识别结果、ERP 改票面的原有走法不变）。确定时只要有一张能写就往下走，
   写不进账本的那几张照旧在写入时留下。主会话 11-30 认可；接缝约定文件已登记，库存第 2 期要「先填后判」复用这一档。

## 闭环口径（流程里断言的应有状态）

- 新建：收单记录没有文件、来源 cc、已提交出采购单；**网页采购列表里有它、已提交**，单号 / 供应商 / 行与卡上填的一致；**网页「作废」同一个函数作废得了**。
- 修改：原单已作废（作废原因「修改」）；新单已提交、`corrected_from` = 原单、来源同原单、付款同原单；**行上的物料、分类、预扣税、仓库、入不入库与原单一致，
  只有改过的数量变了**；新单网页「作废」作废得了。
- Cowork 加删行：单据主页上的明细就是卡上留下的那一行；加删行后主按钮变「确定」，确定后判定卡问新行的入账方式，答完回到复核。
  **写入一步没测到**：实验账套 T.8 没报记账画像，引导里带明细的 Cowork 票答了「入账方式」仍按预选留下（Cowork 既有走法 `precheck_source._goods_item` 的 A4 分支，
  已记进共享笔记「已知问题与结论」，主会话 11-30 定不在 P3 修、交接待排）；不带明细的 Cowork 票写入由 `cowork.cc.guide.purchase` 守住。

## 新增文案

无。操作名用已有 `New`、`Amend`（网页同词），按钮用已有「添加」「删除」「确定」。DocType 新字段标签用已有 `Amend`。

## 验证

| 层 | 内容 | 结果 |
|---|---|---|
| 离线 | 新 `tests/test_erp_documents_manual.py`（空白票、修改记录、只覆盖改过的格、物料 / 分类 / 预扣税 / 仓库不丢、改对方不挂旧档、提交时原单写进账本不改、单号按字比、走网页修改入口）；`test_review_card` 加删行；`test_erp_guide_documents` 加删行与行选择对齐、手工票缺对方 / 明细挡住；`test_cowork_guide_documents` 加删行；`test_cc_guide_documents` 先填票面（主路径、取消 / 停止 / 重开、加删行转先填、asking / review 不变）；`test_erp_pending_guide` 新建 / 修改 | 全部通过 |
| 本地全闸门 | `gate.sh` | 首跑 3 处（修改须走网页入口 `_fresh`、新测试接进 CI、识别标记源码断言），已修；终跑见交接 |
| 候选离线 | `cand-local.sh offline` | 首跑 1 处（`amends` 未归类兄弟记录字段），已修；终跑见交接 |
| 页面流程 | 自己的栈 pearnly-p3-lab（4cf33c102，电脑 + 手机） | 新 3 条 + 连带回归 `cowork.cc.guide.purchase / sales / documents / pending / purchase-composer`、`erp.cc.guide.purchase / sales / pending / documents / documents-delete / documents-void / documents-print / documents-edit / operator-purchase` 共 34 格全部通过 |
| 真机 | 见下方真机清单 | 未做（交主会话） |

共用件连带回归（`check-impact.py`：write-precheck 10 个入口、assistant 13 个入口）：CC 引导卡相关入口由上面 34 格实测通过；
LINE 出卡前问题（`erp.line.precheck-questions`、`cowork.line.precheck-questions`）、`erp.cc.write`、`erp.cc.pos-day`、代录会话 / 实操对话等没测到——
原因：本次只改复核卡的加删行与引导引擎的先填票面，不经 LINE 出题器、写账准备与代录会话；LINE 那条按地图要真机，见真机清单 1。

## code-review（medium）

| 发现 | 真问题 | 修了 | 耗时 |
|---|---|---|---|
| 5 | 2 | 2 | 约 15 分钟 |

修：手工新建空白票不填对方 / 明细就点「确定」会进判定出错（现在挡住）；修改时单号、税号按数比会吞掉「0012→12」这类改动（现在按字比）。
没修：改对方名时修改载荷去掉原地址（同新录入、nit）；Cowork 删行按票面下标删原始明细（既有写法）；放弃的空白票留在待提交（nit）。

## 已知问题（不在本期）

- Cowork 引导里带明细的票，账套没报记账画像时答了「入账方式」仍按预选留下、写不了（`precheck_source._goods_item` A4 分支），已记共享笔记「已知问题与结论」，待排。

## 真机清单（交主会话并进下次真机，本窗口不做）

1. **LINE 真机（合 main 前必须）**：本分支改了共用件 write-precheck（`review.py`），产品地图把它挂在 `cowork.line.postback.precheck`（device_only）。
   步骤照地图那一行：部署后在 testcowork（Cowork-test 官方号，三星 LINE）「发单据进 ERP」选 Express 测试账套 → 拍一张有新物料、要选对方 / 科目的票 →
   先问新物料 → 一题一题问 → 最后出卡 →「บันทึก」；答到一半再拍一张；题里点「ยกเลิก」；「仅识别」直接出卡。记录写进本文件：
   `真机记录 | cowork.line.postback.precheck | <日期> | <SHA> | <设备> | 通过 / …`。
2. **测试机 Express 真写**（TEST 账套，先问主会话占用测试机；避开 NLT6010018，另选客户、新建单据）：
   - CC 直写对话「单据」→ 新建 → 采购：填单号、供应商（另选测试供应商）、一行物料 → 判定卡 → 写入 → Express 里读回这张 RR / HP；
   - 同样新建 → 销售：另选客户 → 写入 → Express 读回；
   - 新建一张采购但别让电脑写（关 CC 桌面版或在电脑写之前）→「单据」→ 修改这张 → 改数量 → 写入 → 新单写进 Express、原单不写（原单排队件已撤）。

## 12-04 真机修复：同卡答案作废的 Express 题（`express/operator.remember_intake`）
- 现象（窗口5 接手 2，testerp 挂 c581b9bec）：手工新建采购，新物料行第 1 道（ERP 物料）答「只记账」，第 2 道（这一行对应的 Express 物料，PN00036）提交回 417「没有记下：SERVICE NEW1」，写不下去。
- 原因：一张卡的题一次交。记录自己的答案写回后（这一行改成只记账）Express 那边不再问物料对应，`precheck.save` 见卡上有、重判没有就整批拒。main 上同一段：CC 识别收单遇新物料答「只记账」同样会中，修好全入口受益。
- 修（70d181208）：写回之前记下 Express 那边当时问了哪几题，写回后不再问的跳过；交之前也没问过的照旧交去核（核不上照旧回「没有记下」）。离线 `tests/test_erp_write_precheck.py` 加一条。
- 共用件连带回归（`check-impact.py --files express/operator.py`）：`cc.operator.page`、`cc.operator.start-card`；另 `remember_intake` 经 `precheck.remember` 被直写引导与 LINE 出卡前提问调用。

| 入口 | 怎么测 | 结果 |
|---|---|---|
| cc.operator.start-card（代录开始卡逐题作答） | 流程 erp.cc.operator.intake / .sales（GitHub Flows） | 待测 |
| cc.operator.page | 同上流程覆盖代录会话 | 待测 |
| erp.cc.guide.purchase / sales（直写引导判定卡） | 流程（GitHub Flows）+ 真机重测（接手 2） | 待测 |
| erp.cc.guide.documents（单据卡新建 / 修改） | 真机重测（接手 2） | 通过（70d181208） |

- 两点体验（主会话 12-04 定）：①物料题选项只显示「其他」——3c 的 e24f0ca4f（大列表题推荐项排第一）改的同一处，本分支已变基带上（b71fda1c4 起），真机复测看；②两道题标题一样——改已有文案，下一批，清单在共享笔记「窗口12-文案清单-物料两题标题-1204.md」。

## 真机（窗口5 接手 2，12-04）
- LINE 出卡前提问（清单 1）通过：testcowork 挂合并车 674ff74a1（= 70d181208 + 窗口11 6179d8a3d + rejudge），三星 Cowork-test，70EXP·9 进项。
  新供应商票先问「科目」（这本没出新物料题）→ 答完出复核卡 → 保存「成功 · HP691204-002」；答到一半再拍，仍问当前这张、第二张排着；
  题里点取消回「已取消」并接着问下一张；「识别后导出」直接出复核卡。
- 网页 CC 单据卡新建 / 修改（清单 2）通过：testerp 挂合并车 674ff74a1（含 70d181208），网页 CC 直写 Pearnly / 69EXP\TEST，测试机1 CC 1.12.26。
  - 新建采购 W5NEW-1204-02：第 1 道「只记账」、第 2 道「新建」→ 提交成功（不再报「没有记下」）→ 写入「成功 · HP691204-003」，读回 APTRN 一致。
  - 新建销售 SI2569-000028：第 1 道「新建并出库」、第 2 道已有 PN00036 → 写入「成功 · HS0000025」，读回 ARTRN 一致。
    发现：空白销售票税额一直 0.00、写进去 FLGVAT=0——网页新建销售表单默认含增值税 7%，CC 空白票没带。已修（本提交：`receive_blank` 销售带网页同一默认），待复测。
  - 修改：CC 关着时新建采购 W5AMD-1204-01（107）→ 修订改数量 2（214）→ 原单排队件撤掉（voided）、只写新单 HP691204-004，读回只有这一张。
  - 小点（不在本分支修）：修订后对话里原单那张卡仍显示「录入中」转圈，刷新才变。

网页单据卡真机结论（不是只能真机的入口，不用地图固定格式）：2026-12-04，70d181208，testerp 网页 + 测试机1 CC 1.12.26（合并车 674ff74a1），通过： 新建采购 HP691204-003、新建销售 HS0000025 读回一致；CC 关着时修订改数量→原单排队件作废、只写新单 HP691204-004；销售默认税额另修待复测

真机记录 | cowork.line.postback.precheck | 2026-12-04 | 70d181208 | 三星 Cowork-test（testcowork 合并车 674ff74a1） | 通过 | 新供应商票先问科目一题一题→出卡→保存成功 HP691204-002；答到一半再拍仍问当前这张、第二张排着；题里取消回已取消并接着问下一张；识别后导出直接出卡

## 12-04 物料两道题的标题（用户口头授权按标准改，主会话 12-04 转达）
- 一张卡上同一行两道 `item` 题：收单记录自己的「这一行记成哪个 ERP 物料（已有 / 新建 / 只记账）」与账本那边的「这一行对应哪个 Express 物料」，原来标题都是「物料 · 行说明」。
- 改：共用卡片项可带 `title_key`（`write_precheck.contracts.normalize_item`，缺省照旧 `guide.q.<kind>`；出题器与引擎已定项同用）；ERP 收单记录的物料题带 `guide.q.erp_item`。账本那边的「物料」不变（Cowork 与各账本共用）。
- 文案（新增词条，登记 `scripts/i18n/copy-approved.tsv`）：

| 键 | English | 中文 | ไทย | 日本語 |
|---|---|---|---|---|
| guide.q.erp_item | ERP product | ERP 物料 | สินค้าใน ERP | ERP の商品 |

- 真机：随 10:00 后的补测一起看（同一张卡上两道题标题分得清）。

## 真机补测（窗口5 接手 3，12-04，4ae8d2ab9）
testerp 单独挂 4ae8d2ab9（带本地前端构建），网页 CC 直写 Pearnly / 9.Pearnly · 69EXP\TEST，测试机1 CC 1.12.27。
- ① 新建销售（空白票 SI2569-000029，对方 ลูกค้าทดสอบ1201，一行 1×400）：复核卡税前 400.00、税额 28.00、合计 428.00 → 写入 HS0000086；
  读回 ARTRN FLGVAT=1、VATRAT 7.00，ISVAT AMT01=400、VAT01=28、REFNUM SI2569-000029 → 通过。
- ② 两道物料题打开就看到推荐项（「新建并出库 · 推荐」「新建 · 推荐」），不用先点开「其他」→ 通过。
- ③ 同一行两道题标题「ERP 物料」/「物料」，各带行说明，分得清 → 通过。泰文界面没测到。
- 未复现的一次：第一次点「确定」时刚填的那一行明细与合计被清空（控制台一条 417）；重新加一行再点「确定」正常，没复现第二次。
  粗查（只读代码）：复核卡单元格失焦即提交改格（`guide-review.tsx` onBlur → `act`），`guide-run-card.tsx` 的 `act` 不排队、
  不丢弃过期回包，两次动作重叠时先发的那次的回包可能晚到、把卡盖回旧票面——与现象相符，但没有服务端日志佐证；交主会话定是否深挖。

## 12-04 修复：先填票面第一次点「确定」明细清空（主会话 12-04 定本批修）
- 证据（testerp 前端代理日志，只读，run f2lrh52nkh）：02:59:08–02:59:22 改格 5 次、02:59:41–02:59:50 又改 3 次（重新填那一行），
  03:00:08 才有唯一一次 `guide_confirm`（200）——第一次点「确定」根本没发出去；每次改格后同一秒都有一次按事件的 `guide_view`；
  确定后那次 `guide_view` 回 417（控制台那一条，确定进行中取卡，不影响结果）。
- 根因（代码）：①格子失焦就提交改格、整张卡置忙，「确定」在按下那一刻被禁用，这一下点击丢了；②取卡（事件、等待再取）与提交的回包
  都直接 `setView`，谁后到谁算，旧的一份能把刚改好的票面盖回去（行回到空白）。
- 修（共用层，所有引导卡受益）：新 `frontend/assistant/src/lib/guide-act.ts`——提交一个接一个发、发时取卡上那一版（版本与复核指纹），
  取卡与回包只认版本不比卡上旧的；前一次拒收 / 改过 / 已停 / 等锁超时 / 出错，排着的不再发；改格不置忙（`quiet`），「确定」排在改格后面。
  `guide-run-card.tsx` 的 act 与取卡、`guide-review.tsx`、`guide-operator.tsx` 全部改走它。
- 测试：`tests/test_cc_guide_act_order.py`（node 真跑：延迟 / 乱序回包、确定排队用新版本、拒收与出错后丢弃排队、接线断言）；
  旧断言（点击那一刻的版本）改成发时的版本。
- 共用件：登记 `cc-guide-acts`，入口 `cc.guide.card`（manual）。真机补测交窗口5 接手 3：单据卡新建填完最后一格直接点「确定」+ 至少一张别的复核卡改格后写入。
