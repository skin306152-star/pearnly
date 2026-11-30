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
  只本对话公司、员工只看自己的班）→ 日期段（班次记录、收银记录；推荐本对话月份，截止不早于起始）→ 收银记录的类型、状态、搜索词（可不答）→ 确定。
  - 当前班次 `shifts.current_shift`、班次汇总 `shifts.summary`（收银台 / 交班记录页同两个）：结果卡写状态与汇总事实（销售笔数、退款笔数、毛额、
    净总计、应有现金，全用页面已有词）；没开班写「尚未开班」（`trade.noShift`）。
  - 班次记录：按日期取交班记录页同一个列表，把这几个班交给交班记录页「导出」同一个 `output.workbook(names)`，工作簿进对话；一个班都没有不出文件。
  - 收银记录：收银记录页同一组筛选交 `sales.count_sales`（页面 `api_sale_total`），结果卡写「N 张小票」。逐张明细用打字工具。
  - 全部在 `masters.company.acting(本对话公司)` 下执行；权限、公司收银开关（`guard._require_pos_for_cashier`）、员工只看本人的，都由这些函数自己判；
    被拒原句退回第一步。菜单 `allowed` = 有 cashier.read / shifts.read / receipts.read 之一且 `pos_enabled_any`（侧栏收银三页同一判据）。
- 只读打字工具 `erp_cashier`（`cashier/cc_tools.py`）：current_shift / shift_summary / shifts / receipts（带总数，可按班次）/ receipt，20 一页。
- **退款、作废、开关班、柜台收款不进 CC**（主会话 11-30 ②）：不提供任何写入口。
- 小票导出：网页收银记录页没有导出，按建议 A 只做查询（已发主会话；若定 B 再补）。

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

- 离线 `tests/test_erp_cashier_guide.py` 12 条（接进 CI）：菜单同侧栏判据（没开收银台 / 没能力不出、代录没有）、各项按能力码列；当前班次事实、没开班；
  汇总只列本公司的班、别家公司的班答不进去；别人的班被服务原句退回；导出按对话月份、只导本公司本月的班、空不出文件；日期颠倒退回；
  收银记录筛选与页面同参数（搜索词 = q）；不能用的对话公司拒；打字工具只读。

## 验证

（随块更新）
