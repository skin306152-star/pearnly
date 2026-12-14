# 引导卡写入「已跳过」不说真原因（12-14 线上实测问题 A / B）

分支 `pearnly/fix-guide-held`，基线 `a70570e4a`（= 当时 `origin/main`，生产 release-20261212-1649 之后只多一条记录提交）。
来源：`docs/work/2026-12-14-cc-1.12.27-live-test.md`（实测分支 `pearnly/cc-12727-live-test-cc1d99`）问题 A、B，证据 `~/pearnly-devtools/live-test-1214/`。

## 结论（根因）

A 与 B 是同一个病，**不是「记住的付款不算数」**：

1. 引导直写点「写入」→ `express/guide_documents.confirm`：`_not_ready` → `operator.settle_payment` 认记住的付款（P2/P3 现金、S2 未付），
   写回记录 `payment_decided`，接着 `intake.submit_chat` 用网页同一个入账函数提交。
2. 提交被拒（`frappe.ValidationError`）→ 整张回滚：**付款写回一起被回滚**；`confirm` 回的这一行其实带着真原因（`reason_text`）。
3. 结果卡由引擎 `assistant/guide/documents.result` 出：它不用确定时存下的回包（`confirmed.docs` / 代录 `handed.results`），
   而是向产品 `result()` 要现状；ERP 的 `result()` 对还没提交的记录按记录现状重推一句（`_held_text`）：
   - 付款写回已回滚、且 `_held_text` 只认点过的（不认记住的）→ 推成「未选付款方式」（A：P2、P3、S2）；
   - 付款是手动点过的（`payment_decided` 早由作答落库）→ 推不出任何原因 → 只剩「已跳过」（B：S1）。
4. 真正被拒的原因（四张一样）：合成票都是同一物料「กระดาษ A4 ทดสอบ LT1214 · 单位 รีม」，P1 引导直写建这件物料时单位回落成 แพค，
   之后同物料的单提交时 `inventory/stock.py` 拦「单位「รีม」未在「…」中定义」——即实测问题 D。代录 O1 同一张物料，代录块写出了
   这句（证据：实测笔记 O1 行），引导卡同样只写「已跳过」。

所以「同一供应商 / 客户第二张起写不进」是 D（单位）造成的；A、B 的产品缺陷是**结果卡把确定时的真原因丢掉、换成错的 / 空的话**。
B 里的买方税号校验位不对**不是**被跳过的原因：`sales.contracts.buyer_tax` 校验位不过就当没读到税号，按名称新建客户（不拦），见下「待主会话定」。

### 引入时间

- 结果卡按记录现状重推原因：`a6e6a9edb`（ERP 引导产品函数，11-16）+ `d7468bc14`（共用 documents 源，引擎 `result` 只向产品要现状，11-16）
  + `c1ad80601`（`_held_text` 只认点过的付款，11-16）；三者首次上线 **release-20261120-0939（11-20）**。从那时起，引导直写 / 代录里
  任何一张在提交这一步被网页入账函数拒掉的单，结果卡都说不出真原因。
- 12-14 集中暴露是因为 D（单位回落，P1 建物料）让同一物料的后续单都被拒；D 另案（「直写 / 代录同一行判定共用」）。

## 改动

| 位置 | 改了什么 |
|---|---|
| `pearnly_core/assistant/guide/documents.py`（共用，ERP + Cowork、直写 + 代录） | `result` 先取确定那一刻产品对没交出去的单说的原因（`_told`：直写 `confirmed.docs`、代录 `handed.results` 里 `failed` 的）；产品此刻是「留下」又说不出原因的行用这句（产品此刻有原因的——例如之后重交过、停在别的原因上——以现状为准）；确定时是被拒（`failed`）的这一行显示「失败」（同代录块的失败），要人选的仍是「已跳过」。原因码只按共用原因表翻，表里没有的码不上卡 |
| `pearnly_erp_portal/express/guide_documents.py` | 提交被网页入账函数拒的那张回 `failed`（原来 `held`），原因原样；`_held_text` 认记住的付款（同 `_not_ready` 的 `settle_payment`），不再误报「未选付款方式」 |
| `pearnly_erp_portal/express/operator.py` | 抽出纯读的 `remembered_payment`（`settle_payment` 与结果卡同一个判法），行为不变 |

没有新文案、没有新确认步骤；四语沿用已有词条（「失败」「已跳过」、产品 `frappe.throw` 的正式文案）。

## 同类核对

| 同类 | 结论 |
|---|---|
| ERP 引导直写 · 采购 / 销售 | 同一函数，本批修 |
| ERP 引导代录（开录前提交被拒，`operator._submit_intake` 回 `failed` + 原因） | 引擎 `_told` 读 `handed.results`，本批修；代录块原本就写原因 |
| Cowork 引导直写（`push_documents` 留下的带 `reason`、没落 `last_push_reason` 的） | 同一个引擎 `result`，本批一起修 |
| Cowork 引导代录 | 同 `handed.results`，本批一起修 |
| 「记住的」题型：付款 | 卡上「已定 · 记住的」与写入 `settle_payment` 同一份记忆（`ERP Express Choice`），本来就算数；误报只在结果卡，已修 |
| 仓库 | 收单仓库不按对方记；单仓预选、多仓不推荐、要点，`_warehouse_missing` 只认点过的——卡与写入一致 |
| 行物料（ERP 物料题） | 推荐来源都是预选（history / rule / suggested），要点；写入认 `decided`——一致 |
| 小票进项税抵不抵 | 记住了卡上不出题，提交 `build_payload` 读同一份记忆——一致 |
| Express 那边的科目、对方、存货科目组等 | 卡「已定」来自 `choices.remembered`，写账准备读同一份——一致 |
| LINE 复核卡保存 | 付款在上传前问，不走这条；保存失败原因原本就写（实测 L1） |
| 网页 | 网页提交直接弹入账函数的原话，不经结果卡 |
| 买方税号校验位（CC 引导卡 / LINE vs 网页新建客户） | 有意不同（用户 12-14 定）：CC / LINE 不拦、按名称建客户并丢掉税号，网页弹窗照拦 |
| 代录块「失败 1 张」vs 引导卡「已跳过」 | 本批后引导卡同一张写「失败 · 原因」，与代录块同一个状态词（`op.doc.notDone`）与同一句原因；LINE 保存失败、网页提交本来就直接显示入账函数的原话 |

## 待主会话定（已答）

1. **客户税号校验位**（用户 12-14 定：维持现状，见「有意不同」）：网页新建客户弹窗拦「税号校验位错误」；CC 引导卡 / LINE 识别出的买方税号校验位不过时，提交按「没读到税号」
   按名称新建客户（税号丢弃、不拦），复核卡只标红。按「Express 不拦的我们不拦」口径要先确认 Express 新建客户时拦不拦校验位，
   再定：① 照现在（不拦、丢税号）；② 复核卡标红那格设为写不进账本（`blocking`），与网页一致拦；③ 不拦但保留税号原样。本批未改。
2. D（单位回落 / 单位未定义）不在本批：它让同一物料后续单都被拒，现在至少卡上写出原因了；修法属「直写 / 代录同一行判定共用」。

## 用户可见文字清单（主会话要求）

本批**新增 0、改已有 0**（`check-copy.py --report`：新增 / 改动 / 删除 / 译文改动 / 登记变动全部「无」）。卡上出现的字全部沿用已有词条：

| 出现在哪 | 词条 | 中 / 泰 / 英 / 日 | 变化 |
|---|---|---|---|
| 结果卡状态（被拒的那张） | `op.doc.notDone`（`frontend/assistant/src/i18n.ts`） | 失败 / ไม่สำเร็จ / Failed / 失敗 | 沿用；原来这张显示 `op.doc.skipped` |
| 结果卡状态（要人定的那张，不变） | `op.doc.skipped` | 已跳过 / ข้ามแล้ว / Skipped / スキップ | 沿用 |
| 原因（本次实测的那句） | `Unit {0} is not defined on {1}`（ERP messages.tsv） | 单位「{0}」未在「{1}」中定义 / ไม่ได้กำหนดหน่วย「{0}」ไว้ในสินค้า「{1}」 / Unit {0} is not defined on {1} / 単位「{0}」は「{1}」に定義されていません | 沿用（网页提交同一句） |
| 原因（付款没定，不变） | `Payment not chosen yet` | 未选付款方式 / ยังไม่ได้เลือกวิธีชำระเงิน / … / 支払方法が未選択です | 沿用 |
| 原因（其他被拒） | 入账函数 `frappe.throw` 的正式文案 | 按确定那次请求的语言翻好 | 沿用 |

原因原文核对：`purchasing/entry.py`、`sales/entry.py`、`inventory/stock.py`、`integrations/intake.py`、`purchasing/suppliers.py`、
`masters/customers.py` 里 90 处 `frappe.throw(_("…"))` 全部在 messages.tsv 有四语，没有不经翻译的原文 `frappe.throw("…")`；
更深的被调函数没逐一扫。原因是确定那一刻按当时界面语言翻好存下的：之后换界面语言，这一句不跟着换（已知限制）。

## 有意不同（用户 12-14 定）

- **买方税号校验位不对**：CC 引导卡 / LINE 识别出的买方税号校验位不过时，提交按「没读到税号」处理（`sales.contracts.buyer_tax`），
  按名称新建客户、税号丢弃、不拦（实验栈 B2：单照常提交，新客户 tax_id 为空），复核卡只把那格标红；网页新建客户弹窗对同一税号直接拦
  「税号校验位错误」。用户 12-14 定维持现状（CC / LINE 不拦、网页弹窗照拦），不改代码。

## 验证

| 层 | 结果 |
|---|---|
| 单测 | `tests/test_cc_guide_documents.py` 76 通过（新增 `ResultSaysWhyAtConfirm`：直写被拒原因与「失败」、要人选的仍「已跳过」、代录 `failed` 原因、产品现状有原因时以现状为准、单词原因照显示、原因码不上卡）；`tests/test_erp_guide_documents.py` 17 通过（新增：记住的付款被拒后结果不再说「未选付款方式」、没记住照说）；`test_operator_intake` + `test_cc_intake`（生产镜像）54 通过 |
| 候选离线（生产镜像 `b27e0159`） | `cand-local.sh offline` LANE EXIT 0（提交 `221ecddb0`；之后只改注释与文档） |
| 架构 / 文案 | `check-architecture.py` PASS；`check-copy.py` 新增 0 改动 0 |
| code-review（medium） | 3 条：确定时旧原因会盖掉产品现状（已修）、单词原因被当码（已修）、结果循环查询补有界标注（已修） |
| 共用件 | `check-impact.py` 命中 assistant 13 个入口，见下表 |
| 本机实验栈 | 见下表 |

### 实验栈复现与实测（本机 maclab ERP，生产镜像 `b27e0159`，站点 erp.maclab.localhost，公司 CO-00001，两个仓）

脚本用产品自己的「CC 手工新建票」记录（`intake._blank_record`，不识别、不扣费）建待提交记录，挂一件单位 แพค 的物料、票面单位 รีม，
调真实的 `guide_documents.confirm` / `result`、`operator._submit_intake` 与引擎 `documents.result`（同引导卡确定、结果的服务端路径；
页面 HTTP 那一层没走）。修复前 = `maclab.sh live-off`（生产原版代码）同一脚本。证据：`~/pearnly-devtools/guide-held-lab-repro.json`（后）、
`guide-held-lab-repro-before.json`（前）。

| 场景 | 应有结果 | 修复前（生产原版） | 修复后 |
|---|---|---|---|
| A 采购 · 对方付款记住现金 · 单位不符 · 直写 | 卡上「失败 · 单位「รีม」未在「…」中定义」 | 「已跳过 · 未选付款方式」（= 线上） | 通过 |
| B 销售 · 新客户税号校验位错 · 手动选未付 · 单位不符 · 直写 | 同上 | 「已跳过」无原因（= 线上） | 通过 |
| E 代录开录前提交被拒（同 A） | 引导卡同上，与代录块同一句 | 「已跳过」无原因（= 线上 O1） | 通过 |
| D 付款没点也没记住 | 仍「已跳过 · 未选付款方式」 | 同 | 通过（不变） |
| C 对照：记住现金、单位一致 | 照常提交、排写账 | 同 | 通过（不变） |
| B2 销售 · 税号校验位错 · 单位一致 | 现口径：不拦、照常提交 | 提交成功，客户 tax_id 为空（税号被丢） | 同（未改，待主会话定） |
| 回滚后已定的选择 | 记住的付款、仓库、行物料都在，下一次不重问 | — | 通过：A / B / E 被拒后记录仍 ready，仓库与行 decided 保留，下一次卡上付款为「记住的」、无其他题 |

实验栈用完 `maclab.sh down erp` 删容器并回读（无残留容器）；卷 `pearnly-maclab-erp_*` 原本就有、不属于本任务，保留，内有本次 LAB-* 测试单。

### 入口实测（影响清单）

| 入口 | 结果 |
|---|---|
| ERP CC 引导直写 · 采购 / 销售（结果卡） | 实验栈服务端路径通过（上表）；页面层没点 |
| ERP CC 引导代录（开录前被拒） | 实验栈服务端路径通过（上表） |
| Cowork CC 引导直写 / 代录 | maclab 只起了 ERP；同一引擎函数由单测覆盖，Flows 里 cowork.cc.guide.* 通过 |
| 其余 assistant 入口 | Flows `--changed --base origin/main`：33 条流程、new / old 两套数据、桌面 / 手机，**56/56 通过**（提交 `d3594ca01`，自建栈 `pearnly-guideheld-lab`，2457 秒；跑完 `down -v` 删容器与卷并回读无残留；未回写 GitHub 状态） |

### 需要测试机 / 真机补验

- 线上同场景（70EXP\TEST、同一物料单位不同）在测试机 1 上用本分支复测一遍结果卡文字（测试机 1 当前被占用）。

## 追加：Cowork 引导卡作答 200 却不落库（erpcowork 12-14，运行 8s34aovd9b）

证据：`~/pearnly-devtools/prod-ro-1214/`（主会话只读取证）。先只读定因，主会话 12-14 定并入本批修（见本节末「修复与复现」）。

### ① 什么条件下 `guide_answer` 回 200 却不改运行记录

`run.answer` → 按单据的 `_answer_documents` → 共用 `guide/documents.answer`。以下分支都回 200（整份卡 + `outcome`），不加版本、不存：

| 分支 | 回什么 | 本例可能性 |
|---|---|---|
| 页面带的版本 ≠ 记录版本 | `outcome: changed` | 低：识别、出卡期间记录一直是版本 2（取卡是 GET 不写），页面带的也是 2 |
| 没点业务交的票此刻改投（`_rerouted`） | `changed`，但会加版本 | 排除：本次是按菜单点「销售」，且版本没变 |
| 重算后此刻已不在出题阶段（`stage != asking`） | `refused {answers: "not offered"}` | **中**：卡是每次现算的；12:52 出题、12:55 作答之间判定变了（例如在等电脑读账套 / 没有能写的电脑 → 进等待或复核） |
| 交来的答案对不上此刻重算的卡（键不在卡上、值不在选项里，`check_answers`） | `refused {answers: <原因>}` | **中**：同上，卡变了题键 / 选项就对不上 |
| 产品记答案时拒收（`precheck_api.record` 回 errors，例如选过的值此刻不在账套资料里、「没记下」） | `refused {answers: "changed"}` + `errors` | **中** |

三条「中」都是**整卡拒收**（键是 `answers`），差别只在原因；访问日志只有字节数，回包正文和服务端都没留痕（拒收不写 Error Log，也不写日志），所以从现有证据**判不出是哪一条**。
背景里两点与判定会变相吻合：这家 4 台电脑，其中 <测试机2电脑名> 12:45 刚加 Express 位置、首次登记（设备行无版本、无所选账套，CC 日志「所选账套不在新的 Express 位置里」），
Cowork 判定按「本人能写这本账套的电脑」取账套资料与可写性；这台的状态在这几分钟里正在变，卡前后两次现算可能不同。25 张同买方销售票会合成一题（题里列 25 个单号，1578 字节的卡大小与此相符）。

### ② 为什么按钮可点但无效、不说原因（代码已确认）

- 题卡由 `frontend/assistant/src/components/tool-uis/guide-run-card.tsx` 的 `DocumentsCard` 画；它的 `failure` 只来自本地状态（网络出错、等锁 busy），
  **服务端回的 `outcome: refused`、`refused.answers`、`errors` 在这张卡上一处都不显示**（复核卡 `guide-review.tsx` 用 `refusedText(view)` 显示，表单题卡按题键 `refusedText(view, q.key)` 显示，整卡键 `answers` 也对不上）。
- 拒收后卡片原样留着（版本没变、页面不重取），用户再点底部按钮：同一张卡、同一份答案，`GuideCardBody` 不再发请求（页面上报 `rapid_clicks: cc-card-foot 3x`，没有第二个 POST），表现为「点了不动」。

### ③ 实验栈复现（定因时的估计，实际结果见本节末）

定因时未做：要起 Cowork 实验栈、造 25 张已识别的同买方销售票（不能走付费识别，要直接造识别记录）、再模拟多台电脑与刚加位置的设备，估计机器耗时 1–2 小时，
且「到底是哪条拒收」靠复现条件猜，不如先补可观测（下面修法 1、2）后在线上原样再看一次。若主会话要先复现，建议用 Cowork 实验栈 + 造 OCR History 记录 + 两台假设备（一台无所选账套）。

### ④ 修法建议（按类，共用层一次修；ERP / Cowork、采购 / 销售、直写 / 代录都走同一个引擎与 `DocumentsCard`）

1. 前端 `DocumentsCard`：`outcome === "refused"` 时把 `refusedText(view)`（整卡的 `answers` 键）与 `errors` 显示在卡脚（同复核卡的做法），不再静默。
2. 服务端 `guide/documents.answer`：重算后已不在出题阶段、或卡已变（题键对不上）时回 `outcome: changed`（页面会重取最新卡），不回拒收；
   真正的拒收带已翻译的原因句（共用原因表），并写一行日志（运行号、拒收码），以后同类现象能从日志直接判。
3. 同类入口：ERP 引导采购 / 销售、代录开始前卡片（同一 `DocumentsCard` 与 `documents.answer`）一起受益；表单类引导（收款等）已按题键显示，不受影响。
4. 与本批 A / B 的关系：同属「引导卡点了不说原因」，A / B 是结果卡丢原因（已修），这条是题卡丢拒收原因（未修，等主会话定是否并入本批）。

### 修复与复现（主会话 12-14 定并入本批）

**改动**

| 位置 | 改了什么 |
|---|---|
| `pearnly_core/assistant/guide/documents.py` `answer` | 三条「卡在出题之后变了」的分支（此刻已不在出题阶段；交来的答案对不上此刻重算的卡；产品按此刻的卡核答案不收——`contracts.expand` 的题键 / 选项码）不再回拒收，回 `changed`（带是哪条分支） |
| `pearnly_core/assistant/guide/run.py` `_answer_documents` | 收到 `changed`：不记答案、版本 +1、存、推事件，回此刻的卡与 `outcome: changed`；每次没收下（changed / refused）写一行日志 `pearnly.assistant`（事件名、运行号、分支 / 拒收内容） |
| `frontend/assistant/.../guide-run-card.tsx` `DocumentsCard` | 题卡按版本重置（换成此刻的题，不沿用上一张的选择）；服务端拒收时把已翻好的原因写在卡上（`GuideCardBody` / `AskCard` 的 `failure`） |
| `frontend/assistant/.../guide-card.tsx` `GuideCardBody` | 新增 `failure` 入参，交给 `AskCard` 显示（原来写死空串） |

同类：ERP / Cowork、采购 / 销售、直写、代录开始前卡片都用这一个 `documents.answer` 和这一个 `DocumentsCard`，一起生效；表单类引导（收款等）按题键显示拒收，原本就有，不受影响。

**测试**（`tests/test_cc_guide_documents.py` `AnswerOnACardThatChanged`）：三条分支各一条——旧代码回 `refused`、版本不变、不记；新代码回 `changed`、版本 +1、回此刻的卡、什么都不记；另一条对照：答案对得上此刻的卡照常收下。原有断言「答案不在卡上 → 拒收」改成新口径（同一条，`changed`、不记）。

**实验栈复现**（本机 maclab Cowork，生产镜像 `b27e0159`；Flows 的造数片段：一条 Express 连接、一台登记过的电脑报 T.8 / T.9 与科目表、
25 张同买方销售票，用公开入口 `run.start(doc_ids=…, at="asking")` 开引导——实验栈没有识别进程，上传识别那段不走）。先看卡（2 题：收入科目、付款，各挂 25 张），
再改状态、再看卡、用第一次看到的答案作答：

| 中途的变化 | 卡 | 旧代码（生产原版，`live-off`） | 新代码 |
|---|---|---|---|
| 这本账套的科目资料没了（`Cowork Express Account Facts` 清空，等于要重读） | 出题 → 复核 | **200、`refused {answers: not offered}`（服务端已翻好「已不可选」，但题卡不显示）、版本不变、`asked=[]`** = 线上特征 | `changed`、版本 +1、页面换成复核卡 |
| 电脑报这本账套不可写（`Cowork Express Reach.writable=0`） | 出题 → 复核 | 同上 | 同上 |
| 电脑可达行被删 | 不变 | 照常收下 | 照常收下 |

结论：「此刻已不在出题阶段」这条分支在实验栈复现出了与线上**完全相同**的特征（200、版本不变、answers 空、asked 空、卡不显示原因）；
可让这条分支发生的状态变化至少有「账套资料要重读」「电脑报不可写」两种，与线上当时有一台刚加位置的电脑首次登记相吻合。
**但线上那次具体是哪种状态变化、以及另两条分支（答案对不上 / 产品不收）是否也可能，现有证据仍判不出**：三条分支在库里留下的样子相同，线上那次的回包正文没有留存。
本批起每次没收下都写一行日志（分支名），同类现象再出现可直接判。

**没测到**：真实的多台新版电脑设备登记（设备密钥认领一整套）没在实验栈照搬，用库里状态变化代替；页面层真点没做成——实验栈的 `/assistant` 会跳到线上身份入口
（fatcc.com），不能在那里登录，已停下。页面换卡 / 显示原因要在测试机 1 从真实入口补验（见下）。
实验栈用完 `maclab.sh down cowork` 删容器并回读；我加到站点配置里的两项假 CC 配置已删回；卷原有、保留（内有本次 LAB 造数）。

**文案**：新增 0、改已有 0。新代码在「卡变了」时不出字（页面换卡）；真拒收显示的是服务端已有的四语词条（例如 `guide.refused.not offered`：已不可选 / ไม่มีให้เลือกแล้ว / No longer available / 選択できなくなりました；
本批后这一条走「卡变了」不再出现在作答上），本批没有新增出字的路径。

### 现场照片补证（主会话 12-14，`~/pearnly-devtools/prod-ro-1214/user-photo-card-1/2.jpg`）

- 卡上：「ขาย · อ่านแล้ว 1 ใบ 1/1」，一行原因「电脑读不到这个账套的科目表…」（`cowork.masters.failed`）挂 25 张，下面红框「ไม่มีให้เลือกแล้ว」，底部「ปฏิเสธ」「บันทึก」（灰）。
- 红框**不是空选择框**：它是共用词条 `guide.refused.not offered`（已不可选 / ไม่มีให้เลือกแล้ว / No longer available / 選択できなくなりました），复核卡把服务端拒收原因显示在卡脚
  （`guide-review.tsx` `failure={refusedText(view)}`）。所以用户点的是 12:52 的出题卡，作答到达时卡已变成「25 张在等读科目表」的复核卡，旧代码回拒收 `not offered` →
  **线上走的是「此刻已不在出题阶段」分支，已坐实**；与实验栈「科目资料没了 → 出题变复核」复现一致。本批修后这种情况回「卡变了」、直接换成复核卡，不再出这个红框。
- 「บันทึก」灰：25 张都在等读科目表、没有可写的，按钮本来就不可点；连点 3 下无请求属正常。
- 「读不到科目表」（主档状态 `failed`，`cowork/connections/account_masters.view`）：这本账套最近一次读科目表的请求 10 分钟内刚失败，或读完科目表是空的；按请求判、不按电脑。
  读请求派给「池里够得到这本账套、版本够新的第一台来领的电脑」（`connections/refresh.lease`；电脑自己当前选的那本走捷径，但 `pool.canonical` 在它够不到时回空，捷径有防护），
  失败后 10 分钟内不换电脑重读。线上是哪台领了、为什么失败，取证里没有（已请主会话只读补 `Cowork ERP Refresh` / `Express Reach` / `Account Facts` / 设备版本与所选），据此再定修法与复现。

### 「读不到科目表」定因与修复（线上只读数据 `~/pearnly-devtools/prod-ro-1214/masters.out`，主会话 14:04 取）

**事实**：连接 CWEC-9f8a… 12:20–13:20 共 5 条读请求全部 `succeeded`；其中 69SINCER 的按账套读 12:52:05 请求、12:52:14 完成，由 KORN（CCD-60e3…）领走。
69SINCER 的可达行 3 台（mrerp10、mrerp04、KORN）都 ok、可写；12:45 新登记的 <测试机2电脑名> 不在其中（与它无关）。
这本账套的账套资料（Cowork Express Account Facts，10-18 建）在 **12:52:14 被这次读整份改写，`reported_accounts` / 客户 / 供应商 / 商品 / 部门全部 0 条**，`source_device` = KORN。

**根因**：12:52 看卡时资料已超过 30 分钟，`account_masters.ensure` 在后台排了一次重读（照旧先用原来那份）；KORN 领走，回「成功」但科目表是空的；
`collector.ingest` → `pool.put_facts` 不分好坏把空结果合并进去（空列表盖掉原值）→ 原来好的那份没了 → 主档状态变成「刚读过还是没有科目表」= `failed`
（`cowork.masters.failed`，10 分钟内不再重读）→ 出题卡变成「25 张在等电脑读科目表」的复核卡。用户此时点的是 12:52:21 拿到的出题卡，作答走「已不在出题阶段」分支（见上）。
同一时刻 mrerp10 能写进去，是因为写账不靠这份科目表资料。KORN 为什么读出空科目表（当时它在 Express 推送上连续 `waiting_lock`）属 CC 桌面版一侧，另记待查，本批不改 CC 桌面版。

a) 判定按的是「这本账套最近一次读」的结果（谁领谁读），不是按某台电脑；问题不在选错电脑，而在一次空读被当成好结果存下并盖掉了好资料。
b) 照片上的红框不是空选择框（见上），本批已修。
c) 出路：空读不再盖掉好资料，卡上照旧出题、可答可写；原来就没有资料的，照旧说读不到、10 分钟后重读（`refresh.lease` 交给够得到它的第一台来领的电脑）。

**修复（按类）**

| 位置 | 改了什么 |
|---|---|
| Cowork `connections/collector.py` `ingest` | 报来的科目表是空列表（Express 账套总有科目表 = 这次没读出来）：这次的主档不记进账套资料、不发布这份账套读回的目录，按账套读的那次以 `ERR_CHART_EMPTY` 失败收尾（已有码，`account_masters.view` 照「刚读过还是没有」说）；原来有好资料的照用（`ready`） |
| ERP `express/masters.py` `_land` | 同类：整读结果带了科目表却 0 条，不存账套资料、不落进 ERP 主档（落了会把同步来的客户 / 供应商 / 物料全部当成 Express 里没有了而停用），读请求作废、下一轮同步重读，状态走已有的「同步失败」（原因码 `masters_invalid`） |

不改：CC 桌面版读主档本身（空读原因待 CC 桌面版窗口查）；例行心跳带空科目表也同样不记（同一入口）。

**测试**：`tests/test_cowork_any_set_catalog.py` 新增两条——好资料在、30 分钟后重读回空科目表：资料原样（科目 37 条、供应商 S1 还在）、读请求 `failed / ERR_CHART_EMPTY`、主档仍 `ready`；
原来没有资料时空读：`failed / ERR_CHART_EMPTY`、不建资料。`tests/test_erp_express_direct.py` 新增一条：好资料在、整读回空科目表：`masters_invalid`、资料原样、不落库、请求作废；旧版不带科目表的不受影响。
这两条测试用的是真的 `plan_report` + `collector.ingest` + `refresh.lease`（假库），等于把线上这串事件（后台重读 → 一台电脑空读 → 资料被盖）原样回放；没有另起实验栈。

**文案**：新增 0、改已有 0（沿用 `cowork.masters.failed` 与 ERP 同步失败的已有说法）。

## 最终检查（提交 `3707b1739`）

| 检查 | 结果 |
|---|---|
| 本地全闸门 `gate.sh` | 322 步全过（rc=0） |
| 候选离线（生产镜像 `b27e0159`） | 第一轮 `test_cowork_workspace_import.py` 偶发失败（同时在跑闸门；单跑 9/9 过，本批未碰其代码），整轮重跑 LANE EXIT 0；已记共享「已知问题与结论」 |
| Flows `--changed --base origin/main` | 40 条流程、69/69 通过（2761 秒，自建栈 `pearnly-guideheld-lab`，跑完 `down -v` 删除并回读无残留；未回写 GitHub 状态） |
| code-review（medium） | A/B 段 3 条、题卡拒收段 2 条，均已修；最后「空科目表」段自查无新问题 |
| 文案 | 全批新增 0、改已有 0（`check-copy.py --report` 见 `2026-12-14-fix-guide-held-copy-report.md`） |

## 需要测试机 1 / 真机补验（合入前，主会话排）

1. ERP CC 引导直写采购 / 销售：同物料单位与票面不同（例如 รีม vs แพค）→ 结果卡「失败 · 单位「…」未在「…」中定义」；付款没定的仍「已跳过 · 未选付款方式」。
2. ERP CC 代录：开录前提交被拒 → 引导卡「失败 · 原因」，与代录块一致。
3. Cowork / ERP CC 引导题卡：出题后让账套资料变化（例如等资料读回）再作答 → 卡直接换成此刻的卡，不出「已不可选」红框、不停在点了不动。
4. Cowork 多台电脑同账套：一台读主档回空科目表 → 原来的账套资料不被盖掉，卡照常出题、可写。
5. ERP 同步主档遇空科目表读回 → 公司页显示同步失败、ERP 里客户 / 供应商 / 物料不被停用。

## 追加：第二车补验发回的问题（12-14，[car2-verify](~/pearnly-devtools/car2-1214/交接.md)，提交 `fc1d048da`）

补验结论（拼车 HEAD 278211ac0，测试机 1 源码 CC，账套 70EXP\TEST）：清单 1「失败 · 单位…」已被 D 取代、无法从真实入口复现；另一次真实失败（源码缺索引程序）卡上如实显示原因；清单 3 刷新后卡换成当时的题、无「已不可选」；清单 2、4、5 没造出来。下面四条是补验新发现。

| # | 现象 | 根因 | 修法 | 是否本分支同类 |
|---|---|---|---|---|
| P3 | 同图再传直写：结果卡多一行早已写成 HP691214-017 的旧票「待选择 · 已跳过」 | `intake.chat_records` 找「同一文件拆出的兄弟记录」只按指纹，把这个人以前那次上传（已提交）也列成这次的票；引擎确定时把复核卡留下的单一律记成 `held`（「待选择」），不管复核卡上写的是「已入账」 | 兄弟 = 指纹相同 **且** 收单时刻相同（拆出的随第一条，`SIBLING_SHARED`）；引擎确定时留下的单按复核卡那一行的原因记（码 + 已翻好的一句），结果卡照它说 | 是（结果卡原因不对） |
| P4 | 代录同图再传：结果卡「单据 · 已跳过」不带原因（交单 `skipped` 带 `already_entered`） | 结果卡只读代录交单的 `results` 里的失败，不读 `skipped`；交单只在一张都没交时才回 `skipped` | 结果卡读 `handed.skipped` 的原因（已入账、结果不明、不在待录清单…）；交单交了几张时也回没交那几张的原因 | 是（「已跳过」不说原因） |
| P2 | 没单号的税票复核卡「无法写入 1」不写原因（`low_confidence:invoice_no_missing`） | 共用原因表里没有写入前通用检查的码，卡上退回「无法写入」 | ERP 写账判定给写不了的单带单据页同一句（`pending.known_label`，此码为「部分字段无法确认」）；只补共用表里没有的码，码照留；判定事实契约新增可选 `reason_text`，引擎优先用它 | 是（不说真原因） |
| P1/P5 | 复核卡数量改 0 被收下；之后取卡 / 确定 / 改都 417「值无效」、卡消失改不回；这张坏票让同公司所有代录确定「失败 · 值无效」 | 改格只拦「不是数字」，不拦网页同一算法算不出的数（数量 ≤ 0）；代录预检 `_intake_precheck` 里算不出金额抛 `ValidationError`，`isolate` 只接数据类异常 | 改格：改前算得出、改后算不出（网页同一算法 `intake.totals`）不存，回「单号、日期或金额有误」；原来就是坏票的照样能改回来。预检：算不出金额的那一张报写不了「数据有误」（`read_failed`），别的原因照旧往外抛 | 原有问题（origin/main 同链路），按「顺手能修的当批修」并入 |

不改：直写对同图再写一张、代录跳过（已入账）——两边口径不同是既有决定（直写「推送不查重不拦」；代录同一张票已写进 Express 默认不再交、可勾「再录一次」，用户 11-09），本批只让代录那边说出原因，是否统一报主会话定。

同类核对（本追加）：
- 结果卡「已跳过」的三个来源都带原因了：直写确定时留下（产品回的 `docs`，上一轮）、复核卡留下（本轮）、代录交单跳过（本轮）。
- 写不了的原因句：ERP 由写账判定统一补（单据、收单记录、MR.ERP、收款同一出口 `precheck._check`）；Cowork 的事实本来就是翻好的一句，未改。
- 兄弟记录：`chat_records` 的调用方（代录上传卡、引导卡识别、CC 工具读回、收单状态）同一处改；LINE / 网页拆张不走这里。
- 坏数据隔离：Cowork 改格不经 ERP 入账算法，本批未改；数量 0 在 Cowork 的表现没测到。

测试：`tests/test_cc_guide_documents.py` 84 通过（新增 3 条：复核留下原因进结果卡、代录跳过原因、产品原因句）；`tests/test_erp_guide_documents.py` 18（改格算不出不存）；`tests/test_erp_write_precheck.py` 44（原因句，原有 3 条断言补 `reason_text`）；`tests/test_express_operator_code_cc.py` 57（交了几张时也回没交的原因）；镜像内 `test_cc_intake` 23（兄弟记录不含以前那次上传）、`test_operator_intake` 33（算不出金额只这一张写不了）。

文案：新增 0、改已有 0（用现有词条：单据页「部分字段无法确认」、「数据有误」、「已入账」、`Invalid value`）。

补验（合入前，测试机 1）：同图再传直写结果卡只列这次的票；代录同图再传结果卡「已跳过 · 已入账」；无单号税票复核卡写「部分字段无法确认」；复核卡数量改 0 被拒、卡不消失；（造一张坏票后）同公司代录确定其余单照常。

检查（提交 `fc1d048da` / `88bce10e4`）：本地闸门 322 步只差产品地图 1 处——改到共用件 `write_precheck/contracts.py`（判定事实加可选 `reason_text`），`cowork.line.postback.precheck` 需真机记录行（只能真机：LINE 官方号收图、出卡前问题）。按规则进拼车集成分支、由拼车窗口安排真机，做完带记录一起进 main。候选离线（生产镜像）119 组 LANE EXIT 0（第一轮 `fc1d048da` 有 2 个测试因替身缺翻译缓存报错，`88bce10e4` 补替身后通过）。文案新增 0、改 0。

## 追加：引导卡识别进度按页（主会话 12-14：70 页文件十来分钟一直「识别中 0/1」）

核实：引导卡识别那一行（`GuideUploadsLine`）的数是**份数**——「已读完的份数 / 交了几份」，排队中的也算读完；读完后的「已识别 n 张 / อ่านแล้ว n ใบ」里的 n 也是份数，不是票数。服务端 `uploads` 只回每份的状态，Cowork 识别任务本来有的逐页进度（`pages_done / page_count`，录入工作台等候页与代录上传卡片同一来源）在引导卡这一层被丢掉了。

修法：
- 共用层 `express_operator.shapes.guide_progress`：在读的多页文件带 `pages_done / page_count`，读完的带识别出几张票（`documents`）；只用真数。Cowork、ERP 的引导卡 `uploads` 都经它。
- 前端同一组件（ERP / Cowork 都用）：在读时写代录上传卡片现成的那句（`readingText`：读过一页起「识别中 n/m 页」，还没读完一页「识别中 · 共 m 页」，没有页数只写「识别中」）；几份同时在读按页数相加；交了几份时后面带「读完份数 / 共几份」，只交一份在读时不带；读完写「已识别 n 张」（n = 票数）。排队中不再算读完。没有新文案。
- ERP 的引导识别是整份一次读（`recognise`），服务端没有逐页进度：ERP 卡上照旧只写「识别中」，不造页数。要 ERP 也按页，得先在 ERP 识别里记逐页检查点，本批没做。

测试：`tests/test_cc_guide_run_ui.py` 13 通过（四语渲染：在读 12/70 页、还没读完一页、没有页数、两份一读一完、读完按票数）；`tests/test_express_operator_code_cc.py` 58（`guide_progress`）；`tests/test_cowork_guide_documents.py` 12、`tests/test_erp_guide_documents.py` 18（两产品 `uploads` 带上真数）。页面真点由本机并行补验窗口验。
