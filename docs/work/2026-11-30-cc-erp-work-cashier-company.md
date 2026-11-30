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

## 验证

（随块更新）
