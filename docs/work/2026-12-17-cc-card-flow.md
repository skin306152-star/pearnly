# CC 卡片出卡时机与已答收起：盘点 + 方案（只出方案，未改产品代码）

- 分支 `pearnly/cc-card-flow-8b8ce2`，基线 origin/main `04b5f05a4`。本步只读代码、跑本机实验栈截图，没有改产品代码、没连生产、没碰测试机。
- 路径缩写：`K/` = `apps/pearnly_core/pearnly_core/`，`C/` = `apps/pearnly_cowork/pearnly_cowork/`，`E/` = `apps/pearnly_erp_portal/pearnly_erp_portal/`，
  `F/` = `frontend/assistant/src/`，`D/` = `companion/src/companion/express_operator/`。行号以基线为准。
- 截图：`~/pearnly-devtools/cc-card-flow-1217/`（`<流程>.png` 每条流程一张长图；`steps/<流程>-new-desktop/` 是分步原图）。
- 范围：只管「什么时候出卡、出几张、答完怎么收」。题目里写什么（题名、行信息、原件）归 ask-redo-1216，不在这里。

## 0. 用户原话与口径

- 用户 12-16 晚真机：「现在的卡片问题好像都是全部一起冒出来，没有按照依次顺序来，而且确定过的卡片不会消失，还停在历史里，这让人不知道如何下手」
  「如果确定这一步要多个问题，就一张卡片多个问题一起出，然后做做做，然后有问题再出卡……又或者把所有问题一起积累起来，就像网页端一样，录入这批次，要答的答了，最后全部一起写入」。
- 主会话口径（同 11-04「开始前一张卡一次问完」）：写入前能知道的问题全部攒进同一张卡（翻页），整批答完再一起写；只有写入那一刻电脑上才冒出来的
  问题另出卡，且同一轮冒出来的并成一张；答过的卡收起（一行结果或明显不可再操作）。Cowork / ERP、直写 / 代录一套。

## 1. 实测截图（本机实验栈）

- 栈：自己的一套回归实验室 `pearnly-ccf-lab`（口 18981–18983，线上同一镜像，挂本工作树 `04b5f05a4` 源码），用完已 `down -v` 删除。
- 跑法：仓库流程用例原样，外面包一层给每步加截图（`~/pearnly-devtools/CCF-shots.py`，不改仓库）。18 条流程 + 1 条本地变体，电脑宽度、`new` 数据集，**19/19 通过**。
- 限制：仓库流程用例每条只备 1–2 张票、实验栈没有真 CC 桌面版。为看「一批几张、写入中冒题」，另写了本地变体
  `ccf.operator.round`（`~/pearnly-devtools/cc-card-flow-1217/variant/ccf_operator_round.py`，照 `cc.operator.dialog-choice` 改成 4 张：
  2 张停在同一个 Express 提示框、1 张停在 Express 选公司、1 张一般失败），电脑回执由脚本写入，同仓库用例的做法。
- 截图只拍视口（对话在内部滚动），长图是各步竖拼。

| 长图 | 看什么 |
|---|---|
| `ccf.operator.round.png` | **同一轮 4 张卡同时出现**：同一个提示框问了 2 遍（两张一样的题卡）、选公司一张「重试」卡（上面的「写入 Regression Lab 的 Express」已写明账套）、一般失败一张「重试」卡；4 张都全尺寸可点。实测读数：提问卡 2、代录卡 2、重试按钮 2 |
| `cc.operator.dialog-choice.png` | 写入中冒出的题卡排在「资料 / 写入…开始」那一行**上面**（顺序倒了） |
| `erp.cc.operator.intake.png` | 代录打字路径：开始前题卡浮在输入框上；答完收成一行「写入 …」（收得好的例子） |
| `cowork/erp.cc.guide.{purchase,sales}.png` | 直写：一张引导卡复核 → 写入，结果卡全尺寸留着 |
| `cowork/erp.cc.guide.operator-{purchase,sales}.png` | 代录菜单路径：同上，结果行「录入中」 |
| `cowork.cc.guide.held-reask.png` | 复核卡「待选择」那组重新出题（同一张卡原地转回出题，这是要推广的做法） |
| `cowork.cc.guide.wait-parties-purchase.png` | 等电脑读主档 → 读到后同一张卡自己转出题 |
| `erp.cc.guide.collection.png` | 收款：同一张卡按依赖一步一题（客户 → 发票 → 收款方式），结果卡全尺寸 |
| `erp.cc.guide.pending.png` / `cowork.cc.guide.pending.png` | 待处理卡 + 另开一张单据引导卡，两张上下排着；尾部「需要处理」框同时还列着同一张单 |
| `cowork.cc.guide.folder-task.png` | 文件夹任务：只有结果，没有作答 |
| `cowork.cc.approval-cards.png` | 对话推送 / 删除等允许卡（四语） |
| `erp.cc.guide.purchase-composer.png` | 输入框里带业务发送的路径 |

## 2. 盘点：各流程从上传到写完出几张卡

卡的种类（各流程共用，代码位置见第 2.2 节）：引导卡（菜单路径，`pearnly.guide` 事件，一张卡原地变形：交文件 → 识别 → 出题 → 复核 → 结果）、
引导允许卡（打字路径 `pearnly_guide`）、提问卡 `ask_user`、写入计划卡 `pearnly_write_plan`、代录开始卡 `operator_start`、代录补问卡 `operator_choose`、
继续卡 `operator_resume`、允许卡（门控工具）、提醒卡 `pearnly.notice`、待处理卡 / 「需要处理」尾框。

### 2.1 每条流程

| 流程 | 现在依次出现的卡（同时可见的用 + 连） | 一次冒几张 | 答完 / 结束后的样子 |
|---|---|---|---|
| Cowork / ERP 直写 · 采购 / 销售（菜单） | 引导卡 1 张：交文件 → 识别 → **出题第 1 轮**（账套没定时只有账套题）→ **第 2 轮**（ERP 先问付款 / 行 / 仓，答完才判得出科目、对方；Cowork 方向判不出先只问方向）→ 等电脑读主档时**第 3 轮** → 复核 → 写入 → 结果 | 1 张，但出题最多 3 轮 | 结果段**全尺寸永远留着**；同一对话做几批就堆几张全尺寸卡。写入时才要选：Cowork 只记成结果行「留下」、**不出卡**；ERP 只发网页弹窗事件、**对话里没有卡** |
| 直写（打字 / 对话） | 引导允许卡 + 写入计划卡（同一轮回复两张）；存货科目组、MR.ERP 菜单还各走一张单独允许卡；推送结论晚到每张单一条提醒 | 2–4 张 + 每单 1 条 | 允许卡收成两行；写入计划卡纯展示 |
| Cowork / ERP 代录 · 采购 / 销售（菜单） | 引导卡（开始前题：再录不录、入没入账、他月照录，**每张单一题**）+ 「资料」行 + 「写入 … 开始」行 → 每张单一行进度 → 写入中**每张没写成的单一张补问卡** → 整批停一张继续卡 → 收尾消息 | 写入中：N 张没写成就 N 张卡（实测 4 张票同轮 4 张，同一提示框问 2 遍） | 补问卡答完收两行；但只有「要选」（`choice_needed*`）一类前端会并；选公司、提示框、菜单、失败重试、结果不明各一张 |
| ERP 代录（打字，`erp.cc.operator.intake`） | 开始前题卡（浮在输入框上）→ 写入计划 → 开始 → 同上 | 同上 | 开始卡答完收成一行（好）；但「已答」只记在页面本地，刷新后题重新出、可再答 |
| ERP 收款 | 引导卡 1 张，一步一题：客户 → 发票 → 收款方式 → 复核 → 结果 | 1 张 | 结果全尺寸留着 |
| 待处理（Cowork / ERP） | 待处理卡 → 选好后**另开**一张单据引导卡；尾部「需要处理」框在服务端重取前仍列同一张单 | 2 张 + 尾框 | 待处理卡留一行结果，引导卡同直写 |
| 文件夹任务结果 / 待处理日报 | 提醒卡 1 张（无作答） | 1 张 | 看过照留 |
| 对话推送（ERP `erp_push_documents`、Cowork 推送 / 删除允许卡） | 允许卡 → 推送 → 结论晚到**每张单一条提醒** | 1 + N 条 | 允许卡收两行；按钮无 disabled，确认失败时门放回 |

### 2.2 出卡与收卡的代码位置

| 卡 | 谁发、何时 | 是否同时出、几张 | 答完怎么收（前端） |
|---|---|---|---|
| 引导卡（菜单） | `K/assistant/guide/run.py:615-647` 开；`K/assistant/guide/documents.py:387-451` `stage` 现算阶段与题；开新的会把旧的作废（`run.py:636-639`） | 每次运行 1 张；同对话多次运行各留一张 | 取消 / 失效收成一行（`F/lib/guide-run.ts:210`、`guide-run-card.tsx:276-293`）；**结果卡 `GuideResultCard` 全尺寸、`phase="answered"`**（`F/components/tool-uis/guide-review.tsx:476-524`） |
| 第 2 轮题 | `documents.py:435-437` 注释明写「记录题定了以后账本题才判得出来，会是第二轮新题」；ERP 记录题 `E/express/operator.py:421` | 同卡新一轮 | — |
| 账套题 | 共用账套题 `documents.py:117-135`（对话账套已定就不出，正确）；产品给的 `account_set` / `current_book` 属「做不做」类，后台给了值也照问（`K/write_precheck/guide.py:29,37-40`）；Cowork 拿不到本对话账套时加 `current_book`（`C/assistant/precheck_source.py:69-93,197-198`）；ERP `conversation.wanted_for` 回 None 时停在 `choice:account_set`（`E/express/prepare.py:211-216`、`E/express/conversation.py:97-131,155-162`） | — | — |
| 存货组 / MR.ERP 菜单 | 单独允许卡 `cowork_stock_group` / `cowork_mrerp_setup`（`C/assistant/tools.py:5167-5203`） | 另成卡 | 允许卡两行 |
| 代录补问卡 | `K/express_operator/feed.py:287-293`：**每张 `not_done` 且不是整批停的单一张** `operator_choose` | N 张同一时刻 | 前端只把 `choice_needed*` 并成一张（`F/components/tool-uis/operator-choose.tsx:21-45`，其余照画）；已答靠本地 `sent`（:80） |
| 选公司 | 电脑端配方 `company_pick` 没核过或登记表查不到就停（`D/session.py:281-290`）；服务端开始卡上的账套没传给这一步 | 每张单一张 | 同上 |
| 继续卡 | `feed.py:296-308`，整批停只一张（已合并） | 1 | `cardPhase` |
| 代录开始卡 | `feed.py:216-227` | 1 | 只看 `part.result===undefined` + 本地 `sent`（`F/components/tool-uis/operator-start.tsx:138,154`）；不认服务端失效 |
| 直写写入时要选 | Cowork 推送回 `needs_choice`：引导卡路径只记「留下」（`C/assistant/guide_documents.py:300-305`）；打字路径要模型再调一次 `pearnly_guide` | 0 或 1 张新卡 | — |
| ERP 后台写入停在要选 | 只发 `NEEDED_EVENT` 网页事件（`E/express/push.py:698,1036,1039`） | 对话里 0 张 | — |
| 推送晚到结论 | `K/assistant/push_followup.py:83-107` 每张单一条 `pearnly.notice` | N 条 | `seen` / `carried` |
| 待处理 | `E/express/cc_guide_pending.py:1-6`、`F/components/pending.tsx:529-581` 选好后 `startGuide` 另开引导卡 | 2 张 + 尾框 | 待处理一行；尾框到重取才消失 |
| 浮层 | `F/lib/approval-card.ts:145-161` 挑**最早**一张待答卡浮到输入框上；其余待答卡照旧全尺寸可点 | — | 没有「只激活最新 / 被取代」状态 |

## 3. 分类

### A 类：本可在开始那张卡里一起问、却单独 / 分轮弹出（缺陷）

| # | 现象 | 原因（代码） |
|---|---|---|
| A1 | 账套没定时第一轮只问账套，答完才出其余题 | 产品判定拿不到账套只回「要账套」（`documents.py:117-135,435-442`）；而对话上方本来就有账套选择，正常对话账套已定 |
| A2 | ERP 先问付款 / 行 / 仓，答完才出科目、对方（第 2 轮） | `documents.py:435-437` 依赖题等记录题答完才判；没有用预选值先判一遍 |
| A3 | Cowork 方向判不出时只问方向，其余等下一轮 | `C/assistant/precheck_source.py:186-193` |
| A4 | 存货科目组、MR.ERP 菜单另成允许卡（打字路径） | `C/assistant/tools.py:5167-5203` 没并进判定题 |
| A5 | 对话账套已定，写入时仍另出一张「请在 Express 中选择公司」（昨晚云端实例就是这一类） | 开始卡定的账套没随交单带到电脑那一步，电脑配方 / 登记表对不上就停 `company_pick`（`D/session.py:281-290`）；服务端产品判定回 None 时也会再问（`E/express/conversation.py:97-131`） |
| A6 | 待处理选好后另开一张引导卡，待处理卡、引导卡、尾框三处同列一张单 | `pending.tsx:544-556` `startGuide` 新开运行，尾框等服务端重取 |
| A7 | 打字路径引导允许卡 + 写入计划卡同一轮两张 | `K/assistant/guide_tool.py:60-86` 与 `write_plan.py:269` 各出一张 |

### B 类：确实只能写入那一刻才知道，但没有并成一张

| # | 现象 | 原因（代码） |
|---|---|---|
| B1 | 代录写入中每张没写成的单一张补问卡；同一提示框（同指纹）、同一对象问 N 遍；选公司、菜单、失败重试、结果不明各成一张（实测 4 票 4 卡） | `feed.py:287-293` 按单出卡；前端只并 `choice_needed*`（`operator-choose.tsx:34-45`） |
| B2 | Cowork 直写写入时要选：引导卡只记「留下」不出题；打字路径另出新卡 | `guide_documents.py:303-305`；`C/assistant/tools.py:1058-1062,1284-1287` |
| B3 | ERP 后台写入停在要选：对话里没有卡，只有网页弹窗事件（对话里成了死角） | `E/express/push.py:693-698` |
| B4 | 推送结论晚到：每张单一条提醒 | `push_followup.py:104` |

（继续卡 `operator_resume` 整批停只出一张，已经是合并的，不算。）

### C 类：答过 / 结束了仍像可操作，或收法不一

| # | 现象 | 位置 |
|---|---|---|
| C1 | 引导结果卡全尺寸永远留着，一个对话做几批就堆几张大卡（用户说的「确定过的卡不会消失」主要是它） | `guide-review.tsx:476-524` |
| C2 | 代录开始卡「已答」只存在页面本地，刷新后题重新出、可再答 | `operator-start.tsx:138,154` |
| C3 | 代录补问卡的提问分支同样本地 `sent` | `operator-choose.tsx:80` |
| C4 | 同一时刻多张待答卡全尺寸可点；浮层挑最早一张，和对话里看到的顺序不一致 | `approval-card.ts:145-161` |
| C5 | 结束态各卡不一：代录卡 `ended` 没状态行、引导允许卡 `ended` 整张不画、允许卡 `ended` 只剩问话 | `operator-card.tsx:66-82`、`guide-card.tsx:235`、`approval-bar.tsx:117` |
| C6 | 写入中冒出的题卡排在「写入 … 开始」那一行上面（截图 `cc.operator.dialog-choice`） | `feed.py` 时刻锚点：补问卡按 `done` 时刻、开始卡按 `anchor` |
| C7 | 允许卡按钮没有 `disabled`，只靠点后乐观收起；确认失败门放回 | `approval-bar.tsx:137-142` |

合计：**A 7 条、B 4 条、C 7 条**。

## 4. 方案

### 4.1 统一规则（四条）

1. **同一对话同一时刻最多一张待答卡。**
2. **开始前一张卡攒全部可预知的题，翻页答。** 账套（对话没定时排第 1 页）、记录题（付款 / 行 / 仓）、依赖题（科目、对方：先用记录题的预选值判出来）、
   存货组 / MR.ERP 菜单、代录的再录 / 入没入账 / 他月照录，全部在同一张卡里。前面某页改了答案，后面依赖它的页**在卡内即时重判、原地换题**，不提交、不出新卡、不叫「第 2 轮」。
   等电脑读主档的票照旧在同一张卡里转圈，读到后在同一张卡里补页（`wait-parties` 现做法）。
3. **写入中才冒出的题：同一轮并成一张补问卡。** 「一轮」= 从这次交单到电脑停下等人的这一刻，这一批里所有停下的单。卡内同类同对象（同提示框指纹、同公司、同对象）只问一次，一页一题；
   一般失败的并成一页「N 张 · 重试 / 跳过」；结果不明每张一页「已入账 / 没有入账」。整张答完一次交回、接着录（不再多点一次「继续」）。
   直写同样：Cowork 推送回要选、ERP 后台停在要选，都让**原来那张引导卡原地转回出题**（复用 `reask_held` 的做法），不另开卡、不只记「留下」、不只发网页弹窗。
   开始卡已定的账套随交单带下去，电脑不再为账套另问；真查不到时这一题进同一张补问卡。
4. **答过 / 结束的卡收成一行。** 形如「采购 · 已写入 3 张 · 留下 1」「付款方式等 4 项 · 已答」「写入 Regression Lab 的 Express · 开始」，右端展开箭头；
   展开只读看当时的答案、单号、下载，没有任何可点的按钮。当前这一张（正在写、等结果的）保持展开；后面一出新卡或新消息，前一张自动收起。
   已答 / 已失效一律以服务端为准，不靠页面本地。
   依据（Claude Code）：已完成的工具调用是一行「动作 · 摘要」，点开看详情；已答的提问只剩问题与所选答案一行；只有当前在等人的那一个是展开、可操作的。用户「不知道如何下手」的根因
   是历史里有好几张同样大、同样有按钮的卡，收成一行后视线只落在唯一展开的那张上。

### 4.2 改在哪一层

- **共用层一处决定「出卡时机与合并」**（服务端）：
  - 开始前攒全：`K/assistant/guide/documents.py` `stage` / `card_for` 一次判全，依赖题用记录题预选值先判（A1–A3）；产品钩子（Cowork `precheck_source`、ERP `operator.py` / `prepare.py`）
    补「给定预选值再判」的入参；存货组 / MR.ERP 菜单并进判定题（A4）；打字路径写入计划并进引导卡复核页（A7）。
  - 写入中并卡：`K/express_operator/feed.py` 由「每单一张 `operator_choose`」改成「每轮一张」（工具名不变，参数带这一轮的单与分组后的题），
    交回走现有 `task_answer_many`（`K/express_operator/api.py:410`）扩到提示框 / 选公司 / 菜单 / 重试 / 结果不明（B1）；
    直写写入后要选回到原引导卡出题（Cowork `guide_documents.py`、ERP `push.py` 经共用 `guide/run.py`，B2、B3）；晚到结论同轮并一条（`push_followup.py`，B4）；
    待处理选好后在同一张卡里接着走、尾框不再列已在卡里的单（A6）；补问卡时刻排在开始行之后（C6）。
  - A5 的类规则（账套随交单带下去）与云端线正在修的那个具体缺陷对齐：载荷字段由云端线定，本方案只要求「开始卡已定的账套不再在电脑那一步另问」。
- **前端一处决定「已答形态」**：`F/components/tool-uis/card-frame.tsx` 的 `CardLine` 扩成统一的收起形态（一行 + 展开只读，用 `components/ui` 现有折叠组件），
  所有卡组件 `phase !== "ask"` 一律走它（C1、C5）；结果卡在不是最后一张时收起；代录开始 / 补问卡的已答改看服务端结果（C2、C3）；
  浮层与对话里只认同一张待答卡（C4）；按钮在提交中与提交后 `disabled`（C7）。

### 4.3 逐条流程改前 / 改后

| 流程 | 改前 | 改后 |
|---|---|---|
| 直写菜单（Cowork / ERP × 采购 / 销售） | 1 张卡、出题最多 3 轮；写入后要选：Cowork 只「留下」、ERP 对话里没卡；结果卡全尺寸堆着 | 1 张卡、1 次出全（依赖题卡内即时换）；写入后要选同卡转回出题；结束收成一行 |
| 直写打字 | 允许卡 + 写入计划卡 + 存货组 / 菜单允许卡，2–4 张；晚到结论每单 1 条 | 1 张（复核页里看写入计划）；晚到结论每轮 1 条 |
| 代录菜单（Cowork / ERP × 采购 / 销售） | 开始卡 + 写入中每张没写成的单 1 张（4 票 4 卡、同一框问 2 遍）；补问卡排在开始行上面 | 开始卡 1 张 + 每轮补问 1 张（同框问 1 次）；顺序正确；答过的收成一行 |
| ERP 代录打字 | 开始题卡浮层；已答只在本地，刷新重出 | 同上，已答以服务端为准 |
| ERP 收款 | 1 张、一步一题；结果全尺寸 | 题不变（依赖本来就在同一张卡里翻）；结果收成一行 |
| 待处理 | 待处理卡 + 新引导卡 + 尾框，三处同一张单 | 1 张卡接着走；尾框不重复列 |
| 文件夹任务结果 | 提醒卡 | 不变，看过收成一行 |
| 对话推送 / 删除允许卡 | 允许卡 + 每单 1 条晚到提醒 | 允许卡 + 每轮 1 条 |

### 4.4 文案

- 预计**新增 0 条**：收起行用现有的「已答 n 项」「已写入」「留下」「已取消」「已失效」「重试」与张数词（`op.docCount`）。
- 若实现时发现必须新增（例如「N 张 · 重试 / 跳过」那页的题名），按官方短语新增、走 `check-copy.py`；不改已有文案。

## 5. 工作量、交叠与上车顺序、验证

### 5.1 工作量（机器耗时，小时）

| 包 | 内容 | 写代码 | 机器跑（单测 + 流程 + 闸门） |
|---|---|---|---|
| 车 1（直接对用户痛点） | 前端统一收起 + 服务端已答（C1–C7）；代录写入中每轮一张补问卡（B1）；晚到结论并条（B4） | 5 | 3 |
| 车 2 | 开始卡一次判全（A1–A4、A7）；直写写入后要选回卡（B2、B3）；待处理同卡接着走（A6） | 7 | 4 |
| A5 | 账套随交单带下去（与云端线对齐后） | 1 | 1 |

合计约 21 小时；两车可先后连做。等人的只有第 6 节两件要定的事和真机补验（真 CC 桌面版的选公司 / 提示框，要测试机）。

### 5.2 与其他窗口的文件交叠与顺序

| 窗口 / 分支 | 交叠文件 | 顺序 |
|---|---|---|
| 合并头 opv-merge-1216（`pearnly/clever-euclid-587dbe`） | `K/write_precheck/{guide,line_ask,preselect,review,contracts}.py`、`ask-shared.ts`、`guide-card.tsx`、`operator-words.ts` | 它先合 |
| ask-redo-1216（工作树 `push-dead-ends-5f94ca`，分支 `pearnly/ask-redo-83c24d`，含未提交改动） | `K/assistant/guide/documents.py`、`K/write_precheck/{api,guide,line_ask,contracts,preselect}.py`、`ask-card.tsx`、`ask-shared.ts`、`guide-card.tsx` | 它改「题里写什么」，本方案改「何时出、出几张、怎么收」；它先合，本方案在其后变基，不碰题目显示字段 |
| 云端线 express-cloud-stage2 / express-cloud-2 | 本方案路径（`assistant/`、`express_operator/`、`tool-uis/`）上未见改动；A5 的载荷与 `company_pick` 具体缺陷归它 | 并行；A5 等它合后补 |
| 「第二车」 | 12-14 已进 main（`30a0ae725`），无交叠 | — |

上车顺序：合并头 → ask-redo → 本方案车 1 → 车 2；A5 跟在云端线之后。

### 5.3 验证

- 单测：`feed` 一轮多单只出一张补问卡、同指纹 / 同对象只一题、各原因分组；`stage` 一次判全（给预选值时依赖题同时出）；收起组件 `phase` 非 ask 时无可点按钮。
- 流程用例加两条通用断言（放进 `scripts/flows/cc_lib.py`，接到全部 CC 卡片流程每一步）：
  「同一时刻页面上 `data-phase="ask"` 的卡恰好 ≤ 1 张」；「已答 / 结束的卡里没有可用按钮，且收成一行（高度上限）」；服务端对已答卡再交回 `changed / refused`。
- 新流程 `cc.operator.round`（把本次本地变体转正：4 张票 = 同框 2 + 选公司 1 + 失败 1）：断言只出 1 张补问卡、同框只问 1 次、答完接着录；直写写入后要选回卡另加一条。
- 共用件连带回归按 `check-impact.py` 出的入口逐个跑；电脑 + 手机两种宽度。
- 测试环境替代不了的：真 CC 桌面版在 Express 里停下（选公司、提示框）要在测试机上真机补验，本步没做。

## 6. 要用户定的事

1. 已答的卡：收成一行、可展开看当时的答案（推荐）；还是答完就从对话里拿掉、只留结果？
2. 写入中冒出的题：并成一张、答完**自动接着录**（推荐）；还是答完还要再点一次「继续」？

## 7. 本步交付状态

- 只有本文档与截图；产品代码未改。分支本地提交，未推送、未合入。
- 本机实验栈 `pearnly-ccf-lab` 已删（容器、卷、网络）；脚本留在 `~/pearnly-devtools/CCF-*.sh|py`、变体在 `cc-card-flow-1217/variant/`（施工时转正后删）。


## 8. 车 1 施工记录（12-17，用户定：已答收成一行可展开只读；写入中冒出的题答完自动接着录；车 1 进这一批）

- 分支 `pearnly/cc-card-flow-8b8ce2`，基线 origin/main `04b5f05a4`。提交：`5c2921e16`（同轮合卡 + 收起）、`2a889a493`（直写题卡一张 + 尾框让位）、
  `07eee27f6`（审查修正）。与 `pearnly/car2-1216`、`pearnly/ask-redo-83c24d` 试合无冲突（`git merge-tree`）；两者进 main 后变基重跑。

### 改了什么

| 项 | 位置 | 做法 |
|---|---|---|
| 写入中同一轮并成一张卡（B1） | `K/express_operator/feed.py` `_round` | 这一刻停下等人的单（不含整批停）按停下先后并成一张 `operator_choose`，输入带 `docs`。页面按编号去重、先到为准：同一轮后到的单并进来时换新编号（`round_<最后停下的时刻>`），之前出过的编号补一条 `{merged: true}`（页面不画）。交回 / 核对完的单把它在过的卡收口 `{answered: true}`；此刻这一轮还在用的编号不收（同一次保存里几张停下时刻相同）。这一轮有单交回、剩下的还在等时编号带上交回时刻，不与已收掉的重名。卡排在「写入 … 开始」那行之后（C6） |
| 页面一次作答 | `F/components/tool-uis/operator-choose.tsx` | 一张卡：预检这几张，同一题（同类、同对象、同一个 Express 框）只问一次；结果不明每张一页「没有入账 / 已入账」；其余列在卡上随提交一起交回（空答案 = 重试）；整张没有题时只有「重试」（打断的叫「继续」）。提交：resolve 结果不明的 → `task_answer_many` 交回其余 → `task_settle`，接着录，不再多点「继续」。原「只并 choice_needed」的 `choiceRun` 删掉 |
| 已答收成一行（C1、C3） | `F/components/tool-uis/card-frame.tsx` `CardLine` | 头一行右端一个展开钮（`components/ui` 折叠），展开是当时的内容、只读、不带按钮。补问卡答过 / 失效 / 取消一律走它；答过的以服务端结果为准（刷新后写「继续」） |
| 结果卡收起（C1） | `guide-review.tsx` `GuideResultCard`、`guide-run-card.tsx`、`thread.tsx` | 对话里排在最后的那次引导结果整张显示；后面已有别的引导或消息的收成一行「业务 · 已入账 2 · 已跳过 1」，展开看每张单。有追问要答的不收 |
| 直写题卡一张 | `guide-run-card.tsx` `DocumentsCard` | 直写有事实行时原来业务名单独一个框、题目另一个框（看着是两张卡），改成同一张卡（同代录卡头写法） |
| 尾框让位（A6 一半） | `thread.tsx` `TailWhenFree` | 有引导卡开着（出题 / 复核、两小时内动过）时「需要处理」框先收起，引导结束后照旧出来；不再与引导卡同时问同一张单。「待处理另开一张卡」本身仍在车 2 |
| 通用断言 | `scripts/regression/ui_steps.mjs`、`scripts/flows/run.py` | 每个流程每一步在 CC 页量：等人答的卡（含 `data-phase="ask"` 的顶层卡）> 1 张算不通过；答过 / 结束的卡里还有能点的按钮算不通过（展开钮、被拒那几张的「撤回」、代录卡头的登录设置除外）。所有 CC 流程自动受约束 |
| 新流程 | `scripts/flows/cc_operator_round.py`（`cc.operator.round`，电脑 + 手机） | 4 张真采购单同一任务：2 张停在同一个框、1 张选公司、1 张一般失败 → 只有一张等人答的卡、框只问一次、答一次 4 张一起交回、框的答案按公司 + 指纹记住、答完收成一行 |

文案：新增 0、改动 0（`check-copy.py` 拦截 0）。收起行用现有的「N 张」「继续」「已入账 / 已跳过 …」「已失效」「已取消」。

### 检查

| 检查 | 结果 |
|---|---|
| 单测 | `test_express_operator_feed` 28（新增 5：同轮一张、后到并入换编号、交回收口剩下换新编号、最后一张核对完照样收口、同一次保存不误收）；`test_cc_operator`（`roundDocs` / 结果不明那页）、`test_cc_guide_run_card`、`test_cc_guide_run_ui`、`test_cc_frontend_gate`、`test_assistant_ui`、`test_cc_ask` 全过；`tsc --noEmit` 过 |
| 全闸门 `gate.sh`（5c2921e16） | 336 步全过（exit 0） |
| 架构 / 文案 / 产品地图 / 大数据量 | 通过；产品地图 cowork / erp `guide-run` 两行补写 12-17 收起 |
| 实验栈流程（`pearnly-ccf-lab`） | 改后：`cc.operator.round`、`erp/cowork.cc.guide.pending`、`cowork.cc.guide.purchase` 电脑 + 手机 8/8；受影响全量见下 |
| code-review medium | 6 条：5 修（失效引导卡让尾框永远不出、预检随新数组反复调、卡的编号来自核对完那张时不收口、并入与答过的收口先后、展开钮无名）、1 条不改（见已知问题） |

### 截图（改前 / 改后）

- `~/pearnly-devtools/cc-card-flow-1217/对照-代录4票.png`：改前同一轮 4 张卡、同一框问两遍 → 改后 1 张、框问 1 次、答完一行「4 张 · Express 提示框：แบบ ข」。
- `~/pearnly-devtools/cc-card-flow-1217/对照-直写待处理.png`：改前「销售」卡头与题目两框、尾部还列同一张 → 改后一张卡、尾框暂收、前一次「待处理」收成一行。

### 已知问题（不在本车修）

- 卡开着时其中一张已被后台收尾（例如已入账），整张提交会被站点 `task_answer_many` 以「请求无效」拒收；卡上显示错误，刷新后按此刻的单重出。要改得动站点的作答判据（跳过已往前走的单），记下不在本车。
- 车 2（开始前一次判全、直写写入后要选回原卡、待处理同卡接着走）与 A5（开始卡定的账套随交单带下去）照第 4 节下一批。

### 真机验收（要测试机，主会话排）

测试机 1，CC 桌面版跑本分支服务端（testerp 切测试机），ERP 代录对话、一个测试账套：
1. 放 3–4 张采购票，其中 2 张同一家、会弹同一个配方外选择框（或用会让 Express 停在选公司的账套设置），开始写入。
2. 看对话：写入中停下的单只出 **一张** 卡；同一个框只问一次；另外停下的单列在同一张卡上。
3. 选框上的按钮、提交：不用再点「继续」，电脑接着录；这张卡收成一行，点右端箭头能看到是哪几张。
4. 再录一张同样会弹这个框的票：不再问（按公司 + 指纹记住）。
5. 同一对话再做一批直写采购：上一批的结果收成一行；开着的题卡只有一张、尾部「需要处理」框暂收，写完后回来。

## 9. 车 2 施工记录（12-18，评估 `docs/work/2026-12-18-cc-card-car2-评估.md` 主会话已审定）

- 分支 `pearnly/cc-card-car2-1218`，叠在车 1（`pearnly/cc-card-flow-8b8ce2` dfeda9869）上；提问重做进 main 后与车 1 一起变基。

| 项 | 位置 | 做法 |
|---|---|---|
| 车 1 已知问题 | `K/express_operator/tasks.py answer_many` | 卡开着时已往前走的单（不是「未完成」或已成结果不明）跳过不交，其余照交；全都走了回此刻任务，不再整张「请求无效」 |
| 判定带暂答 | `K/write_precheck/{products,api}.py`（`assume`）、`K/assistant/guide/documents.py assumed_card` | 卡上答了还没交的产品题展开到每张单当 `assume` 交产品再判，判出的新题也答了再判一轮（最多 3 轮），直到不再变；正式作答按同一张卡核答案、按同一份暂答记（依赖题键不会「不在卡上」）。按暂答才冒出来、这次没答的依赖题不记成「问过」，下一轮照问 |
| 只读 peek | `K/write_precheck/peek.py`、`documents.peek`、`run.peek`、接口 `guide_peek` | 只看开关里判一次、结束整笔回滚；开关打开时 `cc_desktop.requests.create` 不建请求不叫醒电脑、ERP `masters.ensure` 不落资料不请读、ERP 收单行重认只在内存、Cowork 读主档 / 读历史不请、Cowork 记住的分组不落单据；不锁运行、不改版本、不推事件 |
| ERP 暂答 | `E/express/precheck.py check(assume)`、`E/express/operator.py assume_on` | 记录自己的题（付款、各行物料、仓库、小票税额）照原记录出题，暂答只放到内存里的记录上交 Express 侧判；同一行 Express 物料题不再被「先问 ERP 物料」压住 |
| Cowork 暂答 | `C/assistant/precheck_source.py check(assume)`、`document(group=)` | 方向判不出时按暂答的组在内存里改单据页的方向 / 入账类型再判，方向题照旧留在卡上；入账方式带出的项照旧用 `when` 条件页 |
| 源题标记 | `K/write_precheck/contracts.py`、`guide.py`（`drives`） | ERP 收单记录自己的题、Cowork 判不出的方向标 `drives`；页面点了它才调 peek |
| 直写写入后要选回原卡 | `E/express/guide_documents.result`、`C/assistant/guide_documents.result`（行 `choose`）、`documents.reask_written`、`run.reask`、接口 `guide_reask`、`guide-run-card.tsx` | 结果里有停在要人选的（Cowork 推送 `choice_needed:`、ERP 后台准备 needs_choice）→ 结果带 `reask` → 页面随即请服务端把这张卡转回出题，只问这几张；之前写成 / 留下的记进 `earlier`、照旧列在同一张结果卡；每张只转回一次（防来回转）；代录不走这里（归补问卡） |

文案：新增 0、改动 0。

待做：页面点源题调 peek 就地补页（动 `ask-card.tsx`，等提问重做进 main）；流程用例；A5（云端线合入后）。

### 9.1 12-19 收尾（集成批 `pearnly/car6-1219`）

- 页面 peek 补页与流程 `cowork.cc.guide.direction-peek` 已做（12-18 晚）；12-19 实验栈上首跑，落库核对改成只数推送记录后 1/1 过。
- code-review medium：引导卡重画时把点源题补出的依赖题打回原卡（调用方每次渲染新建同内容的卡对象），改成按卡的内容认换卡。
- 与允许负库存线对接：选中、勾选框都按序号（`isPicked`）；题目换了时 `carryStates` 按选项编码同时重排 `picks` 与 `checks`，存货题「新建」的勾选随选项挪位置、照旧交 `negallow`。
- **A5（代录开始卡选的账套随任务带到电脑）不进这一批，随云端线（`pearnly/express-cloud-stage2-1218`）下一批**（用户 12-19：部署不等云端相关改动）。

## 10. 文案：付款方式「赊」一侧统一成「赊账」（12-18，用户经主会话定：「统一成『赊账』」）

| 位置 | 键 | 改前（中文） | 改后（中文） |
|---|---|---|---|
| CC 前端（待处理卡、代录卡的付款方式选项） | `assistant:COMPANY.payCredit`（代码里写 `co.payCredit`） | 赊购 | 赊账 |
| Cowork 术语表 | `pearnly_cowork:cowork.choice.credit`（Credit purchase） | 赊购 | 赊账 |

已是「赊账」、不动：共用 / Cowork / ERP 的 `Credit`（网页弹窗、LINE、引导卡选项 `guide.option.payment.credit`、复核页、「已定」栏都读它）。
泰 / 英 / 日没有改（只改中文），各处不一致的清单报主会话问用户。

### 10.1 现金一侧与外语对齐（12-18，用户经主会话「按建议」）

改前 → 改后：
| 键 | 语言 | 改前 | 改后 |
|---|---|---|---|
| `assistant:COMPANY.payCash`（`co.payCash`） | 中 | 现购 | 现金 |
| `assistant:COMPANY.payCash` | 日 | 現金仕入 | 現金 |
| `assistant:COMPANY.payCredit` | 日 | 掛仕入 | 掛け |
| `pearnly_cowork:cowork.choice.cash` | 英 / 中 / 泰 / 日 | Cash purchase / 现购 / ซื้อเงินสด / 現金仕入 | Cash / 现金 / เงินสด / 現金 |
| `pearnly_cowork:cowork.choice.credit` | 英 / 泰 / 日 | Credit purchase / ซื้อเงินเชื่อ / 掛仕入 | Credit / เงินเชื่อ / 掛け |

`cowork.choice.*` 的英文是这一行的原文：旧原文「Cash purchase / Credit purchase」在 Cowork 四个翻译文件里留下的两行已删（代码不引用，生成脚本只覆盖术语表里出现的条目，不删会成孤儿）。

句子里的「赊购 / 赊销 / 现购 / 现销」（选项说明行 `guide.desc.payment.*`、定时任务默认付款、MR.ERP 原因句与菜单名、提问重做描述句 `choice.why.service_vat`）按用户定**不动**。

### 10.2 最终四语对照（付款方式两个选项，各处一致）

| 选项 | 中 | 泰 | 英 | 日 | 用到的键 |
|---|---|---|---|---|---|
| 现金（cash） | 现金 | เงินสด | Cash | 現金 | 共用 / Cowork / ERP `Cash`、`guide.option.payment.cash`、`assistant:COMPANY.payCash`、`pearnly_cowork:cowork.choice.cash` |
| 赊账（credit） | 赊账 | เงินเชื่อ | Credit | 掛け | 共用 / Cowork / ERP `Credit`、`guide.option.payment.credit`、`assistant:COMPANY.payCredit`、`pearnly_cowork:cowork.choice.credit` |
