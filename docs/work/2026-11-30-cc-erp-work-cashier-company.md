# CC 补齐 ERP · P4：任务看板、收银只读、公司（2026-11-30）

分支 `pearnly/cc-erp-work-cashier-company`，基 origin/main 9c431d0cb。评估：[单据与往来类](2026-11-30-cc-erp-parity-docs.md) §2.2、§5 P4（主会话 11-30 审定，范围不重议）。
三块各一个提交；本记录随每块更新。

## 块 1：任务看板（ERP 接上，产品函数抽到共用层）

### 做了什么

- **共用层** `pearnly_core/assistant/work_guide.py`（新，文件头写明多产品共用）：Cowork 看板引导的产品函数原样搬来，包成
  `WorkGuide(看板包, 词条前缀)`。共用层不导入产品包：用时按名字取 `<包>.api / access / service`；词条 `<前缀>.work.*` 两产品各有一份同义词条。
  `guide.*.work` 这组步骤 / 选项词条两产品同名，各在自己的术语表。
- **Cowork** `assistant/guided/work.py`：只剩声明 `GUIDES`（一字未改）+ 绑定 `WorkGuide("pearnly_cowork.work", "cowork")`；行为不变
  （`tests/test_cowork_work_guide.py` 11 条原样通过，没有改一行）。
- **ERP** 新声明 `work/cc_guide.py`（业务 id `work`，菜单「任务管理」，图标 kanban，order 90 与 Cowork 同——闸门要求同 id 同序），
  绑 `WorkGuide("pearnly_erp_portal.work", "erp")`；只直写，三种账本的公司都给（看板不按公司隔开、不写账本，用户 11-16）。
  只转调看板页同一组 `work.api`（boards_list / board_lists / board / card / create / update / move / toggle_done / comment）与 `work.service.attach`；
  权限由看板服务判（看板成员、tasks.use），菜单 `allowed` = `work.access.allowed`（看板页同一口径）。
- **只读打字工具** `erp_work_board`（一块看板的列表与卡片要点，``mine`` 只留分派给本人的）、`erp_work_search`（看板页筛选区同一个 `search`）
  （`work/cc_tools.py`）；参数与 Cowork `cowork_work_board / cowork_work_search` 一致（候选离线的两产品工具一致检查）；建改移动评论由描述指向引导卡。ERP 不另加写入型看板工具（评估 §2.1：写入一律经引导卡）。
- 术语表：ERP 加 `guide.business.work` 等 25 条步骤 / 选项词条（与 Cowork 同字同译）+ 工具标签 / 步骤名 4 条；四语齐，`i18n-build.py` 重新生成。
- 已在共享笔记接缝约定文件登记（抽共用层）。

### 闭环口径

在 CC 里建卡 → 看板页（同一个 `work.service.board` 取数）上就有这张卡，标题一致、在所选列表；之后在看板页可照常改、移动、评论（同一张卡、同一组接口）。
流程 `erp.cc.guide.work` 的 verify 断言的就是看板页取数里看得到。

### 产品地图（ERP 基线 −9 行，逐行依据）

| 行 | 补了什么 | 依据 |
|---|---|---|
| `erp.desk.pearnly-tasks` | `cc = ["erp_work_board"]` | 本块：看板页的读有打字工具，卡片动作有引导卡 |
| `….action.erp.work.archived.title` | `cc_na` | 已归档区（恢复 / 彻底删除）是低频的看板整理，去看板页；CC 卡只办在用的卡片 |
| `….action.erp.work.board.create` | `cc_na` | 建看板是看板管理员设置（名称、可见范围、评论权限表单） |
| `….action.erp.work.board.members` | `cc_na` | 看板成员与角色是权限设置，涉及他人访问 |
| `….action.erp.work.board.settings` | `cc_na` | 看板设置表格 |
| `….action.erp.work.fields.manage` | `cc_na` | 自定义字段定义是设置表格；字段值随卡片 |
| `….action.erp.work.labels.manage` | `cc_na` | 标签定义是设置；给卡片贴 / 摘标签在 CC 卡「标签」 |
| `….action.erp.work.notify.title` | `cc_na` | 页面右上角的提醒列表；CC 有自己的对话提醒 |
| `….action.erp.work.rules.manage` | `cc_na` | 自动规则是设置表格 |

说明：Cowork 看板页同名 8 行（`cowork.desk.pearnly-work.action.*`）仍在基线里，不在本任务范围；口径相同，是否同样写 `cc_na` 交主会话定。

覆盖总表：board 行 ERP 直写格 `out:ERP 看板工具未做` → `done`（依据 + 页面流程 `erp.cc.guide.work`）。

### 测试

- 离线 `tests/test_erp_work_guide.py` 16 条（接进 CI 引导那一步）：同 Cowork 的 11 条走 ERP 绑定 + 词条用 `erp.work.*`、没有看板功能不出菜单、
  看板服务拒绝（没权限）原句退回且回滚不写、看不到的看板选不了也答不进去、打字工具只读同看板页取数。
- 流程 `erp.cc.guide.work`（新）+ 回归 `cowork.cc.guide.work`，电脑 + 手机。结果见「验证」。

## 块 2：收银只读

### 做了什么

- 新声明 `cashier/cc_guide.py`（业务 id `cashier`，菜单「收银」，图标 store，只直写、`writes: False`，三种账本的公司都给）+ 产品函数 `cashier/guide.py`：
  看什么（当前班次 / 班次汇总 / 班次记录 / 收银记录，各按收银三页的能力码列）→ 班次（汇总时；交班记录页同一个 `shifts.list_shifts`，服务端翻页，
  只本对话公司、员工只看自己的班）→ 日期段（班次记录、收银记录；必答、推荐本对话月份点一下即可，截止不早于起始；code-review 前是可不答，不答会导出全部班次）→ 收银记录的类型、状态、搜索词（可不答）→ 确定。
  - 当前班次 `shifts.current_shift`、班次汇总 `shifts.summary`（收银台 / 交班记录页同两个）：结果卡写状态与汇总事实（销售笔数、退款笔数、毛额、
    净总计、应有现金，全用页面已有词）；没开班写「尚未开班」（`trade.noShift`）。
  - 班次记录：按日期取交班记录页同一个列表，把这几个班交给交班记录页「导出」同一个 `output.workbook(names)`，工作簿进对话；一个班都没有不出文件。
  - 收银记录：收银记录页同一组筛选交 `sales.count_sales`（页面 `api_sale_total`），结果卡写「N 张小票」。逐张明细用打字工具。
  - 全部在 `masters.company.acting(本对话公司)` 下执行；权限、公司收银开关（`guard._require_pos_for_cashier`）、员工只看本人的，都由这些函数自己判；
    被拒原句退回第一步。菜单 `allowed` = 有 cashier.read / shifts.read / receipts.read 之一且 `pos_enabled_any`（侧栏收银三页同一判据）。
- 只读打字工具 `erp_cashier`（`cashier/cc_tools.py`）：current_shift / shift_summary / shifts / receipts（带总数，可按班次）/ receipt，20 一页。
- **退款、作废、开关班、柜台收款不进 CC**（主会话 11-30 ②）：不提供任何写入口。
- 更正评估：评估 §2.2 / 任务书写的「小票查询导出」与实际不符——网页收银记录页没有导出（只有交班记录页有 `api_shifts_export`）。主会话 11-30 定 A：网页没有的导出 CC 不新做，小票只做查询，班次记录照网页导出进对话。

### 闭环口径

CC 里看到的就是三页同一个函数回的数：汇总事实 = 交班记录页点开那个班的汇总；导出的工作簿 = 交班记录页筛同日期、全选导出的那一份。
流程 `erp.cc.guide.cashier` verify：对话里那份工作簿的班次编号 = 交班记录页同日期查询的班次编号（非空）。

### 产品地图（ERP 基线 −3 行）

| 行 | 补了什么 | 依据 |
|---|---|---|
| `erp.desk.pearnly-pos-shifts` | `cc = ["erp_cashier"]` | 本块：班次列表 / 汇总有读工具，导出有引导卡 |
| `erp.desk.pearnly-pos-receipts` | `cc = ["erp_cashier"]` | 本块：小票列 / 看 / 计数有读工具与引导卡；退款、作废不进 CC（主会话 ②，页面上办） |
| `erp.desk.pearnly-cashier.action.trade.recentOrders` | `cc = ["erp_cashier"]` | 收银台「最近订单」= 当班小票：`erp_cashier` current_shift + receipts(shift) |

覆盖总表：新加 `cashier` 行，ERP 直写 `done`（页面流程 `erp.cc.guide.cashier`），Cowork 两格 out（Cowork 没有收银台）。

### 测试

- 离线 `tests/test_erp_cashier_guide.py` 13 条（接进 CI）：菜单同侧栏判据（没开收银台 / 没能力不出、代录没有）、各项按能力码列；当前班次事实、没开班；
  汇总只列本公司的班、别家公司的班答不进去；日期没答不能确定；别人的班被服务原句退回；导出按对话月份、只导本公司本月的班、空不出文件；日期颠倒退回；
  收银记录筛选与页面同参数（搜索词 = q）；不能用的对话公司拒；打字工具只读。

## 块 3：公司（改资料、同步、新建公司）

### 做了什么

- 「公司资料」卡（业务 id `company`，声明 `masters/cc_guide.py`）的「操作」加三项，产品函数在新文件 `masters/guide_company.py`，`masters/guide.py` 按操作分过去：
  - **编辑公司资料**（能管公司的人，`company.manage`）：先选要改的几项（多选，字段同公司页基本信息：名称、简称、税号、分店、增值税登记户、电话、联系人、
    邮箱、PromptPay 收款、公司类型、地址、备注、收银台开关）→ 只问选了的（推荐现值，点一下即可）→ 复核 → 确定 = 公司页「保存」同一个
    `masters.company.update_company`（只交选了的几项，同页面只改交上去的）。接了 Express 的公司可选项里没有名称、电话、地址（公司页只读，
    服务端 `express.locks` 照样拦）。收银台清单、收款方式、Logo 这几张设置表不进 CC（评估 §2.3）。
  - **同步 Express / 同步 MR.ERP**：只在公司页出那颗按钮时列（`team.manage` + `express.push.linked` / `mrerp.catalog.company_view().linked`，
    同 `get_profile`），确定 = 页面同一个 `express.api.sync_company` / `mrerp.api.sync_company`；结果卡改用 `masters.guide.add_result`
    （原来「添加公司」的结果卡），每次取卡现读公司上同一个 `express_sync_state`：同步中（并过一会儿再取）/ 已同步 / 同步失败等公司页同一个词。
    笔记三项的结果不变（回包没有 companies，add_result 原样返回 form_result）。
  - 菜单 `allowed` 改为 `allowed_company`：原来能写知识库的人照旧；另外能管公司、能同步的人也见这张卡（只列他能办的几项）。笔记三项只给能写知识库的人。
- 「添加公司」卡（`company_add`）清单最前面多一项「**新建公司**」（只给能管公司的人；第一页让出一格、后面各页顺延，不漏不重；搜索时按词匹配）：
  选了它（要单独选，和连接里的公司一起选退回）→ 公司名称（必答）+ 其他资料（多选，可不选）→ 选了的那几项 → 复核 → 确定 = 公司页「新建公司」同一个
  `masters.company.create_company`，仓库 / 收银台 / 收款方式照新建表单默认（一个「主仓」、一台「收银台 1」、四种收款方式），之后在公司页改。
  不能管公司的人清单与原来一模一样；原流程第一题仍是公司（`erp.cc.guide.company-add` 不变）。
- 打字工具 `erp_company_profile` 描述加一句：改资料 / 同步开「公司资料」卡，新建开「添加公司」卡（给模型看的，不是界面文案）。

### 闭环口径

- 改资料：CC 确定后公司页（`get_profile`）读回就是这个值，没选的项不变；之后在公司页可照常改。
- 同步：CC 里点同步 = 公司页那颗按钮，公司上的同步状态同一个字段，结果卡与公司页那一栏显示同一个词。
- 新建：公司列表（公司页 / 左上角切换同一个 `company_options`）里有这一家，带一个仓、一台收银台，不接账本；之后可在公司页补设置、在 CC 里改资料。

### 产品地图（ERP 基线 −4 行；另 1 行 cc_na 改 cc）

| 行 | 补了什么 | 依据 |
|---|---|---|
| `erp.desk.pearnly-company.action.company.save` | `cc = ["erp_company_profile"]` | 本块：「公司资料」卡编辑公司资料 |
| `….action.company.syncExpress` | `cc = ["erp_company_profile"]` | 本块：「公司资料」卡同步 Express |
| `….action.company.new` | `cc = ["erp_company_add"]` | 本块：「添加公司」卡新建公司 |
| `….action.Cancel` | `cc_na` | 新建公司表单的「取消」：回列表的导航，没有业务动作 |
| `….action.company.syncMrerp`（原 `cc_na`） | `cc = ["erp_company_profile"]` | 本块：「公司资料」卡同步 MR.ERP（原写不进 CC，现在进了） |

覆盖总表：company_info、add_company 两行 ERP 直写格的依据补本块，页面流程加 `erp.cc.guide.company-edit`、`erp.cc.guide.company-new`。

### 测试

- 离线 `tests/test_erp_company_guide.py` 13 → 26 条（原 13 条一字未改、照样通过；补的替身：能力码、公司页函数、同步）：只能管公司的人也见卡且只列改资料；
  先选要改的项、推荐现值、只交选了的；接 Express 的公司选不了名称 / 电话 / 地址；公司页函数拒绝原句退回、不写；不能用的对话公司拒；
  同步项跟公司页按钮判据、结果卡现读同步状态（同步中 → 已同步）；MR.ERP 只给接着的；不能管公司的人清单不变；新建公司排第一、翻页不漏不重；
  新建要单独选；新建转调 create_company 带表单默认；新建被拒退回。

## 验证

| 层 | 内容 | 结果 |
|---|---|---|
| 离线 | `test_erp_work_guide`（16）、`test_cowork_work_guide`（11，原样）、`test_erp_cashier_guide`（13）、`test_erp_company_guide`（26，原 13 条原样）；均接进 CI | 通过 |
| 本地全闸门 | `gate.sh`（development.yml 全部步骤） | 9c28c09e7 上 299 步 exit=0（之前 4c2778016 上红 3 步：共用件调用方没登记、改资料流程直接写公司字段，已修） |
| 候选离线 | `cand-local.sh offline`（生产镜像 4b5dec8b），9c28c09e7 | LANE EXIT 0（118 组）；中途 8a1ce4f8c 前一次拦下两产品同类工具参数不一致（work_board 的 keyword / mine），已照 Cowork 模板拆成 erp_work_board + erp_work_search |
| 页面流程 | 自己的栈 pearnly-p4-lab（端口 18931–18933），电脑 + 手机 | 新流程 `erp.cc.guide.work`、`erp.cc.guide.cashier`、`erp.cc.guide.company-edit`、`erp.cc.guide.company-new` + 回归 `cowork.cc.guide.work`、`erp.work.board`（网页看板）、`erp.cc.guide.company`、`cowork.cc.guide.company`、`erp.cc.guide.company-add`、`erp.cc.guide.company-add.sync-failed`、`erp.company.actions`、`erp.company.create`（网页公司页）、`erp.cc.guide.supplier`：583ebc402 上 28/32，没过的 4 格（收银结果卡、改资料读回比较）修后在 9c28c09e7 上 4/4；其余 28 格之后的提交没动它们经过的代码 |
| 真机 | 本分支不写账本、不动 CC 桌面版与 LINE；同步 Express / MR.ERP 在实验栈没有接着的公司，见下「真机清单」 | — |

流程里查出并修掉的真问题：收银卡班次记录导出时取文件地址放在退出对话之后，被当成别人的文件拒掉、整张卡回滚（文件已放进对话、结果卡不出）——改成在对话里取（同收发存报表），离线替身补上「出了对话就拒」。

### 共用件连带回归（`check-impact.py`：命中 assistant，13 个入口；原因是新调用方登记与共用层新文件 `assistant/work_guide.py`）

| 入口 | 结果 |
|---|---|
| shared.assistant / cc.assistant（对话页、业务菜单） | 通过（上面各流程都从对话页点业务菜单进卡，两产品、电脑 + 手机） |
| cowork.assistant | 通过（cowork.cc.guide.work、cowork.cc.guide.company） |
| erp.cc.companies | 通过（erp.cc.guide.company、company-add、company-new、company-edit） |
| erp.cc.chat-push、erp.cc.stocktake、erp.cc.collection、cowork.cc-chat.push、cowork.cc.troubleshooting、cc.operator.thread、cc.operator.start-card、control.assistant、erp.page.collections | 没测到：本分支没改它们经过的代码（引导引擎、写入计划、推送、代录都没动；共用层只新加 work_guide.py，只被两份看板声明引用）；离线全闸门与候选离线通过 |

### code-review（medium）

| 发现 | 真问题 | 修了 | 耗时 |
|---|---|---|---|
| 3 | 2 | 2 | 约 10 分钟 |

修：收银日期改必答（原先可不答，直接确定会导出全部班次 / 数全部小票）；删掉公司草稿里走不到的「没改」分支。没修的 nit：只有 team.manage、不写知识库的人在没接 Express 的公司上见「公司资料」卡但没有可办的项（菜单判不了公司）。

### 新增文案（`check-copy.py --report`，基线 9c431d0c）

新增 73、改动 0、拦截 0、标黄 11（都是步骤标题与现有字段同词，照写）。新词条：菜单 `guide.business.cashier`「收银」；步骤标题（看板 25 条与 Cowork 同字同译、收银 8 条、公司 27 条，全部沿用页面已有字段词）；
选项 `guide.option.cashier.current`「当前班次」、`guide.option.cashier.summary`「班次汇总」、`guide.option.company.profile`「编辑公司资料」；事实 `guide.fact.cashier.receipts`「{0} 张小票」、
`guide.fact.company_add.new_alone`「新建公司要单独选」；步骤 `guide.step.company.fields`「修改项」（原「要改的项」被 R-TALK 拦，改）、`guide.step.company_add.fields`「其他资料」；工具标签 / 步骤名 6 条。四语齐。

## 真机清单（本分支没做，主会话排）

1. 测试机 TEST 账套那家接了 Express 的测试公司（不是 3 家真客户公司）：CC「公司资料」→ 同步 Express → 结果卡「同步中」→ 过一会儿再看结果卡变「已同步」；**通过标准**：公司页 Express 一栏的同步状态与时间和结果卡同一个词。
2. 同一家：「公司资料」→ 编辑公司资料 → 可选项里没有名称 / 电话 / 地址；改联系人 → 公司页读回一致。
3. MR.ERP 测试账号那家（若在测试租户接着）：同步 MR.ERP → 结果卡状态与公司页那一栏一致。

## 限制与已知

- 看板引导的「看板」一步是自动定下的默认看板（同 Cowork），改看板要点开「已定」；流程按卡片实际所在的看板核对。
- 小票不导出（网页没有，主会话定 A）。
- Cowork 看板页同名 8 行页头动作仍在基线（本任务只收 ERP），口径相同。

