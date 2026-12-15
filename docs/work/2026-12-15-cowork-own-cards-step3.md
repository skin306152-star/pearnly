# 权限层级第 3 步：Cowork 补 12-04 两条（2026-12-15）

评估见 [评估](2026-12-15-cowork-own-records-评估.md) 第 1.2、3.2、14 节；本步是第 14 节第 3 步，不依赖第 1、2 步。
分支 `pearnly/cowork-own-cards-step3`，基线 `origin/main` `3f2dff1fc`。

## 起点为什么是 main

主会话 12-15 提醒：合并头与自动推送整改在这两处都有相邻改动。核对过（`git diff origin/main...<分支>` 只看本步动的文件）：

- 自动推送整改 `pearnly/auto-push-human-only-047a1d`：本步的文件一个都没碰。
- 合并头 `pearnly/opv-merge-next-eed295`：动了 `assistant/operator_source.py` 一行（`account_set_key=..., company=company`，在 `_primary_fields` 附近）和 `assistant/tools.py` 的另外五处（第 21、317、882、893、1693、1749 行附近）；本步改的是 `sources` / `elsewhere` 的查询参数和 `list_documents` 的过滤，位置不重叠。

所以从当前 main 起分支，不叠在合并头上（合并头还没合，叠上去会把它未审的改动带进本步）。合并头合入后变基一次、重跑闸门。

## 改什么

1. **LINE 卡片「保存 / 取消」只认上传人**（`push/application/card_save.py`）
   - `save` / `cancel` 先判这张票的 `owner` 是不是当前用户，不是就回原生 `Not permitted`（`PermissionError`），什么都不推、不删。
   - 只有 LINE 走到这两个函数（卡片 postback、出卡前提问里的「取消」`line.save.drop`）；LINE 那层已有的错误处理把它回成一句「ไม่ได้รับอนุญาต」，不新增文案。
   - 【查看结果】原来就只认上传人（`line.save.show`），不变。
2. **代录、直写的可选单只取本人上传的**
   - 待处理（`companies/pending._candidates`，按人取的那一路）加 `owner = 当前用户`。它是侧栏「待处理」、CC 待处理工具（`company_tools`）、CC 待处理引导卡（`guided/pending`）、代录按单据去重（`pending.documents`）同一个来源，一处改全。后台汇总（早上汇总，`permitted=False`）不按人，照旧按负责人分发。
   - 代录资料（`assistant/operator_source.sources`、`elsewhere`）调 `tools.list_documents` 时带内部参数 `mine`，只列本人上传、还等着录的单；`list_documents` 不带 `mine` 时行为不变（CC 列单、录入列表照旧按权限看全部）。
   - `_other_month`（本人代录任务里放进来的月份外的单）本来就只取本人的任务，不变。
3. 文案：不新增。

## 行为变化（大白话）

1. 同事在 LINE 上传的单，就算卡片被转到群里或别人手里，别人点「保存 / 取消」会回「没有权限」，单子不动。
2. CC 和网页里的「待处理」只列自己上传、还没处理完的单；同事的单不再出现在我的待处理和数量里。
3. 开代录时，可选的单只有自己上传的；同事上传、还没确认的单不会被我代录进账本。
4. 能「看全部」的人在录入列表、CC 列单里照样看得到同事的单，只是不进自己的待处理和代录。

## 同类核对

| 入口 | 本步 |
| --- | --- |
| LINE 卡片 保存 / 取消 / 提问里取消 | 只认上传人（`card_save`） |
| LINE【查看结果】 | 原来就只认上传人 |
| 侧栏待处理、待处理页、CC 待处理工具、CC 待处理引导卡 | 同一个 `_candidates`，只列本人的 |
| 代录资料、代录「这个月以外」计数 | `list_documents(mine=True)` |
| 代录按单据去重 `pending_documents` | 同 `_candidates` |
| 早上汇总 | 不按人（后台），按负责人发，不变 |
| CC「单据」引导卡（`guided/pending` 的 documents 那份：导出 / 删除 / 处理） | **未改，待主会话定**：它是对话公司本月全部单据的维护清单（看全部的人能看），其中「处理」会对任意看得到的单开写账引导。要不要把「处理」也收成只认本人的单，属于口径问题，先问 |
| ERP | 不在本步（ERP 只看自己的在第 7 步） |

## 检查与验证

- 离线：`tests/test_cowork_companies.py` 205 条（新增「同事的单不进我的待处理」，并核代录资料查询带 `mine`；临时去掉过滤确认这条会失败）；`tests/test_cowork_assistant_tools.py` 272 条（新增 `mine` 只取本人）；`tests/test_cowork_line_intake.py` 新增「卡片只认上传人」（要 Frappe 环境，候选离线里跑）。
- `check-architecture` PASS；`check-impact` 登记完整；`check-product-map` 通过。
- 全闸门、候选离线、code-review：见下方。
- 合入前在测试站点验（主会话 12-15：testcowork，轮到测试机时通知）：LINE 测试官方号用两个测试员工号，一个上传、另一个点卡片；待处理 / 代录可选单各看一次。

## 待主会话定（code-review medium 提出，都是口径问题，没有擅改）

1. **文件夹定时任务的单只进负责人的待处理**：这些单的所有者是任务负责人（而且负责人会随最后保存任务的人变，评估第 3.2 节打算第 6 步才修）。加了按本人过滤后，原来办公室里谁都能处理的定时任务单只剩负责人看得到待处理、能代录。可选：A 照 12-04 口径接受（负责人就是上传人）；B 本步先不过滤文件夹任务的单，第 6 步修好负责人后再收。
2. **CC「单据」引导卡的「处理」**：它列对话公司本月全部单据（看得到的都列），「处理」会对同事的单开写账引导（直写）。可选：A 只对「处理 / 改票面」带 `mine`，导出 / 删除仍列全部；B 保持原样（「单据」是维护清单，不算待录）。

## 合入前

- 全闸门（含 npm ci）：`476e45cc0` 上 326 项全过，exit 0。日志 `~/pearnly-devtools/team-policy-1215/gate-s3.log`。
- 候选离线（生产镜像 `b27e0159`）：`476e45cc0` 上 LANE EXIT 0，含 `test_cowork_line_intake.py` 新用例。日志 `~/pearnly-devtools/team-policy-1215/cand-s3.log`。
- 测试站点验：待主会话安排（testcowork）。
