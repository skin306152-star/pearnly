# 定时任务预设补「服务税口径」（12-17）

分支 `pearnly/folder-service-vat`，基线 origin/main `04b5f05a4`。主会话 12-17 派活：真机发现 Cowork 文件夹 / 定时任务
遇到赊购服务票必停在 `choice_needed:service_vat`，任务预设里没有这一项。

## 1. 现状（只读核实）

- 预设定义只有一份：`apps/pearnly_cowork/pearnly_cowork/folder_intake/contracts.py` 的 `KINDS`
  （payment / vat / account / item / department）、`defaults()` 校验、`applicable()` 按方向与入账方式取适用项。
- 用到这份定义的入口（同一份数据 `defaults_json`）：
  - Cowork 网页「定时任务」弹窗 `public/desk/intake-folders.js`（默认处理一段）；
  - CC 任务卡 `frontend/assistant/src/components/scheduled-tasks.tsx`（同一接口 `folder_intake.api.save`）；
  - CC 引导式建任务 `assistant/guided/folder_task.py`；
  - CC 对话工具 `cowork_save_folder_task`（`assistant/tools.py` 参数表、改前改后卡片）。
- 推送端已通用：`folder_intake.push.rule_fixed` 把预设转成 `fixed`，`express_rules.push.choices.resolve` 里 `chosen()`
  对除对方档外的任何一类都先看 `fixed`；`_service_vat` 用 `chosen(service_vat.KIND, …)`，选项编码 `accrual` / `cash_basis`
  由 `service_vat.chosen_value` 转成 1 / 2 写进载荷。人工重推经 `cowork_push_fixed_choices` 钩子同一条路。
  所以**推送端不用改**，缺口只在任务设置这一层。
- 题目现在怎么问：网页复核 / 手机 / CC 引导都用通用选择题，题名 `guide.q.service_vat`（服务税口径），选项
  `guide.option.service_vat.accrual / cash_basis`（权责发生制 / 收付实现制）；公司记忆页（`companies/choices.py`）可改。
- 何时会问：只有进项赊购、有税、有服务品（含没有明细）且账套历史定不了时（`_service_vat`）；销项的同类题只在引导模式问，
  定时任务不走引导模式，不会停。故适用范围 = 进项任务（服务、存货两种入账方式都可能有服务行）。
- ERP：没有文件夹 / 定时任务（11-12 定「ERP 定时 / 文件夹先不做」）；MR.ERP 任务不摆默认处理一段，也没有这道题。无同类缺口。

## 2. 改法

- `contracts.KINDS` 加 `service_vat`，取值 `accrual` / `cash_basis`（同 `service_vat.OPTIONS` 的编码），`applicable` 进项加上。
- 网页弹窗、CC 任务卡：默认处理一段加一个下拉，与其他预设同一处、同一组件，进项才显示。
- CC 引导式：进项多一步可跳过的选择题；复核卡列出。
- CC 工具：参数表加 `service_vat`，卡片显示用原有词条。
- 没设的仍照现状停下问。

## 3. 文案

- 网页 / CC 任务卡 / CC 工具卡片：题名、选项全部沿用 `guide.q.service_vat`、`guide.option.service_vat.*`，**新增 0**。
- CC 引导式步骤标题由引擎按 `guide.step.folder_task.<键>` 取，无法改指向：新增一个键
  `guide.step.folder_task.service_vat`，四语文字与 `guide.q.service_vat` 完全相同（Service VAT basis / 服务税口径 /
  เกณฑ์ภาษีบริการ / サービス消費税の基準），不是新措辞。

## 4. 验收

- 单测：预设校验、适用范围、`rule_fixed` 带值后 `resolve` 不再出这道题（没设仍出）、引导式多一步、工具参数表。
- 流程：受影响的定时任务流程（网页 / CC）。
- 截图：网页任务弹窗、CC 任务卡（进项）。

## 5. 结果

（施工后补）
