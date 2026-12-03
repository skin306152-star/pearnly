# 需求影响评估：本公司税号判票种 + ERP 也问「抵不抵」（2-7 方案 C）+ 按 Express 历史推荐（E）

> 基线 main 5409d7603（含 C：识别提示词读买方）。分支 `pearnly/precheck-vat-history`。主会话 12-03 审定 E 四条、2-7 选方案 C、
> 本公司税号规则由用户 12-03 定；三件合成一个分支、一份评估。下面「要定的点」只剩 §12 第 1 条（ERP 已过账单怎么落「抵」）。

## 0. 需求原文与理解

- 用户 12-03（主会话转达）：
  - 「点采购后，那买方肯定是当前账套啊，点销售卖方就是当前账套啊」→ 完整 / 简易税票由**产品规则**判，不靠模型给各块分角色。
    采购：票面任何位置出现本公司税号就算印了买方，按完整税票；没出现才按简易税票。销售：卖方就是本公司，同样用本公司税号核对。
  - E：这家供应商在 Express 里一直抵 → 推荐「抵」，依据「按 Express 历史」；一直不抵 → 推荐记费用；没有历史的真简易税票仍推荐记费用；
    不改成不预选，不按整本账套推荐。
  - 主会话审定 E：看全部历史、100% 一致才算「一直」；两种都有推荐记费用；**没有税额的单不计入**（不算抵也不算不抵）。
  - 2-7 选方案 C：ERP 和 Cowork 同一道题、同一份记忆规则。方案 B（按本公司补买方）不做 —— 由上面的产品规则代替（它只认票面出现的本公司税号，不凭空补）。
- 不在范围：识别提示词（C 已合入，作辅助）；分辨率；金标补样本（单列方案，见 C 的记录）。

## 1. 现有同类与复用

| 要做的 | 复用的现成东西 |
|---|---|
| 本公司税号判票种 | 判票种的唯一入口 `tax_documents/claude_kinds.py:document_type`（Cowork、ERP 的 Claude 路线都调它）；税号读错 1–2 位纠正 `claude_ocr/rules.py:26 fix_own_tax`（识别时已对 `seller_tax` / `buyer_tax` 做）；ERP 已有「本公司开的票不进采购」`checks.issued_by` 与 OCR 全文锚定（ADR-013 `_anchor_with_ocr`，只对「税票没写买方」） |
| Express 历史 | 服务品进项税口径 `srv` 的整条路：CC 扫 APTRN（`companion/service_vat.py supplier_report`）→ 随供应商主档上报（Cowork 心跳 `catalog_probe.probe_suppliers`、ERP `express_masters`）→ 共用规则读 `config["reported_suppliers"]`（`choices.py:575-606`） |
| 推荐 | `write_precheck/preselect.py:83 vat(history)` 已留历史参数；来源 `contracts.HISTORY`；依据文案 `guide.why.history`「按 Express 历史单据」（四语齐） |
| ERP 出题 | 共用出题 `express_rules/push/choices.py:180 _expense_receipt`（票种 = 收据 / 简易税票、票面税额 > 0、卖方 13 位）；ERP 卡片 `express/precheck.py`（已接 `kind == "vat"` 的预选，只是走不到） |

结论：全部扩展现有，不新建通道、不新建页面。

## 2. Frappe 原生能力

- ERP 采购单要多存两个隐藏字段（票种、票面税额），用原生 DocType 字段 + 迁移（`bench migrate` 自动加列，旧行为空）。其余不涉及。

## 3. 按类通用

- 本公司税号规则落在 `claude_kinds.document_type`（共用），Cowork 识别、ERP 采购识别、ERP 销售识别、对账的发票识别全部经过它 → 网页、LINE、CC 同一条。
- 「抵不抵」题与推荐落在共用 `choices` / `preselect`，Cowork 与 ERP 的卡片（网页推送、CC 直写 / 代录 / 引导式、定时任务开始前卡片）同一套。

## 4. 上下游数据

### 4.1 本公司税号判票种（共用层）

- 规则（纯函数，`claude_kinds`）：本公司税号 13 位、不是全 0 时，若它出现在这张票**卖方税号以外**的任何字段（`buyer_tax`、`notes`、
  名称地址等模型写出的所有文字，按数字连读匹配），且卖方税号不是本公司 → 视为「印了买方」：买方税号为空就补成本公司税号（这是票面印着的，
  不是凭空补），再按原规则判票种。于是油票、含税价收据兼税票（`receipt_tax_invoice` inclusive）从「简易」变「完整」。
  `buyer_tax` 与本公司只差 1–2 位的，识别时 `fix_own_tax` 已纠正，这里同样认。
- **为什么不看方向也安全**：销售票卖方就是本公司，规则要求「出现在卖方以外、且卖方不是本公司」，所以本公司开的简易税票不会被升级。
  已核：C 闸门热敏组 57 张简易税票，卖方税号全是本公司（Sister Makeup 自己的销售小票），新规则下全部仍是简易税票；
  另 8 张采购税票买方本就是本公司、本就是完整税票。零费用（用已有评测结果）。
- **只升「简易 → 完整」**，不把普通收据（`receipt`，没有税票标题）升成税票：印了买方的收据依法仍不是税票。
- 本公司税号来源：ERP = 公司档 `ERP Company.tax_id`（识别时已有 `own_tax`）；Cowork = 工作空间 `Cowork Workspace.tax_id`
  （识别时目前没传，要从 `ocr/execution/workflow.py` 传进 `claude.recognize`，同 ERP）。
- **没有税号的公司**：规则不起作用，照旧按模型读到的买方判（C 的提示词改进仍在）；不报错、不提示。
- 已保存的单不回头改：规则对新识别生效。Cowork 还没推的旧单，推送时 `choices` 照旧看存下的票种（是简易就出「抵不抵」题，有 E 的推荐）。

### 4.2 ERP 也问「抵不抵」，挪到提交前（2-7 方案 C；主会话 12-03 定）

- 原状：识别时简易税票直接不抵（`has_vat = 0`，不含税价另补一行「不可抵扣的增值税」），推 Express 时不带票种、不出题。
- 主会话定：**提交前问**，ERP 单、库存成本、Express 一开始就按答案记，不出现两本账对不上；提交后不再问、不再拆。
- 三处提交前都拿得到卖方税号、票种、票面税额（采购识别结果本来就有 `supplier_tax_id`、`document_type`、`printed.vat`）：
  - 识别（`purchasing/recognition.py`）：要问的带 `slip_vat`；按答案重算（`with_vat_choice`）—— 抵按税票记、不补那一行；记费用照旧。
    识别时先套用这家记过的答案；网页（`prefill`）没记过的再按 E 的 Express 历史推荐预选（`express/choices.slip_suggestion`）。
  - LINE 出卡前、CC 复核前：收单组提交参数（`integrations/intake.build_payload`）先按记过的答案重算，没答的带着「要问」；
    提交前的写账判定（`express/push.form_document` → `contracts.document(slip=…)` → `pages`）按票面票种与税额出共用那道题
    （`choices.slip_vat_question`，同 Cowork），推荐按 E。答案按供应商记进公司写账记忆。
  - 没接 Express / 账本是 MR.ERP 的公司：出卡前的题（`operator.intake_own_view`）加同一道题（推荐记费用、按规则），答案写回收单时记住。
  - 网页：Tax Invoice 勾选按「记过的答案 → E 推荐 → 记费用」带出；提交时服务端按勾选重排「不可抵扣的增值税」行（`recognition.fit_slip`）
    并按供应商记住这次勾选。网页的写账判定不再问一遍（只认 LINE / CC 交来的「要问」）。
- 记忆：两条线同一个题型（`vat`）、同一个记忆键（`supplier_subject`）、同一份值（`claim` / `expense`），存储各在各的产品。
- 不改采购单结构（答案在提交前定，不用存票种字段）。

### 4.3 按 Express 历史推荐（E）

- CC 桌面版和 `srv` 同一次扫 APTRN：人在 Express 里录的进货单（作废的、Pearnly 写的、退货 / 减项不算），**只看有税额的单**（`VATAMT > 0`）：
  价格类型 `FLGVAT` 是 1 / 2（进项税另记）→ 抵过；其余 → 没抵。口径串 `Y` 一贯抵 / `N` 一贯不抵 / `YN` 两种都有 / 没有 = 没有历史。没有税额的单不计入。
- 实际能认出的只有「一贯抵」：Express 里抵进项的单是价格类型 1、记税额、进项税登记（ISVAT，VATREC P）有一行（12-02 核实 69PAISAR 油票 909/909）；
  会计「记费用」的简易税票一般按无税录（价格类型 0、税额 0），和免税单在数据上分不开，按「没有税额的单不计入」会被排除。
  所以口径串实际是 `Y`（有税额的单全部抵）/ `YN`（有税额的单里有的价格类型不是 1 / 2，极少）/ 没有历史；一贯不抵的供应商落到「没有历史」，
  推荐记费用、依据显示「按规则」—— 推荐结果与用户口径一致，只是依据文字不是「按 Express 历史」。
- 随供应商主档上报（新键，例 `ivt`），旧版 CC 不带 → 服务端当没有历史。
- `choices._expense_receipt` 出题时按税号 + 分店找到这家，把口径串带在题上；两边 `_preselect` 的 vat 一行改成 `preselect.vat(历史)`：
  `Y` → 推荐「抵」、来源 `HISTORY`；`N` → 推荐记费用、来源 `HISTORY`；`YN` / 没有 → 推荐记费用、来源 `RULE`（同现在）。仍是推荐，记住的照旧优先。

### 4.4 Express、CC 桌面版

- Express 写入：「记费用」不变；「抵」照 Cowork 现在的写法进进项税（ภพ.30）。
- CC 桌面版：上报多一个键（不是写账载荷，`payload_contract` 不升版本）。发版顺序：先部署服务端，再和 D、write-needs-ledger 一起发正式版（主会话排）。

## 5. 隔离与权限

- 本公司税号按这家公司 / 工作空间取；历史按「这本账套 × 这家供应商」，随这本账套的主档上报；记忆按公司。不跨公司、不跨账套。
- 卡片与答题权限不变，服务端照现在拦。

## 6. 入口：网页、手机、LINE、拍照

- 判票种在识别里，网页上传、LINE 收单、CC 上传、对账发票识别全部经过。
- 「抵不抵」题在写账前置卡片：Cowork 网页推送、CC（直写 / 代录 / 引导式）、定时任务；ERP 网页 / LINE / CC 推 Express 前同一张卡片。

## 7. 共用件与连带回归

- 改到：`tax_documents/claude_kinds.py`、`express_rules/push/choices.py`、`write_precheck/preselect.py`、CC 主档上报。施工时
  `python3 scripts/check-impact.py` 出清单逐入口记结果。
- 测试：`claude_kinds` 单测（油票 / 含税收据兼税票：本公司税号在买方 / notes / 差 1 位；销售票本公司在卖方不升；没有税号不变；收据不升）；
  `companion` 单测（DBF 夹具：一贯抵、一贯不抵、两种都有、免税单不计、Pearnly 写的与作废不算）与契约测试；`choices`、`preselect` 单测；
  Cowork / ERP 预检项单测（推荐值与来源、ERP 出题条件）；ERP 迁移后旧单不出题。

## 8. 存储与成本

- ERP 采购单每行多两个小字段；CC 上报每家供应商多一两个字符。没有外部调用、识别费、固定月费。

## 9. 删除、作废、追溯

- 不产生要删的新数据；作废照旧。卡片记录存推荐值与来源，可追溯是按 Express 历史推荐的。

## 10. 文案与官方 UI

- Cowork / 引导式：依据用现有 `guide.why.history`，不新增。
- ERP 卡片依据：新增 `express.precheck.note.vatHistory`「按 Express 历史单据」（四语沿用现有译法），过 `check-copy.py`。
- 不改界面结构。

## 11. 测试与验收

- 离线：上面的单测、契约测试、闸门、候选离线检查、code-review medium。
- 实测（测试机，先问主会话排队）：Cowork 与 ERP 各推一张「这家一贯抵」的油站简易税票 → 卡片推荐「抵」、依据「按 Express 历史单据」；
  一张印了本公司税号的油票 → 识别后就是完整税票、不出这道题。

## 12. 要定的点

- 已定：ERP 改在提交前问（主会话 12-03），原 §12-1「只在写 Express 时按抵写」作废。无其他待定项。

## 13. 工作量与排期（机器时间）

1. 本公司税号判票种（共用 + Cowork 传税号 + 测试）：约 40 分钟。
2. CC 上报口径串 + 契约测试：约 40 分钟。
3. 共用 `choices` / `preselect` + Cowork 推荐：约 30 分钟。
4. ERP：存票种与税额（DocType + 迁移）、出题、按 §12-1 落「抵」、依据词条：约 1.5 小时。
5. 闸门、候选离线检查、code-review：约 1 小时。测试机实测按主会话排队。顺序 1→2→3 先做（不依赖 §12-1），4 等 §12-1。

## 14. 和在途分支的交叠

| 分支 | 同文件 | 交叠 | 处理 |
|---|---|---|---|
| `pearnly/cc-precheck-book-wiring`（未合入） | ERP `express/precheck.py`（`_preselect` 末尾单位题、`save`）、Cowork `assistant/precheck_source.py`（`document`、`remember`）、`write_precheck/contracts.py` | 本件改 `_preselect` 的 vat 一行、ERP `collect` 交给 `choices` 的 fields；`contracts.py` 不动 | 后合的变基，预计只有上下文冲突 |
| `pearnly/ledger-book-on-document`（未合入） | ERP `express/precheck.py`（`_preselect` 账套支、`_book_of`）、`express/push.py` | 本件改 `push.form_document` 交给判定的那一行；不动 `purchase_document.json` | 那条先合（主会话定），本件合入前变基 |
| 已合入 C（5409d7603） | — | 提示词读买方作辅助；本件的产品规则做最终判定 | — |

## 15. 评测结果（12-03，甲骨文 gate，6QAA，本分支代码）

样本：视频窗口做的虚构油票 16 张版式票（无标签买方块单张 / 一页 3 张、字淡、带标签买方栏、真简易税票、一页混放）+ 它的 2 份原件（各 3 张）
+ 用户 3 份原件，共 18 份 32 张；答案在甲骨文 `corpus/fuel-buyer/`（不进仓库）。打分 `scripts/claude-ocr/score_slip_buyer.py`，
规程见 `docs/development/verification.md`「闸 ①b」。

| 跑法 | 遍 | 印了买方却没读到 | 票种错 | 漏票 |
|---|---|---|---|---|
| 不带本公司税号（= 只有提示词 C） | 1 / 2 / 3 | 3 / 3 / 0 | 3 / 3 / 1 | 0 / 0 / 0 |
| 带本公司税号（本分支规则，首版） | 1 / 2 / 3 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 2 |
| 带本公司税号（补「收据兼税票没印买方 → 简易」后） | 1 / 2 / 3 | **0 / 0 / 0** | **0 / 0 / 0** | **0 / 0 / 0** |

- 只靠提示词：用户那份 3 张拼页原件 3 遍里 2 遍整页漏读买方 → 产品规则是必须的。
- 首版第 3 遍的 2 张漏票：3 张单号都读成同一个机打码（RD 号），Cowork 按单号去重并成一张 —— 单号读法问题，不是买方；
  这次复验 3 遍没再出现，列为已知问题（要改读法，归下一轮识别评测）。
- 「真简易税票判成完整税票」1 次：模型归成收据兼税票、没给含税标记。按用户口径（本公司税号已知而票上没有 → 简易）补进 `claude_kinds`。
- 费用：0.27 美元（台账 round12/ocr-spend.md）。

## 16. 拼车 E11-B 不通过（12-03 晚）与出卡前「等待」的口子

**现象**（测试环境 testerp，三星 ERP-TEST，公司接 Express 69EXP\TEST，提交 36b0a67ae / d7adfafd6，均含 aa02a8b31）：LINE 发 `v4-abb-1`，答完新物料「全部只记账」后直接出复核卡（增值税 0.00、合计 503.25）；点「保存」才回「进项税 / 费用科目」，只给「编辑」。

**已核**：不是版本旧。出卡前（`line_questions._precheck` → `line_ask.enqueue` → `api.card`）与保存时（`intake.save_card` → `judged` → `api.card`）是同一份判定；保存时判出两题未定，出卡前一题没出——连原有的费用科目也没问，问题在出卡前整次出题没跑出来，不在新加的这道题。出卡前跳过出题只有三种：① 判定抛错（吞掉直接出卡，Error Log「ERP LINE precheck question failed」）；② 出题器权限 `products.allowed(会话用户, 公司)` 不成立（保存时的判定不查它）；③ 出卡那一刻判定回「等待」（主档 / 科目表还没读到）。窗口 5 查了测试环境 Error Log（19:05–19:25）没有 ①；② 的守卫对同一用户在保存时的判定也成立（同一身份、同一公司），排除。结论是 ③ 一类：这张在出卡前判出的不是「可写」（等电脑 / 读主档或写不了；CC 18:31 才加上 69EXP 位置、主档首次同步中），出题器把它当没题直接出卡；保存时的 `express.api.preflight` 不看这个状态，只列要人选的项，于是只给「编辑」。

**修法（本分支）**：「抵不抵」是这张 ERP 单自己的题，不管接没接 Express、Express 那边此刻能不能写，都由收单自己出（`operator._slip_item`，接了 Express 的按 `choices.slip_suggestion` 读这家在 Express 的历史推荐，来源「按历史」）；`_intake_precheck` 里 Express 判出等待 / 写不了时，有这道题就先出它，答完再按那时的判定如实报；交判定的入参不再带 `slip_vat`（`intake_payload`），写账规则不再出同一道题，不问两遍。保存时的 preflight 仍带着没答的 `slip_vat`，旧卡兜底不变。测试：`express/test_operator_intake.py` 等待时照样出题、入参不带、答过不问；`tests/test_erp_slip_vat.py` 源码守护。

**③ 的口子（主会话 12-03 要求写进评估；本分支只修了「抵不抵」这一题，通用改法另排）**：「等待」的定义是「读到后重判，不问人」（`write_precheck.contracts.WAITING`），CC 引导卡读到后会重判；LINE 出题器把等待当「没题」，这张直接出卡，留到保存时才拦、只能点「编辑」。改法：出卡前判出等待的这张不出卡，回一句等待事实（现有词条）并记在会话里；账套主档读回后（同 CC 的重判时机）按这张重新判定，有题就出题、没题再出卡；等不到（超时、电脑离线）才照旧出卡，保存时兜底。不加新开关、不加新文案（用现有等待词条）。

## 17. 真机记录（12-03 晚，窗口5 接手，三星 + ERP-TEST；截图 ~/pearnly-devtools/train-1203/erp3/41–56）

- E11-B 复测（被测 1d6ee812e，ERP 车 efcbb8544）。公司 Pearnly 接了 Express，但测试机1 的 CC 此刻没有它的账套，正是「写不了」的场景。
  - 发 v4-abb-1：出卡前问进项税，记入费用排第一。答抵扣，卡上增值税 32.92；保存后回「录入中」，不再弹「编辑」。读回 PUR-2026-231243：has_vat=1，增值税 32.92，没有「不可抵扣的增值税」行。
  - 换一家 v4-abb-2：答记入费用，读回 PUR-2026-231247：has_vat=0，合计 658.80。
  - 两家按供应商记住：服务端分别是 claim / expense。
- 没测到：同一家第二张不再问（样本里没有同一家的第二张票）；Express 进项税读回、C 格的网页 / CC / 油票改税号（今晚没有可写账套）。

真机记录 | erp.line.intake.submit | 2026-12-03 | 1d6ee812e | 三星 R92W60HEQPF + ERP-TEST | 通过 | 接 Express 但写不了的公司发 v4-abb-1 → 出卡前问进项税 → 抵扣 → 卡上增值税 32.92 → 保存不弹编辑 → PUR has_vat=1、增值税 32.92；v4-abb-2 记费用 → has_vat=0、合计 658.80；Express 读回没测到（没有可写账套）
- Cowork LINE（清单 A）：发 v4-abb-3，出卡前问进项税，记入费用排第一；答抵扣后卡上增值税 22.34。同一家再发 v4-abb-1 不再问，卡片直接按抵扣记，增值税 32.92。题面不显示「按规则」这类依据文字，只能从「记入费用」排第一看出推荐。服务器版 Express 那台已下线，题照样出；Express 读回没测到。

真机记录 | cowork.line.postback.precheck | 2026-12-03 | 1d6ee812e | 三星 R92W60HEQPF + Cowork-test | 通过 | 拼车 6b4bbf893（含 1d6ee812e）；v4-abb-3 出卡前问进项税（记入费用排第一）→ 抵扣 → 卡上增值税 22.34；同一家 v4-abb-1 再发不再问、卡按抵扣增值税 32.92；Express 读回没测到（服务器版 Express 那台下线）
