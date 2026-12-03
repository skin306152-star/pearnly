# CC 引导式一步接一步往下走（A 卡片顺序与滚动 + B 等读账套不算跳过）

- 分支：`pearnly/cc-guided-step-order`，基线 origin/main `a934767b2`；工作树 `.claude/worktrees/device-round2-c06860`。
- 评估：[2026-12-03-cc-guided-step-order-评估.md](2026-12-03-cc-guided-step-order-评估.md)（A–E 与遗留分支盘点）；12-03 新主会话批准 A + B 在本分支施工，C、D、E 不在本分支。
- 主会话定的口径：用户在往上翻历史时不强制拉回底部（出 ↓）；在底部附近时自动滚到新的一步（照 Claude）。A+B 先合，series-lock、cc-erp-documents-manual、cc-menu-one-rule 之后再变基。

## 改了什么

### A 要操作的卡在最下面、换步滚到眼前

- 服务端 `Pearnly Assistant Guide Run` 加 `acted_at`（Datetime，只读，标签用 Frappe 自带词「Last Active」，原生 DocType 迁移，不需补丁）：
  `run._acted` 在开始、作答（表单与单据）、改格、改某一步、确定、取消、答结果里的追问时记；后台推进（识别完、读到账套、写完、停止 / 失效）不记。
  事件 `pearnly.guide` 与取卡 `run.view` 都带 `acted_at`（UTC ISO，同 `started_at` 写法）。
- 页面 `lib/guide-run.ts` `guidePlacement`：开着的引导（asking / reviewing，含识别中、等读账套）一律排在对话最后；已结束的按 `actedAt`（没有回落 `startedAt`）排在那之后的第一条消息前面。
  `thread.tsx` `useGuideRunList` 合并事件与本页记的运行时带上 `actedAt`，排序：已结束的按 `actedAt || startedAt`，开着的最后；时刻按毫秒比（服务端 `Z` 与本页写法混着比）。
  11-26（`dd8c65f59`）场景不回归：待处理在被点确定的时刻排，后台写完不挪；它开出来的销售引导开着排最后。
  顺带消除「新开引导先用浏览器时钟占位、时钟差几秒时短暂排错」的已知未修项（开着的卡不再按时刻排）。
- 换步滚动 `lib/follow-scroll.ts`：`NearBottom`（每个对话视口一份，按滚动事件记「在不在底部附近」，内容变高不算离开底部）与纯函数 `revealTop`；
  `guide-run-card.tsx` `useRevealStep`：卡的步骤（版本、状态、阶段、题、复核 / 结果、等待）变了，且用户在底部附近（120px）或刚在这张卡上点过，就把卡滚进可见区——放得下卡底贴输入框上沿，放不下卡顶露在上沿下面；第一次画出来只对开着的卡。往上翻看历史时不拉回，组件库照旧出 ↓。电脑、手机同一条。

### B 等电脑读账套的单不算「已跳过」

- `assistant/guide/documents.py` `stage`：判定里 `waiting`（等电脑读账套：科目表 / 主档还没读到）的单不进 `held`，另列 `waiting`；`view` 的复核带
  `waiting: [{reason, text, docs}]`（原因句用产品给的那句，如 Cowork `cowork.masters.reading`）与 `wait: true`；留下的单按原因分组 `held_reasons`
  （Express 也写不了 `not_writable`、上次结果不明 `last_write_result_unknown`、这次没答的题 `held`），原因句走共用原因表 `guide.reason.*`（已有词条）。
  确定时等待的单记成留下、原因 `waiting_for_computer`（结果行显示已有的「รอคิว / 等待」）。
- 页面 `isWaiting` 认复核里的 `wait`，卡片按原有退避重取（上限 `WAIT_TRIES`）；读到账套后服务端重判，有新题就进出题卡。
- `guide-review.tsx`：等待一行一个原因带张数和转圈；留下的一行一个原因带张数；旧服务端没有分组时照旧「已跳过 N」。
- 核对过的其它等待状态：`direct_push.WAITING_FOR_CC`、`write_plan.SKIP_WAITING`、代录 `tasks.WAITING_FOR_CC` 都在确定之后（结果行带原因句，不在复核卡的留下里）；
  ERP 的 `book_match.WAITING` / `express.waiting_computer` 经同一个写账判定的 `waiting` 状态进复核，随本修复一起；ERP 收款是表单源，没有留下这一说。

- 复核卡上的原因句：产品给的是翻好的句子（Cowork）照用；给的是原因码（ERP：`express.no_writer`、`no_account_set`）按共用原因表 `guide.reason.*` 翻，
  表里没有退回这一组的那句（「等待」/「无法写入」），不把码给人看（`documents._fact_text`，B 下半截调查时发现，随本分支修）。

### 票的去向按本对话账套（主会话 12-03 定在本分支修根因）

- 12-03 测试机：对话选了账套，引导卡交文件识别时票的去向却用公司建档时的账套（`operator_source.intake` 用 `seed_connection / seed_account_set`），
  那本不在这家当前账套里 → 复核时 `write_scope.aim` 判 `not_this_company_book`，挡住闭环，违反用户「只写对话选中的账套」。main 上既有。
- 改：`operator_source.intake_target`——有本对话（代录对话按其任务）账套就按它（`write_scope.place`）；没有就用这家公司覆盖处理月份、写得进的账套
  （建档时那本在其中仍用它）；建档时的账套只兜底；读账套目录出错不挡上传、退回建档时的账套。资料区上传与引导卡交文件同一个入口，一起改。
  测试 `tests/test_cowork_intake_target.py`（5 条，登记进 Development checks）。
- 卡上原因说清：共用原因表补 `guide.reason.not_this_company_book`「其他公司的账套」、`not_this_conversation_book`「非本对话账套」、ERP `already_queued`「已排队」（主会话批准的新增官方短语，四语）；
  ERP `already_written`、`unknown_document` 复用已有「已入账」「未找到」；测试守住复核卡会出的原因码都有人话。

## 文案

- 不改已有文案。DocType 字段标签用 Frappe 自带词「Last Active」。新增 5 条原因词条（3 条新短语经主会话 12-03 批准：其他公司的账套 / 非本对话账套 / 已排队；2 条沿用已有说法：已入账 / 未找到），`check-copy.py` 新增 5 · 改动 0 · 拦截 0。
- `python3 scripts/check-copy.py`：新增 0 · 改动 0 · 删除 0 · 拦截 0（`--report` 第 5 节「登记与豁免变动：无」）。

## 产品地图

- `cowork.cc.action.guide-run`、`erp.cc.action.guide-run` 两行补写 12-03 的行为与两条新测试；`check-product-map.py` 通过。

## 检查（本地，绑定提交见交付）

| 检查 | 结果 |
| --- | --- |
| 单元：`tests/test_cc_guide_run.py`（76）、`test_cc_guide_documents.py`（34）、`test_cc_guide_run_card.py`（7）、`test_cc_guide_run_ui.py`（11，含 TS 纯函数）、`test_erp_guide_documents.py`、`test_cc_mobile_content.py`、`test_cc_run_indicator.py` | 通过 |
| `tsc --noEmit`（frontend/assistant） | 通过 |
| `check-architecture.py` | PASS（0） |
| `check-copy.py` | 拦截 0 |
| `check-product-map.py` / `check-unbounded-queries.py` | 通过 |
| 全闸门 `gate.sh`、候选离线 `cand-local.sh`、code-review medium | 见下方「交付」 |

## 共用件连带回归（`check-impact.py`）

命中 `assistant`（13 个入口）、`cc-composer`（2 个入口）；要跑的流程 `cc.attach-delete`、`cowork.cc.attach-delete`。逐入口结果在实测后填。

## 本机实验栈（网页端，流程框架真页面）

- 栈：自己的一套回归实验室 `pearnly-step-lab`（端口 18801–18803，线上镜像 `sha256:eeaa9170…`，挂本工作树源码、`--migrate` 迁到含 `acted_at` 的表结构），不碰别的窗口的栈。
- 流程里加了「卡在最下面、滚到看得见、卡顶没被手机顶栏盖住」的断言（`scripts/flows/cc_lib.py` `PLACED` / `placed_case`），接到复核与结果两步：
  `cowork.cc.guide.purchase / sales / operator-purchase / operator-sales`、`erp.cc.guide.purchase / sales / operator-purchase / operator-sales`、`erp.cc.guide.collection`，电脑 + 手机宽度：**18/18 通过**（源码 = c2a27f0c5 的内容）。
  读数：每格 `last` 都是真；电脑卡在输入框上方（卡底离底栏 56–619px）；手机复核卡比屏幕高时卡顶贴在顶栏下（top 2px）、往下看题。
  `erp.cc.guide.collection` 电脑那格就是 A 的原场景：对话里先有一句用户消息和回复，收款卡在它们下面。
- B 新流程 `cowork.cc.guide.wait-chart`（销售票、本对话账套的科目表删掉，约 40 秒后由流程把科目表记回）：**2/2 通过**——等待一行带原因与转圈、没有「已跳过」、「写入」不能点；
  科目表读到后不切对话，卡片自己转成题卡（科目）；两步卡都在最下面。
- 截图：`~/pearnly-devtools/cc-guided-step-order/lab-shots-c2a27f0c5/<流程>-new-<desktop|mobile>/`（`1-review` / `2-result`，B 是 `1-waiting` / `2-asking`），结果 JSON 同目录。
- 已知限制（记录不修）：实验栈电脑版本旧，等待原因显示的是「请更新 CC 桌面版以读取此账套的科目表」；这类不会自己好的等待（电脑没开、要更新、读失败）
  也转圈，到重取次数用完（约 20 分钟）才停。要按状态区分得改共用写账判定契约（会连带 LINE 出题入口、要真机记录），本批不改。

## 测试环境逐入口验收（12-03 14:0x，测试机1 + 三星，主会话排队批准）

- 环境：`lab-start cowork` → 测完 `lab-stop cowork`（线上调度恢复）→ `lab-start erp` → `lab-stop erp`；实时源码 = 本工作树 `00280f648`，镜像线上 `sha256:eeaa9170…`，表结构随 `lab-start` 收尾迁移（含 `acted_at`）。
  账号：测试专用 e2ecowork / e2eerp（在测试环境副本里直接建会话注入，不输密码）；公司只用测试公司（Cowork「มานะชัยบริการ」账套在测试机1 `C:\PearnlyExpress\70EXP`，ERP「Pearnly」）；票是合成的测试发票 PDF。
- CC 桌面版（测试机1，正式 1.12.26，临时带只听本机的调试口经隧道操作；测完正常重启、调试口关）：

| 产品 | 业务 / 模式 | 端 | 场景 | 结果 | 截图（`~/pearnly-devtools/cc-guided-step-order/tp1/shots/`） |
| --- | --- | --- | --- | --- | --- |
| Cowork | 采购 · 直写 | 桌面版 | 点采购 → 输入框上传 PDF → CC 说明 → 卡（识别中 → 已识别复核） | 通过：卡在上传消息与 CC 说明下面、最下面、看得见；换到复核仍在最下面 | `c5-sent-15s`、`c6-recognized` |
| Cowork | 采购 · 直写 | 三星手机网页 | 同一段对话打开 | 通过：卡在最下面、整张看得见 | `p1-open-chat` |
| Cowork | 采购 · 代录 | 桌面版 | 点采购 → 输入框上传 PDF | **不通过（既有问题，不是本分支引入）**：代录模式下输入框交票不开引导卡——`composer.plan` 遇代录会话直接返回空（composer.py:70-78），模型路径 `open_with_files` 也拒代录（:135-137），文件交给代录任务识别、模型用文字问账套；与有没有选账套无关（先前写的「没选账套所以没开卡」归因不对）。修法列入「引导式为主」新规则评估（3c），不在本分支 | `o1-operator-sent` |
| ERP | 采购 · 直写 | 桌面版 | 点采购 → 上传 PDF → CC 说明 → 卡 | 通过：卡在最下面、看得见；测试环境里 ERP 识别一直「识别中」没出结果（环境限制，与本修复无关），复核那一步没测到 | `e1-erp-purchase` |
| ERP | 收款 · 直写 | 桌面版 | 开收款卡 → 卡开着时打一句话 → CC 回复 → 选客户提交换到「发票」 | 通过：用户那句与回复排在卡上面，卡始终在最下面；换步后仍在最下面、看得见 | `e2-erp-collection-chat`、`e3-erp-collection-next` |
| ERP | 收款 · 直写 | 三星手机网页 | 同一段对话打开 | 通过：用户那句、回复、卡依次往下，卡在最下面 | `p2-erp-collection` |

- B（等读账套）在测试机上没复现：这次识别完时科目表已经读好。B 的证据在实验栈流程 `cowork.cc.guide.wait-chart`（上节）。
- 测试机上看到的另一处（既有问题，已报主会话）：票的去向用公司建档时的旧账套（`operator_source.intake` 用 `seed_connection / seed_account_set`，operator_source.py:384-390），不用本对话账套，seed 不在这家当前账套里就被 `write_scope.aim`（write_scope.py:209-210）判成 not_this_company_book。Cowork 那张票在复核时判成「无法写入」，原因 `not_this_company_book`——选的账套「69MANAC7」在测试数据里不被认作这家公司的账本；卡上按共用原因表显示「无法写入」、不露码、不算「已跳过」。
- 云端 Express 代录：排 20:00 以后（主会话安排），本轮没测。
- 还原：两域名回线上并回读（1.1.1.1 与测试机1 解析都是生产地址，测试机1 访问两站 ping 200，`where` 全部线上）；线上 testcowork / testerp 调度 resumed + enabled；
  CC 正式 1.12.26 以 skin3 普通权限重启（exe C47FC205，companion.json 哈希 BED3D4E3 未变，9333 不监听）；测试机临时目录与计划任务已删；三星回桌面关屏、测试 PDF 已删。
  会话：CC 窗口与三星里 testerp 的原会话先存后原样写回；**testcowork 的原会话没有先存，被测试账号会话覆盖**（CC 窗口里原本有 testcowork 会话，三星上有没有不确定），下次在 CC 窗口 / 三星打开 testcowork 可能要重新登录一次。

## 闭环实测（12-03 第二轮，测试机1 + 三星；用户：「要把功能走完走通……要跑闭环」）

- 环境：`lab-start cowork`（源码 6f31588de，线上镜像 `eeaa9170…`）；测试账号 e2ecowork；CC 桌面版正式 1.12.26 临时带调试口；为写 S 盘测试账套，CC 临时加位置 `<账套服务器共享根目录>`（CC 设计：选年度文件夹归到上一级位置；只读、只给 cowork 通道，测完移除）。
  每格：点业务 → 选账套 → 输入框上传 → 答题 → 复核 → 写入 → 结果卡出单号 → Express 原生读回（skin3 只读复制该账套 APTRN/ARTRN/ISVAT/STCRD，本机按单号读）。截图 `~/pearnly-devtools/cc-guided-step-order/tp1/shots/`。

| 格 | 公司 / 账套 | 过程 | 单号 | 读回 | 结论 |
| --- | --- | --- | --- | --- | --- |
| B（等读账套） | นิว ลิงค์ / 69EXP\NLTTEST（先把科目表删成未读） | 识别完复核卡一行「CC 桌面版正在从电脑读取此账套的科目表，请稍后再试。1」带转圈、无「已跳过」；53 秒后 CC 读完，卡自己转成出题，没切对话 | — | — | 通过（`B-1-waiting`、`B-2-asking`）|
| C1 Cowork 直写采购 | 同上 | 物料选「记费用」、科目 5370-01 → 复核（高卡顶对齐）→ 写入 → 27 秒成功；之后「已录入」通知排在卡下面 | HP691203-001 | APTRN 2026-12-03 / REFNUM TS6912-0311 / 1070.00 税 70.00 净 1000.00 现金 1070.00；ISVAT 税号 0105561000020；STCRD 5370-01 ×1 | 通过（`C1-*`）|
| C2 Cowork 直写销售 | Pearnly / 69EXP\TEST | 收入科目 41-01-00-00、物料记费用 → 复核 → 写入 → 5 秒成功（先在 NLTTEST 试过：Express 拒「库存不足」，结果卡如实写原因，属测试账套不许负库存） | HS0000022 | ARTRN 客户 ท001 / 2247.00 税 147.00 净 2100.00 已收 2247.00；ISVAT 买方税号 0105561000038；STCRD 1 行 | 通过（`C2b-*`、`C2-3-stock-refused`）|
| C3 Cowork 代录 | — | 代录模式输入框交票不开引导卡（composer 遇代录返回空，main 既有） | — | — | 不通过 · 既有 · 3c 修 |
| P 手机（三星） | C2 那段对话 | 上传 → CC 说明 → 结果卡 → 已录入通知，顺序对 | — | — | 通过（`P-cowork-C2`）|

- 驱动备注：从测试机外经调试口模拟鼠标时，窗口的头几下点击会被吞掉（窗口焦点），每次点击后都核对状态 / 服务端请求，没有重复写入。
- 实测中发现、已报主会话并入 3c 的既有问题：大列表题卡上只出「其他」推荐项看不见；销售票复核卡「对方」显示成本公司。

## 闭环实测 ERP（12-03 第三轮，接手窗口，测试机1）

- 环境：`lab-start erp`（源码 8874c5221，线上镜像 `eeaa9170…`，带本地构建的前端）；接 Claude 识别（`runtime.env` 6 个变量追加进测试环境，测完删、回读 0 条）；测试账号 e2eerp；CC 正式 1.12.26 临时带调试口，临时位置 `<账套服务器共享根目录>` 加 core 通道（测完移除）。
- 第一次写入一直「录入中」：测试机上的 testerp 是 12-02 前导入的，CC 的 testerp 成员令牌是之后在线上换的，心跳 401、写入没电脑接。按主会话口径 `PEARNLY_TESTENV_REFRESH=1 lab-start erp` 从线上重新导入后正常（那一次未写进 Express）。
- E3 选客户：收款卡的客户按账套已读回的客户表列，ท001 是今天 C2 才在 TEST 新建的，快照里没有；在测试站以 e2eerp 身份请电脑重读主档（5 秒读完）后列出。（先用管理员身份请的那一次因按签入用户分派、CC 不领，已作废。）属既有：非现用账套不自动同步，不在本分支范围。

| 格 | 公司 / 账套 | 过程 | 单号 | Express 原生读回 | 结论 |
| --- | --- | --- | --- | --- | --- |
| E1 直写采购 | Pearnly / 69EXP\TEST | 采购 → 输入框交 e-p1.pdf → 识别 → 科目（「其他」搜 53-05-07-00 ค่าบริการ）→ 付款现金 → 复核 → 写入，卡一直在最下面 | HP691203-002 | APTRN 供应商 ท013 / REFNUM TS6912-0321 / 1177.00 税 77.00 净 1100.00 现金 1177.00；ISVAT 税号 0105561000020；STCRD 53-05-07-00 ×1 | 通过（`E1-review`、`E1-result`）|
| E2 直写销售 | 同上 | 销售 → 交 e-s2.pdf（新号 PN6912-0324）→ 付款选「未付」（留给 E3 收）→ 复核（对方 = 买方 บริษัท ทดสอบลูกค้า）→ 写入 | IV0000040（ERP SI2569-000017）| ARTRN 客户 ท001 / 1979.50 税 129.50 净 1850.00 未收；ISVAT 买方税号 0105561000038、REFNUM SI2569-000017；STCRD 1 行 | 通过（`E2-review`、`E2-result`）|
| E3 直写收款 | 同上 | 收款 → 客户 ท001 → 发票 IV0000040 全额 → 现金填入差额 → 复核 → 写入 | RE0000042 | ARTRN RE0000042 客户 ท001 收 1979.50；IV0000040 已收 1979.50；ARRCPIT 一行 1979.50 | 通过（`E3-5-review`、`E3-6-result`）|
| E4 ERP 代录 | — | 同 C3：代录交票不出引导卡 | — | — | 不通过 · 既有 · 3c 修 |

- 收尾：lab-stop erp，testerp 回线上（1.1.1.1 解析回生产直连地址，测试机1 刷新 DNS 后 ping 200，线上调度 resumed + enabled）；CC 移除临时位置（只剩 70EXP，cowork + core）、testerp 会话写回原会话、正常重启无调试口（9333 关）；三星 testerp / testcowork 会话写回、屏幕熄；测试机 `C:\PearnlyStress\_step1203` 已删、无 `PearnlyStepOrder*` 计划任务；本机隧道已关、临时会话文件已删。CC 配置内容与原状一致，文件哈希为 E394A434（交接基准 9C7D809A，差在写回次序 / 时间类字段，未逐字比对）。

## 交付

（推送前填：提交 SHA、闸门与候选结果、code-review 结论、截图路径。）
