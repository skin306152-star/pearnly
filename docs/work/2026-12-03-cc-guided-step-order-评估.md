# 需求影响评估：CC 引导式一步接一步往下走（A–E 与 CC 遗留分支盘点）

> 状态：评估稿，**未施工**，交新主会话审定排期（12-03 录制窗口要求：评估写完先停，排期由新主会话统一安排，避免与下一批分支的协调文件冲突）。
> 基线：origin/main `a934767b2`；工作树 `.claude/worktrees/device-round2-c06860`（分支 `pearnly/priceless-jepsen-e9e719`，开工时改名 `pearnly/cc-guided-step-order`）。
> 调查过程全程只读，代码一行未改。各项详细笔记（本机临时目录，不进仓库）：A/B 本文；C/D/E 与分支盘点见第 15 节所列子代理笔记。

## 0. 需求原文与理解

- 来源：录制窗口（Cowork 采购销售业务视频教程）12-03 在测试机2（CC 桌面版首装）录 Cowork 油费采购教程，testcowork / e2ecowork，公司 บริษัท ตัวอย่างการค้า จำกัด（0105599999997），账套 P:\DEMOVDO，月份 ธ.ค. 2569，引导式 ซื้อ 直写。
- 用户原话：「需要操作的卡片或者新的内容怎么还需要滑动到上面去操作，引导式不应该是一步一步的走吗……cowork/erp 直写代录肯定也有这些问题」；口径：CC 以引导式为主、对话为辅，引导式就该一步一步往下走。用户另要求把 CC 历史上未合并 / 半成品的改动「能带上的带上，不要接漏接错」。
- 范围（五项，录制窗口编号）：
  - **A** 要操作的卡（出题卡、复核卡）排在用户上传消息上面，对话停在底部看不到；全部引导式入口一次修齐。
  - **B** 「等电脑读账套科目表」的单在复核卡上被算成「ข้ามแล้ว」（已跳过），不写原因、不自动刷新。
  - **C** 一页 3 张油费小票，票面印了买方名称和税号，识别出的买方为空（与 12-03 交接 2-7)「完整税票被误判成简易税票」**是同一件事**，本文合并写）。
  - **D** CC 桌面版首装时用户手动加 / 删的账套位置被之后结束的扫描覆盖回 P:\。
  - **E** 油费「ภาษีซื้อ」推荐「บันทึกเป็นค่าใช้จ่าย · ตามกฎ」是否合适（只评估，待定）。
- 不在范围：识别准确率整体优化；引导式新增业务；连接页「本地 Express」改名与三组整理（随云端 Express 第二阶段，见第 14 节）。

## 1. 根因（已核实，带代码位置）

### A 卡片顺序与滚动

- 引导卡在对话里的位置由 `frontend/assistant/src/lib/guide-run.ts:283` `guidePlacement` 决定：每次引导排在「它开始之后的第一条消息」前面（`thread.tsx:193-204`）。开始时刻 = 服务端 `started_at`（引导建起来的时刻，`guide/run.py:979-989`，11-26 `dd8c65f59` 起）。
- 引导式 ซื้อ：点业务就开出这次引导（卡上第一题是交文件），之后的上传消息、CC 的说明都晚于开始时刻 → 都排在卡下面；卡原地更新成「识别中 → 出题 → 复核」，始终钉在上传消息之上。这是排序规则本身的问题，所有走引导卡的入口都一样（同一个 `GuideRunCard` / `GuideRuns`）。
- 11-26 改成按开始时刻的原因（不能简单回退成按最后一步时间）：待处理确定时同一笔里先开销售引导、再把待处理标完成，按「最后一次变化」排会让后台完成的旧卡跳到新卡下面。
- 滚动：`lib/follow-scroll.ts` 只管打开对话时停哪、发出一句时组件库「这一轮顶上去」；卡片原地换步不触发任何滚动。电脑上视口在底部时组件库会跟随内容变高，但卡不在最后时跟随也看不到它；手机 `autoScroll` 关着，完全不跟。

### B 等读账套被算成「已跳过」

1. `apps/pearnly_cowork/pearnly_cowork/push/application/service.py:645-648` 科目表在读时 `masters_wait` → `precheck_source.py:176-178` 把单判成 `WAITING`（`write_precheck/contracts.py:64`：等电脑读账套，读到后重判，不问人）。
2. `apps/pearnly_core/pearnly_core/assistant/guide/documents.py:356-360` 等待的单不出题，直接进复核；能写的为空，3 张全部进 `held`。
3. 同文件 `:393-394` 等待原因只放在 `review.facts`，前端不读；`guide-review.tsx:318-323` 只画「ข้ามแล้ว N」。
4. `frontend/assistant/src/lib/guide-run.ts:183` `isWaiting` 只看 `card.wait / questions[].wait / result.wait / uploads.wait`，不看复核里的等待 → `guide-run-card.tsx:344-347` 不重取；切走再切回才重新取到两道题。
5. 另：重取最多 `WAIT_TRIES = 12` 次（约 3–30 秒递增），电脑离线读不到时会停在等待。

### C 识别漏读买方（= 交接 2-7)）

- 不是代码清掉的：Cowork Claude 路线原样搬 `buyer_*`（`apps/pearnly_cowork/pearnly_cowork/ocr/execution/claude.py:47-48`）。
- Claude 提示词 `apps/pearnly_core/pearnly_core/claude_ocr/spec.py` 对买方只有一句（`:24`），「一页多张小票」段（`:42-43`）只要求逐张读卖方分店和票号，没提买方；谷歌路线提示词写了买方取法（`ocr/engine/prompts.py:61`），Claude 没有。自检 `claude_ocr/rules.py:49-68` 不查买方缺失，不会升级重读。
- 后果：油票要双方税号才算完整税票（`tax_documents/claude_kinds.py:17-19`）→ 被降成简易税票 → 不抵进项。Cowork 问一次「抵不抵」可兜（按供应商记住）；**ERP 线识别时直接把 VAT 清零、没有「抵」的选项，会丢进项税**（12-02 热敏油费小票核实报告第 3 节）。复核卡采购只显示卖方，用户看不到买方为空。
- 12-02 甲骨文闸门小样本（$0.0059）已复现：3 张拼页买方空、单张读出。

### D 首装时账套位置被覆盖（CC 桌面版本机竞态，服务端不下发位置）

- `companion/src/companion/desktop_settings.py:294-310` `detect()`：开始判「没位置」→ 几十秒全机 + 局域网扫描 → 结束后无条件 `store.set_places(places)` 并整份替换 `_detected`。
- 首次登录有两三路查找并发、无去重无锁：`frontend/assistant/src/lib/desktop.ts:585` 自动连接一次、`components/settings.tsx:404` 连接页再一次、`desktop_settings.py:373-375` `_pair` 在 `_detected is None` 时再一次。后结束的那路把用户中途的加 / 删盖掉；`_pair`（`:372`）配对授权也用了被盖后的旧结果。
- `profile_store.py:415-424` `set_places` 用手里可能过时的全局设置整份写盘、不重读（`save_profile` 有 `_merged_globals` 防护，它没有）；同类整份写还有 `rescan()` `:554-555`、`_use_places` `:568`。
- 「加文件夹触发重新扫描」是 11-06 `a21ed9810` 有意设计（加位置后 `rescan_soon` 让下次心跳重扫上报）；误导在界面：加位置时整个连接行显示与全机查找同一句「กำลังค้นหา…」（`settings.tsx:415`）。

### E 油费进项税推荐（评估）

- 代码里没有任何油费 / 车型（82/5(4)）判断。实际规则：小票或简易税票、税额 > 0、卖方 13 位税号、没有记住的选择 → 一律推荐「记费用」，依据显示「ตามกฎ」（`write_precheck/preselect.py:11, 83-86`；出题条件 `express_rules/push/choices.py:58, 180-182, 300-308`；规则来源 11-04 `3a372b194`，`docs/work/2026-11-04-precheck-card.md` Q7）。完整税票不会出这道题。
- 这次出题的根因是 C（完整税票被降级）。真实运输公司客户账套油费全抵，是因为加油站给它开的是完整税票。
- `preselect.vat(history)` 能接历史，但 ERP（`express/precheck.py:64, 312-313`）和 Cowork（`precheck_source.py:460-461`）都没传；Express 进项历史 CC 已在读（`companion/src/companion/account_history.py`，目前剔掉了进项税科目），服务品进项税 `express_rules/push/service_vat.py` 有现成的「供应商历史 → 账套历史 → 问一次记住」做法可照搬。

## 2. 修法建议

### A（前端为主，服务端加一个时间）

1. **要操作的卡永远在最底下**：开着的引导（asking / reviewing，含识别中、等待）画在对话末尾（所有消息、发送中气泡、业务提示之后）。同一对话同时只有一次开着的引导（`run.py:596` 开新的会结束旧的），不会出现多张抢底部。
2. **结束的卡按「用户最后一次操作它的时刻」排**：服务端在 `Pearnly Assistant Guide Run` 加 `acted_at`（Datetime，原生 DocType 字段 + 迁移，不手工改库），开始、作答、交文件、改格、确定、取消时写入；后台推进（识别完、读到账套、写完）不写。事件带 `acted_at`，页面 `guidePlacement` 对已结束的卡用 `acted_at || started_at`。11-26 那种情况（后台完成的旧卡）按它最后一次被人操作的时刻排，仍在新开的销售引导上面，不回归；旧事件没有 `acted_at` 时回落到 `started_at`（同现状）。
3. **换到新的一步时滚到眼前**：卡的版本 / 阶段变化（出新题、进复核、出结果、等待转出题）且卡在最底下时，把卡滚进可见区：卡比可见区矮就底对齐，高就顶对齐。手机与电脑同一规则；用户在翻上面的历史（不在底部附近）时不抢位置，改出现 ↓（沿用组件库的「回到最新」）。滚动规则写进 `lib/follow-scroll.ts`，纯函数带测试。
4. 覆盖面：Cowork 与 ERP 的 ซื้อ / ขาย / 收款（表单源，`collection/guide.py`）/ 其它引导业务；直写与代录（代录开始前的题也在同一张 documents 卡，`documents.py:333-341`；代录已并进对话，`components/operator/` 只剩模式切换与桥）；本地 Express、云端 Express、MR.ERP 都走同一个 `GuideRunCard`；桌面版与手机网页同一套前端。验收逐入口截图。

### B（服务端 + 前端）

1. 复核前判定里有等待（`found[waiting]` 覆盖了这批的单）时：等待的单不算进 `held`，`view` 给出 `review.wait`（或在 `stage()` 里整批还在等时停在一个带原因的等待阶段），前端 `isWaiting` 认它，卡片自动重取；读到账套后服务端下次取卡自然重判 → 有新题就进出题（`fresh` 判断照旧）。
2. 复核卡的「跳过」按原因分行：等电脑读账套（服务端已翻好的 `MASTERS_TEXT` 句子）、写不了（Express 也拒的事实）、结果不明待核、这次没点的题留下；不再只给一个「ข้ามแล้ว N」。
3. 顺带核对其它会被误算成跳过的等待状态：`direct_push.WAITING_FOR_CC`、`write_plan.SKIP_WAITING`、代录 `tasks.WAITING_FOR_CC`、ERP `book_match.WAITING` / `express.waiting_computer`、ERP 收款 `collection/plan.py:27`。施工时逐个对照复核卡的 `held` 来源列表。
4. 重取上限：等待原因是「电脑离线」时不再无限重取，卡上照原因显示；推送（服务端读到账套后发引导事件）补上更好——施工时确认服务端在读完科目表后能否给这次引导发一条事件（不加版本、只发事件），能则页面不靠轮询。

### C（识别提示词，单一变量，过闸）

- 只改 `claude_ocr/spec.py`：每张小票 / 油票印了买方（ชื่อผู้ซื้อ / ลูกค้า / 买方税号，或合计下方的公司名 + 税号）就照读买方名称、税号、分店，没印才留空；自检补「票面类型为油票 / 小票且有买方区域却没读到买方税号」的升级条件（是否加由评测结果定，先只改提示词）。
- 不做：把本公司税号写进提示词或按本公司自动补买方（会把真简易税票补成完整税票，错抵进项）。
- 闸门：两批金标全量 + 3 租户 × 10 人并发压测（`docs/development/verification.md`），跑前报费用；一次只改这一个变量。
- 同批要一起看的 ERP 侧：ERP 线识别时清零 VAT、没有「抵」选项（交接 2-7) 原题），即使识别修好，真简易税票仍会清零（这是对的），但完整税票被误判时没有人工兜底——建议 ERP 也给「抵 / 不抵」同一道题（与 Cowork 一致），施工前与 2-7) 负责窗口对齐，避免重复改。

### D（CC 桌面版，需发新正式版）

1. `profile_store.py`：位置写入改成按操作改（加 / 删 / 自动填默认），在 `_DEVICE_LOCK` 内先重读文件再改；记「用户动过位置」标记，删除留墓碑；自动默认只在「文件里仍为空且用户没动过」时写。
2. `desktop_settings.py`：`detect` 同时只跑一次，进行中的调用复用同一结果；结束时按最新位置清单过滤后再写 `_detected`；`rescan`、`_use_places`、加 / 删都改用按操作写；没有成员时加位置合并已有 `_detected`。
3. 前端 `settings.tsx` / `desktop.ts` 共用一次查找；加文件夹时只在那一行显示查找中，不把整个连接行变成搜索状态（只改状态显示，不新增文案）。
4. 测试：`companion/tests/test_desktop_settings.py` 加慢查找期间加 / 删、两路并发只扫一次、配对拿到用户最后的位置；旧 `ProfileStore` 写位置不吞别处刚写的位置和成员。
5. 发版：服务端先部署（前端两个文件随服务端），CC 桌面版从 1.12.26 发新正式版。

### E（待用户定）

推荐：**先修 C**；再接上 Express 历史（这家供应商一贯抵就推荐「抵」，依据显示按 Express 历史；一贯不抵推荐记费用）；没有历史的真简易税票保持推荐记费用（法定口径）；**不建议**改成不预选（「怎么录」一档按口径要给推荐项），也不建议按整本账套「油费都抵」推荐（拿习惯压法规，有多抵风险）。

## 3. 现有同类与复用

- A：复用现有 `GuideRuns` / `GuideRunCard` / `guidePlacement` / `follow-scroll.ts`，只改排序规则与加滚动；服务端复用 `run.event()`。
- B：复用 `write_precheck` 的 `WAITING` 状态与 `MASTERS_TEXT` 已翻好的句子、`isWaiting` 重取机制。
- C：复用现有 Claude 识别提示词与金标闸门。
- D：复用 `save_profile` 的 `_merged_globals` 思路。
- E：复用 `preselect.vat(history)` 与 `service_vat.py` 的历史判法。

## 4. Frappe 原生能力

- A 的 `acted_at` 用原生 DocType 字段 + `bench migrate`；不涉及 Desk UI（CC 对话页按 ADR-019 是 React 例外入口）。
- 其余不涉及 Frappe 原生 UI。

## 5. 上下游数据

- A、B 只改显示与等待判断，不改写账、不改 Express 写入。
- C 改识别输出的买方字段 → 影响票种判定 → 进项税抵扣（Cowork / ERP 都受益）；改动生效后已识别的旧单不回改。
- D 只改 CC 桌面版本地设置文件写法，载荷不变（`payload_contract.py` 不升版本）；`tests/test_companion_contract.py` 只在桥方法变化时同步。
- E 接历史会让 ERP / Cowork 预检多读一份进项历史（已在读的同一份数据，去掉对进项税科目的剔除）。

## 6. 隔离与权限

- A、B：引导运行、判定都按本人 + 本对话（`feed()` 只给本人），不变。
- C：不涉及。D：本机设置文件，不涉及租户。E：历史按这份账套、这家供应商，不跨公司。

## 7. 入口

| 入口 | A 卡片顺序 / 滚动 | B 等待误算跳过 |
| --- | --- | --- |
| Cowork CC 直写 ซื้อ / ขาย（documents 源） | 受影响，同一修法 | 受影响（录制现场就是这条） |
| Cowork CC 代录 ซื้อ / ขาย（本地 / 云端 Express） | 受影响（开始前题在同一张卡） | 受影响（同一 `stage()`） |
| ERP CC 直写 ซื้อ / ขาย、MR.ERP | 受影响 | 施工时核对 ERP 的等待状态如何进复核 |
| ERP CC 收款（表单源） | 受影响（同一 `GuideRuns`） | 表单源无 `held`，核对 `collection/plan.py` 的 waiting |
| 其它引导业务（月结、文件等） | 受影响 | 按 `held` 来源核对 |
| 电脑网页 / CC 桌面版 / 手机网页（iOS 主屏、安卓） | 同一套前端；手机重点验证滚动 | 同上 |
| LINE、Cowork / ERP 网页 | 不涉及（不走 CC 对话） | 不涉及 |

## 8. 共用件与连带回归

- 前端改 `thread.tsx`、`guide-run.ts`、`follow-scroll.ts`、`guide-review.tsx`、`guide-run-card.tsx`，服务端改 `assistant/guide/run.py`、`assistant/guide/documents.py`、DocType JSON；施工时跑 `python3 scripts/check-impact.py --files ...` 出影响清单，逐入口实测记「通过 / 不通过 / 没测到」。
- 改 `pearnly_core` → 合入前在生产镜像跑完整 `ci-candidate-checks offline`。
- D 改 `companion/` → companion 测试 + 合同测试；发版走 `companion/README.md`。

## 9. 存储与成本

- A：每次引导多一个时间字段，可忽略。B、D、E：无新增外部调用。
- C：提示词改动的识别费用可忽略（系统提示缓存）；主要成本是一轮金标全量评测的识别费，**跑前报金额**。无新增固定月费。

## 10. 删除、作废、追溯

- 不涉及：删对话时引导运行照旧一起删（`run.forget`）。

## 11. 文案与官方 UI

- A：不新增文案。
- B：复核卡按原因分行。等待原因用服务端已有的 `MASTERS_TEXT` 句子；「写不了 / 待核 / 这次留下」需要几个短标签——施工时先找已有词条复用（`op.doc.*`、`guide.*`），确需新增按官方风格写、过 `scripts/check-copy.py` 并附 `--report`；不改已有文案。
- C、E：E 若接历史，依据标签复用已有「按 Express 历史」类词条（施工时核对词条是否存在）。
- D：不新增文案（只改哪一行显示查找中）。

## 12. 测试与验收

- 单元：`guidePlacement` 新规则（开着的在末尾；结束的按 `acted_at`；11-26 场景不回归；旧事件回落）；滚动纯函数；`isWaiting` 认复核等待；`documents.stage()` 等待不进 `held`、读到后进出题；D 的四个并发用例。
- 离线回归 / 候选检查：按第 8 节。
- 测试环境实测（Windows 测试机，testcowork / testerp 测试租户，跑实时源码）：逐入口截图「卡在最底下且自动可见」——Cowork 直写 ซื้อ / ขาย、Cowork 代录（本地 Express）、ERP 直写 ซื้อ / ขาย、ERP 收款、MR.ERP（专属测试账套）、手机网页；B 用「账套科目表未读」状态复现等待 → 读完自动进出题；D 在测试机2 首装复现加 / 删位置不被覆盖。云端 Express 代录只能 20:00–07:00 连，排夜里。
- 证据与截图记在本任务记录 `docs/work/2026-12-03-cc-guided-step-order.md`（开工后建）。

## 12a. 要问用户 / 主会话的点

| # | 问题 | 我的建议 | 不定的影响 |
| --- | --- | --- | --- |
| 1 | A 用户往上翻历史时，新步骤出现要不要强制拉回底部 | 不强制，出 ↓（与 Claude 一致）；在底部附近时自动滚 | 强制拉回会打断看历史 |
| 2 | C 是否本批改识别提示词（要跑金标全量，产生评测费） | 本批做，跑前报费用 | 不做则印了买方的油票继续被降成简易税票，ERP 线丢进项 |
| 3 | E 推荐口径 | 先修 C + 接 Express 历史；无历史的真简易税票仍推荐记费用 | 维持现状则新加油站反复推荐记费用 |
| 4 | 分支盘点里「需人定」的几项（第 14 节） | 见第 14 节 | — |

## 13. 工作量与排期（机器耗时）

可独立交付的步骤与依赖：

1. A + B（前端 + `pearnly_core`，一个分支）：写代码约 1.5–2 小时；单元 + 架构 + 文案 + 候选离线检查约 1 小时；测试环境逐入口实测截图约 1–1.5 小时（云端 Express 代录排夜里）。**录制窗口在等这一步。**
2. D（companion，可与 1 并行、文件不重叠）：写代码约 1 小时；companion 测试约 15 分钟；测试机2 首装复现约 30 分钟；发版跟服务端批次。
3. C（识别提示词）：改动很小；金标全量 + 压测按闸门机器耗时（约 1–2 小时，另报费用）；与交接 2-7)（ERP 丢进项）合并，排期由新主会话定。
4. E：等用户定口径；接历史约 1–1.5 小时，依赖 C。

与主线下一批的冲突点：`thread.tsx`、`guide-run.ts`、`documents.py` 与 `cc-menu-one-rule`（改 `frontend/assistant` 4 个文件、`pearnly_core` 6 个文件）、`cc-attention-page-r`（改 `assistant.tsx`、`desktop.ts`）可能有文件重叠——D 改 `desktop.ts` 与 `cc-attention-page-r` 重叠，排期时注意先后。

## 14. CC 遗留分支盘点（用户 12-03：「能带上的带上，不要接漏接错」）

方法：本地与远端全部分支对 origin/main `a934767b2` 做 `git cherry` + 同标题比对，筛出 69 个可能有遗漏的分支，分四组逐个看实际 diff、在主线搜等价代码 / 测试 / 记录。全程只读。

### 建议带上

| 分支 | 内容 | 能否干净合入 | 备注 |
| --- | --- | --- | --- |
| `pearnly/cc-attention-page-r` | 「正在看这里」页面一半（`lib/attention.ts`、上报接口）；主线只有服务端 `attention.py` 与桥方法，服务端 `attention.seen` 在主线无生产调用方，功能半截（12-03 交接第 8 项也记了） | 冲突在 `assistant.tsx`、`desktop.ts`、两个测试、三个登记表，都是两边同处各加一行，两边都留 | 要人工变基、候选离线检查、截图验收 |
| `pearnly/cc-menu-one-rule` | CC 菜单一套规则（Cowork 声明账本判定、`offered_for` 新口径） | 5 个提交按顺序全部干净 | 已排下一批；差候选检查、流程、code-review、生产只读核对、逐入口实测 |
| `pearnly/cc-card-gates`（低优先） | CC 卡片源码闸门 + 渲染闸门 | 冲突 1 处 `cc-card-scenarios.json`，取主线 27 场景版 | 源码闸门对主线前端跑过 PASS；渲染闸门未跑；最后一个提交 `a089db8e6` 只在本地 |

### 需人定

| 分支 | 卡在哪 |
| --- | --- |
| `pearnly/express-cloud-stage2-build`（`0fc853faa`，云端 Express 第二阶段整条线最新最全） | 整条线没进主线；卡在：①云端代录核公司的新依据要用户定；②Flows 检查红；③工作日期修法真机未证实。另有三条可单独先拆：`cdeaeff7d`、`0f16d74d8`、`b25d904cc`（后者与主线 12-01 `b960960bb` 等是同题不同修法，变基时逐一核行为）。跨年工作日期一串（`a7170b997`…`919170e89`）记录写「年底前必须上线」，是否先拆需人定 |
| `pearnly/cloud-window-size-impl`（只在本地） | 连接窗口可放大 / 最大化（`59225ead4` + `0c14da719` 中窗口一段），方案待用户定 |
| `pearnly/cc-precheck-book-wiring` | 第 2 步接线主线没有，需在现主线重做；先要定 CC 桌面版遇到这四种情况停下问还是自己挑 |
| `pearnly/cc-own-tax-once-2` | 主线另一种做法（方向题）大体覆盖；11-12 交接定 own-tax 暂缓 |
| `origin/pearnly/cc-wake-socketio-proof` | 只是证明文档 + 实验脚本；「长连接叫醒」第二步做不做 11-24 起没人审 |
| `pearnly/express-operator-pilot-6bffe4` | 代码已被正式代录取代；主线评估文档引用了它的试点报告 `docs/work/2026-10-26-express-operator-pilot.md`，删分支前决定是否只带这一个文件 |
| `pearnly/cc-card-expiry` | 功能已在主线；只剩一份未审的 `docs/development/card-expiry.md` 草稿，要不要留档 |

### 不该带（已在主线 / 被取代 / 探针实验）

- 已在主线或被取代：`cc-attention-page`（= -r 前 3 个）、`cc-precheck-words`、`cc-no-self-read`、`cc-own-tax-once`、`cc-isacc-cogs`、`wire-old`、`cloud-request-worker-start`（全在 stage2-build 里）、`worktree-agent-a1b8249b13f8d37e4`（37 个提交已经 `eef7da6e2` 进主线又被取代；工作树里 25 个暂存改动是旧代录界面中间稿，作废）。
- 探针 / 实验 / 草稿：`express-cloud-stage2-v130 / v134 / v135 / v136 / probe`、`cloud-window-size-probe`（只改版本号或测试开关）、`twpc-combo-1125`、`tmp/h5-red`、`cc-party-once-scenario`。
- 与卡片顺序 / 滚动相关的：上述分支都没有碰对话流、卡片插入或自动滚动。

### ERP / 票据类

- **他人进行中（主会话 12-03 下一批第 1、2、3、6 条，不另摘）**：`ledger-book-on-document`、`write-needs-ledger`、`series-lock`（游离工作树 `friendly-mestorf-7b75bf` 与它一致）、`express-answer-search`。
- **建议带上（已在主会话队列第 8 条）**：`cc-erp-documents-manual`（ERP 单据新建 / 修改 `amendment.py`；4 处冲突都在登记与文档文件；变基后带，补 LINE 真机）。
- **主线缺、不能摘、要在新主线重做，需人定排期**：
  - `cc-ticket-identity-3`（一票一身份：`ticket_identity.py` 等都不在主线，`check_present` 无调用方；落后 1821 个提交、15 处冲突、当时没真机）。
  - `erp-code-backfill` + `cc-result-unknown-unified`（+ 工作树 `stoic-a1-evidence`）：ADR-027 §6「结果不明由人去账本核对 / 补码」，主线只做了 MR.ERP；原电脑被移除后结果不明件可能一直排队没出口（读代码推断，未实测）；要随 CC 桌面版发版。
  - `erp-cc-sales-tickets` 剩余的「ERP 问哪一方是本公司」（`681c8a0cb`、`66dd512c1`、`d78ee9438`）。
- **可选、低价值**：`119af943d`（干净；主线确认时已剔除被挡的单）、`flows-env-retry` 的 `a15a0d79e`（测试工具）。
- **非 CC 范围但主线缺**：`sql-clock-framework-now`（`10566b121`、`43f832bb5` 干净，合前补全闸门与候选离线）；`i18n-pack-equals-glossary`（思路可留，数据要重生成）。
- **已在主线 / 被取代 / 作废**：`cc-ticket-identity`、`-2`（被 -3 取代）、`erp-cc-direct-menu`、`erp-cc-edit-document`、`erp-cc-stock-lookup`、`list-mobile-widths`、`mixed-operators-parens`、`b4-pre-rebase-backup`；工作树 `parity-lab-src` 属一票一身份第 1 轮。
- 更正 12-02《搁置改动盘点》两处：erp-code-backfill 的人工核对 / 补码、一票一身份的规则与调用方，主线都**没有**。

### 集成与文档类

- 集成分支 `integration-1114`、`-r1/-r5/-r6/-r8/-r9`：已在主线，没有只在集成分支上的真修复；`acc-l3-1124-backup` 是备份。
- **建议作为存档带上的文档**（主线文档按分支名引用、主线却没有，删分支链接就断；合并试算都干净）：`cc-frontend-audit-373405`、`cc-frontend-backlog-status`（公开扫描 0 拦）；`line-item-stock-choice-770877`、`express-write-speed-20761e`、`shared-write-exp-f03e6a`、`prod-speed-2-5237c8`（单摘 `b8d904bd7`、`428019477`、`7c55fd0bf`、`8d69c624b`）——后四支公开扫描有拦截，推送前把真实名字换成占位值。
- 需人定：`testpc2-env-2891e5`（第二台测试机一节停在 11-12，要改写 4 处真实机器名、核内容是否还准）；`cloud-connect-eval-8af508`、`cloud-window-size-eval`（随云端第二阶段一起带）；`series-lock-assessment`（随 `series-lock` 一起合）。
- 已在主线 / 被取代 / 作废：`cc-coverage-matrix-eccdec`、`stock-count-unknown-assess`、`flows-on-github-ed0bb3`、`cc-to-dsh-assess-c90da6`、`prod-speed-5ce086`。

### 与本修复相关的历史记录（防重复、防回归）

- `b2af3e480`（11-16）引导卡按时间插进对话；`dd8c65f59`（11-26）改按服务端开始时刻（第 1 节 A 的回归约束）；`48d03a4db`（11-09）开始前卡排到第一句之后；`c0b210ebd`（11-19）提问卡浮在输入框上方、单选自动翻下一题。
- 已知未修：新开引导时卡片先用浏览器时钟占位（`thread.tsx:263`），时钟差几秒时短暂排错，补拉后归位——A 的「开着的卡固定在末尾」顺带消除。
- 全仓 `scrollIntoView` 只在定时任务页和会话栏用，没有「新卡 / 下一步滚进视野」——即 A 第 3 点要补的。

### 合入方式（建议）

带上的分支不并进本修复分支，各自按主线集成流程单独变基、过闸、合入（避免一个分支混几件事、出问题难回退）；与本修复文件重叠的按新主会话排的先后变基。

## 15. 调查笔记位置（本机共享笔记目录，不进仓库）

`~/Library/Application Support/Claude/side-session-notes/local_32c94eb4-d351-49f6-a3cf-9d97ff3a8d5a/cc-guided-step-order/`（另有本评估的副本）：`C-buyer.md`、`D-locations.md`、`E-fuel-vat.md`、`audit-A.md`、`audit-B.md`、`audit-C.md`、`audit-D.md`。
