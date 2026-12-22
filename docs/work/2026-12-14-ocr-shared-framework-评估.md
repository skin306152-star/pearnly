# 评估：识别从收文件到出结果做成 ERP / Cowork 共用的标准框架（2026-12-14）

只读评估，不改代码。依据主线 c1aa854dd，以及在改的四条分支：`fix-ocr-segments-303bc6`、`ocr-post-rules-1fbff6`、`ocr-car3-1214`（识别第三车）、`fix-guide-held`（aed7a733c）。还参考了 ADR-009 / 022 / 023 / 024、`docs/development/architecture.md`，以及本窗口的限制核查（H13–H16、M15–M17、M27、M45）。

> **2026-12-22 更新**：第 1 步只做「标准结果结构」，进度不做。原因：共用进度已由第一批的 `pearnly_core/execution/reading.py` 承担，再建 `progress.py` 就是两套。读不出反复付费（H13）也已单独修掉，第 4 步相应变小。施工见 [第 1 步评估](2026-12-22-识别共用框架第1步-评估.md)。

## 结论（给用户看）

**现在差在哪**

识别的「下半截」已经共用：收原件、存原件、渲染、分段、调模型、Haiku 不行换 Opus、断点续读，三个产品走同一份代码。

「上半截」和「出口」两边各写各的：
- 排队方式：ERP 网页不走工作单，另走一条后台队列。
- 逐页进度：ERP 的 LINE 和 CC 没有接。
- 页数对不上或读不出：Cowork 标「读不出」，ERP 整份拒收。
- 读不出时的重试：Cowork 每 30 秒重读一次，不限次数，每次都付费；ERP 网页不重试，要人手动再传。
- 本公司税号从哪来：两边取法不同。
- 「拿不准」标记：模型每次都输出了，两边都没有存下来。
- 结果转换：两边各有一套，各丢各的字段。

结果就是一边修好了，另一边还漏着。今天这批暴露出来的 9 处差别，核实下来 **7 处是各写一套造成的缺口，2 处是业务本来就不同**。另有 1 处已经修好：ERP 网页一页多票 12-03 起每张都录。

**打算怎么统一**

在共用层加一个「识别作业」框架，文件头写明多产品共用，把这几件事收成一份：
- 受理与排队
- 扣费与查重
- 逐页进度
- 读不出与重试上限
- 页数对账
- 标准结果结构（含「拿不准」标记和读不出的页）
- 通知页面

产品侧只保留四样：本公司是谁（取法由产品告诉框架）、结果存进自己的表、业务上要问用户的题、文案与卡片。

**分几步、多久**

分 7 步，一步一个环节，每步都能单独验，不推倒重写。
- 写代码约 30–36 小时。
- 机器跑约 6 小时，包括金标回放和 549 回放（只有第 3、5 步会改变识别结果，需要回放）。
- 真实入口验证约 8 小时：网页、LINE、CC 引导、代录，两个产品各走一遍。
- 甲骨文识别服务不用重新部署。

第 1 步要等今天在改的三条识别分支合入后再动。有两件事现在就该按共用的方式做，免得返工：识别第三车给 ERP 销售接「拿不准」标记，以及票面客户编号的读出。详见第 4 节。

## 1. 现状对照表

「ERP 收单」指 LINE、CC 引导、代录三个入口，它们走同一个 `integrations/intake.py`。
「共用」指代码在 `pearnly_core` 里、两边调的是同一个函数。

| 环节 | Cowork | ERP 网页 | ERP 收单（LINE / CC 引导 / 代录） | 共用还是各写 | 用户看到的差别 |
|---|---|---|---|---|---|
| 收文件与原件存放 | 各入口都汇到 `files.service.create`，原件由 `originals.store` 定放哪（Claude 路线放甲骨文） | 直传加服务端登记，`recognition/originals.py` | LINE 在识别任务里再取件；CC 收到就存 | **共用**（ADR-024，`originals`）；上限都是 `originals/rules.py` 那一份：40MB、PDF 128 页 | 无 |
| 排队 | 共用工作单 `work.submit("cowork.invoice")` | **Frappe 后台任务**（`background.py`，3600 秒），不走工作单 | 共用工作单（`erp.line_intake` / `erp.cc_intake`） | ERP 网页单独一条 | ERP 网页遇到忙或限流只提示「稍后再试」；重试要整份重读 |
| 扣费与查重 | 受理和开读前各查一次余额；落库后按页扣费，扣费参考号保证不重复扣；网页每行用随机 key，同一文件再传会再扣 | 只在成功且是单据时扣；**每次生成新的扣费参考号** | 扣费参考号固定（按记录名），重试不再扣 | 计费底座共用；什么时候扣、参考号怎么起，各写各的 | 都按页扣，但「重试会不会重扣」两边、三个入口各不相同 |
| 渲染与分段 | `claude_ocr.pages` / `segments`：8 页一段，最多 24 段 | 同 | 同 | **共用** | 无。多帧 TIFF 只读第一帧，三个产品都一样（H15） |
| 调模型与升级 | `client.read` / `read_original`：Haiku → Opus，空明细补读 | 同 | 同 | **共用**；谷歌路线两边各写一套 | 无 |
| 逐页进度 | 每读完一段，`segments` 回调 `on_pages` → 缓存 `cowork:ocr-pages:*` → 推送 `pages_done` → 网页和 CC 卡显示「n/m 页」 | 有，自己写的 `recognition/progress`；8 页以内只会看到 0/1 → 1/1 | **没有**：调 `recognise()` 时不传 `progress`，`shapes.work_state` 只给「识别中」 | 回调共用；存放和推送各写一套 | ERP 的 CC 卡、代录、LINE 只显示「识别中」 |
| 页数对账与读不出 | 没读到的页标 `PAGE_UNREAD`、挂到前一张票上标红；页数对不上就抛 `result_incomplete`，落成程序错误 | 读到段数上限还有剩页：**整份拒收**，提示「超过 N 页」；任何一段读不出：整份读不出 | 同网页；LINE 只说「请重发」，不说原因 | 各写一套（`to_pipeline` 对 `to_raw`） | 同一份文件，Cowork 出结果并标红缺页，ERP 整份不收。分段分支改完后缺页可能在中间，「超过 N 页」的说法就不准了 |
| 识别后规则 | 本公司税号原来**按工作空间**取；`client.read` **没传本公司税号**，所以共用层的税号纠错（`fix_own_tax`）对 Cowork 不起作用；票种用共用对照表 | 按 `ERP Company` 取；采购有纠错、剔除本公司开的票、拒收贷项通知单；**销售不传本公司税号** | 同网页 | 票种对照表和税号纠错共用；本公司从哪取、剔除和拒收各写一套。`ocr-post-rules` 分支已把本方名称、分店号、空明细行收成一份 `settle` | 同一张票，两边的本方纠错和票种可能判得不一样 |
| 结果落库结构 | `Cowork OCR Batch` 加每张票一条 `Cowork OCR History`（一页多票用 `source_index` 展开） | 第 1 张回到表单，第 2 张起 `keep_web` 各建一条 `ERP LINE Intake` | `ERP LINE Intake` 每张一条，加 `_sibling` | 各写一套；两个转换函数各丢不同的字段（Cowork 丢单位，ERP 销售没有卖方名称） | 「一页多票只录第一张」**12-03 已修**；`purchasing/recognition.py:216` 还留着一句过时注释 |
| 「拿不准」标记 | 模型输出了 `uncertain`；转换时**丢掉** | 转换时**丢掉** | 丢掉 | 模型输出共用，两边都没接。第三车正在接，接得不对称，见第 4 节 | 读不清的格子没有标出来 |
| 失败与重试 | 读不出抛 `Deferred(30)`，**不限次数**，每次重新付模型费，直到 1800 秒排队时限（H13）；CC 对话还会换 key 再交，最多 5 次，每次扣费 | 不自动重试；手动重试再付一次模型费，用户只在成功时扣一次 | 跟 Deferred 规则走，但读不出时 ERP 直接报错、不抛 Deferred；有断点 | 重试框架共用；读不出算 Deferred 还是失败，各定各的 | Cowork 用户看到一直在「识别中」，我们一直在付钱；ERP 用户看到失败 |
| 通知页面 | 共用推送 `pearnly_ocr_work` 加 `notify_result`；网页轮询兜底，60 分钟后标超时（M15） | 自己的推送事件 `pearnly_erp_recognise` 加轮询 | 共用推送；LINE 先把要人定的题问完再回 | 半共用 | 事件名、超时口径不一致 |

## 2. 哪些差别是有意的，哪些是缺口

**有意的，业务本来不同，保留：**
1. 本公司从哪来：ERP 按单据所属的公司，Cowork 按账套、对话或规则所属的公司，没有线索才退回工作空间。来源该不同，但「拿到本方以后怎么用」应该同一份。
2. LINE 收单问的题：Cowork 问推送目标和入账方式，ERP 问供应商和已付未付。
3. 结果存进各自的表：两边存法不同可以，但存进去的字段应该从同一份标准结构来。
4. 文案与卡片：按 ADR-009 归产品。

**各写一套造成的缺口：**

| # | 缺口 | 吃亏的一边 |
|---|---|---|
| 1 | 逐页进度 | ERP 收单（LINE、CC、代录） |
| 2 | 页数对账：缺页就整份拒收，提示还不准 | ERP |
| 3 | 读不出：不限次重读、反复付费 | Cowork |
| 3 | 读不出：不重试、整份重付 | ERP 网页 |
| 4 | 本公司税号没传进共用的纠错 | Cowork |
| 4 | 销售不传本公司税号 | ERP 销售（`ocr-post-rules` 在修） |
| 5 | 「拿不准」标记没落库 | 两边 |
| 6 | 结果转换各丢字段（单位；销售没有卖方名称） | 两边 |
| 7 | 网页不走工作单，没有断点、没有统一进度 | ERP 网页（M17） |

另有 1 处已修：ERP 网页一页多票。另有 1 处只在 Cowork 有，要不要两边一致要先评估：明细去重会删掉合法的重复行（限制核查 H16）。

## 3. 共用框架方案

### 模块边界

新增 `pearnly_core/recognition_job/`，文件头写「多产品共用：识别作业的标准流程」，登记进 `architecture.md` 的共用包清单。它只编排、不认识产品的表。产品通过 hooks 接入，照 `pearnly_express_operator` 的接法。

| 文件 | 管什么 | 现在在哪 |
|---|---|---|
| `admit.py` | 受理：查余额、查重、统一扣费参考号（按原件 sha256 加用途 加产品记录）、`work.submit` | Cowork `ocr/execution/service.py`、ERP `intake.receive*`、ERP 网页 `background.start` |
| `run.py` | 跑一份：取原件 → `claude_ocr.client.read(own_tax=…, on_pages=…)` → 断点 → 出标准结果 → 交产品落库 → 扣费 → 通知 | Cowork `workflow.run`、ERP `intake.run` / `run_chat`、`background.run` |
| ~~`progress.py`~~ | **不建（2026-12-22 改）**：共用进度已由第一批的 `pearnly_core/execution/reading.py` 承担，不另做一套 | — |
| `outcome.py` | **标准结果结构**（见下） | 现在是两个转换函数：`to_pipeline` 和 `to_raw` |
| `unread.py` | 读不出与页数对账：缺页清单（`pages_unread`，可以在中间）；整份读不出时最多再读 **1 次**，仍然不出就落「读不出」终态，不再无限重读 | Cowork `results.py` / `claude.py`、ERP `recognition/claude.py:80-85` |
| `own_party.py` | 本方的**用法**：拿到本方税号、名称、分店后，传进 `client.read`，统一做纠错、剔除本公司开出的票、补买方 | ERP `purchasing/recognition.py`、`checks.py`；Cowork `access/own_company.py`（分支） |

**产品侧只保留：**
- 本方从哪来：hook `pearnly_recognition_own_party(record) → {tax, name, branch}`
- 标准结果存进自己的表：hook `pearnly_recognition_persist(outcome, record)`，Cowork 存 History，ERP 存 LINE Intake
- 业务题与卡片，以及「不是本产品要的票」怎么处理（例：ERP 采购遇到贷项通知单）
- 文案

谷歌路线（`pearnly_core.ocr` 加两边各一套的读法）先不动。生产全部租户走 Claude，谷歌只剩兜底，不值得为它先统一。

### 标准结果结构（两边的转换都从这里出发）

```
Outcome:
  pages_total, pages_read, pages_unread[]   # 页数对账
  docs[]:
    pages[]                                 # 源页号
    kind / kind_code                        # 共用票种对照
    seller{tax, name, branch, branch_text}  # branch_text 单独一栏，与 party-file-choice 的约定一致，不塞 notes
    buyer{tax, name, branch, branch_text, customer_no}
    number, date, totals{net, vat, total, printed_total}
    lines[]{name, qty, unit, price, amount} # 单位不丢
    uncertain[]                             # 拿不准的栏
    reasons[]                               # 升级与检查的原因（why / why_after）
  own_party{tax, name, applied}             # 本方纠错做了什么
  billing{pages, reference}
```

### ERP 接入要改的

| 要接的 | 改哪里 |
|---|---|
| 逐页进度 | `intake.run` / `run_chat` 传 `on_pages` 进共用的 `execution/reading.py`（第一批已做，见第 2 步）；`operator.uploads` 和 `guide_documents.uploads` 改读 `shapes.upload_state`（Cowork 已经在用这个） |
| 页数对账 | `recognition/claude.py` 不再整份 `throw`，改按 `pages_unread` 标「读不出 / 需人工」；网页提示改用已有的「读不出」说法（改已有文案，先列清单给用户看） |
| 拿不准标记 | `to_raw` 换成从 `Outcome.docs[].uncertain` 取；采购和销售表单、CC 卡、复核原因三处都接 |
| 重试与上限 | 网页改走工作单（M17）；读不出时按 `unread.py` 的规则走，两边一致 |

### 迁移顺序

一步一个环节，每步都能单独验：

| 步 | 做什么 | 怎么验 | 改识别结果？ |
|---|---|---|---|
| 1 | 建 `recognition_job/outcome.py`；Cowork 的 `to_pipeline`、ERP 的 `to_raw` 都改成从 `Outcome` 出发（字段一个不少）。**已做（2026-12-22）**；进度不在本步 | 两边转换前后逐字段比对，549 份旧结果回放 0 差异 | 否 |
| 2 | **先核对再定**：第一批的 `execution/reading.py` 已给 ERP 收单接上进度，合入后只补缺的。原计划：ERP 收单接逐页进度（`on_pages` 加 `upload_state`） | ERP 的 CC 引导卡和代录上传 20 页文件，看到 n/m；LINE 不变 | 否 |
| 3 | `own_party`：Cowork 也把本方传进 `client.read`；ERP 销售同样传 | **金标回放、549 回放**（Cowork 的纠错开始生效，结果会变） | **是** |
| 4 | `unread.py`：两边缺页都标读不出；整份读不出最多再读 1 次；扣费参考号统一 | 造缺页和读不出的样本（分段分支的 dense 样本），两边结果一致、付费次数对得上 | 否（只改处理方式） |
| 5 | 「拿不准」标记两边落库、接界面（网页复核、CC 卡、复核原因；LINE 等文案） | 金标里挑拿不准的样本，两边网页和 CC 卡都标出来 | 是（复核原因变了，要回放看推送拦截率） |
| 6 | ERP 网页改走工作单，`background.py` 只保留进度推送的兼容 | ERP 网页上传长文件，中途重启 worker，续读且不重扣 | 否 |
| 7 | 收尾：删掉两边重复的转换和进度代码，架构检查登记 | 架构检查、产品地图、共用件连带回归闸门 | 否 |

## 4. 与今天在改的分支的关系

| 分支 | 关系 | 建议 |
|---|---|---|
| `fix-ocr-segments-303bc6` | 只改共用层的分段和重读，两边都受益；但缺页之后怎么表达仍各一套，ERP 的「超过 N 页」会变得不准（记录 §8 已承认） | **先合入**；ERP 改说法放到第 4 步，不在这条分支里补 |
| `ocr-post-rules-1fbff6` | 唯一两边对称接上的：共用 `settle`；Cowork 改为按公司取本方；ERP 销售补传本公司税号 | 先合入。分店号并进 `notes` 这一点和 `party-file-choice-f6f9d2` 的「`buyer_branch_text` 单独一栏、不进 notes」**冲突**，合入前两边先对齐，以单独一栏为准 |
| `ocr-car3-1214`（识别第三车） | 「拿不准」两边都接了，**但 ERP 不对称**：采购网页接了，**销售网页实际看不到标记**，复核原因没接（Cowork 接了，有原因的票不进自动推送），LINE 两边都没接。它的记录还没提交 | **现在就改**：第三车把标记接到 ERP 销售表单和 ERP 复核原因（`recognition/checks.py`），并把取 `uncertain` 的代码写成一个共用小函数，放在 `claude_ocr` 或 `tax_documents`，两边调同一个，第 5 步直接沿用 |
| `party-file-choice-f6f9d2` | 票面客户编号（`buyer_customer_no`）只接了消费端，ERP 的 `to_raw` 和共用 `choices` 会读它；**识别器本身还没读出这个字段**，Cowork 的转换也不带 | **现在就定**：读出放在共用层（`claude_ocr/spec.py` 加字段），两边转换都带上，不要只给 ERP 接。归第三车还是另开，由主会话定 |
| `fix-guide-held`（aed7a733c） | CC 卡的「n/m 页」只接了 Cowork；记录写「ERP 整份一次读、没有逐页进度」不准确：ERP 网页有进度，只是收单这条路没传 | 先合入；第 2 步补 ERP 收单。**进度改成共用的这件事不要在这条分支里顺手做**，它已经有 18 个提交，避免把它拖大 |

要等合入后才做的：第 1–7 步全部，因为都要动这几条分支改过的 `claude.py` / `to_raw` / `segments`。
现在就该按共用方式做的：第三车的 ERP 销售加复核原因，客户编号在共用层读出。

## 5. 工作量、风险、闸门

| 步 | 写代码 | 机器跑 | 真实入口验证 |
|---|---|---|---|
| 1 结构与进度 | 6 小时 | 549 回放 1 小时 | — |
| 2 ERP 进度 | 3 小时 | — | ERP 的 CC 引导、代录各 1 次，约 1 小时 |
| 3 本方 | 3 小时 | 金标加 549 回放 2 小时 | 两边采购、销售网页加 LINE，约 2 小时 |
| 4 读不出与重试 | 6 小时 | dense 样本 1 小时 | 两边网页、CC，约 1.5 小时 |
| 5 拿不准 | 5 小时 | 回放 1 小时 | 两边网页加 CC 卡，约 1.5 小时 |
| 6 ERP 网页走工作单 | 5 小时 | — | ERP 网页长文件、重启续读，约 1 小时 |
| 7 收尾 | 3 小时 | 闸门 1 小时 | — |
| 合计 | 约 31 小时（含评估与文档约 36 小时） | 约 6 小时 | 约 8 小时 |

**风险**
- 第 3 步让 Cowork 的税号纠错开始生效，Cowork 的结果会变（ERP 一直是这样）。按 ADR-022 要求，「原来对、改后错」必须为 0，不为 0 不合入。
- 第 6 步会改变 ERP 网页的排队方式：工作单每租户只能有 50 份在等，网页上传也会占这些名额。要先确认网页高峰不会挤掉 LINE 和 CC 的名额，必要时网页单独计数。
- 第 1 步是两个转换函数的机械搬移，必须与业务修改分开提交（架构要求）。

**闸门**：每步都过架构检查、产品地图、共用件连带回归（`claude_ocr`、`originals`、`express_operator.shapes` 都是登记的共用件），以及 code-review medium。第 3、5 步另过金标回放和 549 回放。

**甲骨文识别服务**：`client.read` 本来就有 `own_tax` 和 `on_pages` 参数，`server.py` 不用改，**不需要重新部署甲骨文**。如果以后把重试上限挪到服务端，再另评估。

## 6. 同一原则推广：识别以外的「同一件事两套做法」

只列名字，供以后排期：

1. Express 推送的准备与派发：规则共用 `express_rules`，准备、冻结、派发各写一套。
2. CC 桌面版的机器通道：Cowork 用自己的 `companion`（`exp_` 令牌），ERP 用共用的 `cc_desktop`，已登记为技术债。
3. Express 主档读回：Cowork 存进账套资料，ERP 建自己的主档；空科目表那次两边分别修。
4. 本公司身份：工作空间或公司主档，对 `ERP Company`。
5. 记住的选择：存放的维度不同。
6. CC 引导出题来源：同一个核心，两个适配器，上传状态的来源不同。
7. 代录来源：Cowork 带页数，ERP 只看状态。
8. 写账前置判定：`precheck_source` 对 `express/precheck`。
9. CC 待处理：`pending_api` 对 `express/pending`。
10. MR.ERP 推送：两套 runner。
11. LINE 识别结果卡：Cowork 照 ERP 的样子另写了一份。
12. 团队与权限：Cowork 文件头写着「照 ERP」另写。
13. 往来单位匹配：分层匹配对 `match_party`。

（LINE 富菜单按 ADR-009 是有意各一份，版式已共用，不算。）

## 要主会话 / 用户定的事

1. **识别第三车现在就补 ERP 销售的「拿不准」标记和复核原因**，取标记的代码写成两边共用的小函数？
2. **票面客户编号**在共用层读出、两边都接：归第三车，还是另开一个窗口？
3. **读不出的统一规则**：整份读不出最多再读 1 次，然后落「读不出」终态，不再每 30 秒无限重读、反复付费？
4. **ERP 缺页不再整份拒收**，改为标「读不出 / 需人工」，与 Cowork 一致？涉及改已有文案，到时先列清单。
5. 分店号：以 `buyer_branch_text` 单独一栏为准？这样 `ocr-post-rules` 合入前要改掉并进 `notes` 的做法。
6. 7 步迁移排进主线：等三条识别分支合入后开始，一步一批跟主线走？
