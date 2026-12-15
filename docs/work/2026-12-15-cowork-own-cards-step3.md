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
2. **代录、直写的可选单只取进本人待录的单**（判据一处：新增 `folder_intake/ownership.py` 的 `keep`）
   - 进本人待录 = 本人上传的 + 文件夹定时任务读进来的（不论负责人是谁）。
   - **有意留的口子（主会话 12-15 定 B）**：定时任务的单的所有者是任务负责人，而负责人会随最后保存 / 启用任务的人变；现在按人收会让办公室里原来处理这些单的人的待处理突然空掉，所以本步不按人分定时任务的单。**解除条件**：评估第 14 节第 6 步把负责人改成「保存时保留原负责人」上线后，去掉 `ownership.keep` 里的这个例外，定时任务的单也只归负责人。
   - 定时任务的单在识别记录上没有单独标记，按原件（`source_file`）对回「Cowork Folder Intake File」的文件行认（同 `folder_intake.push.source_rules`）。
   - 待处理（`companies/pending._candidates`，按人取的那一路）：库里先按「本人 + 各定时任务负责人」粗筛，取回后用 `keep` 细判。它是侧栏「待处理」、CC 待处理工具（`company_tools`）、CC 待处理引导卡（`guided/pending`）、代录按单据去重（`pending.documents`）同一个来源，一处改全。后台汇总（早上汇总，`permitted=False`）不按人，照旧按负责人分发。
   - 代录资料（`assistant/operator_source.sources`、`elsewhere`）：清单照旧调 `tools.list_documents`（不改它），取回后用 `keep` 筛（`_mine`）；翻页仍按清单本身的位置走，筛掉的不补。
   - CC「单据」引导卡（`guided/pending` 的 documents 那份，**主会话 12-15 定 A**）：选「处理 / 改票面」（会开写账引导）时，清单只列 `keep` 留下的单，**同事的单在这两个动作下不出现**；确定时服务端再核一次，同事的单回「没有权限」、不开引导。导出 / 删除仍列全部（删除本来就要允许卡）。
3. 文案：不新增。

## 行为变化（大白话）

1. 同事在 LINE 上传的单，就算卡片被转到群里或别人手里，别人点「保存 / 取消」会回「没有权限」，单子不动。
2. CC 和网页里的「待处理」只列自己上传、还没处理完的单；同事的单不再出现在我的待处理和数量里。文件夹定时任务读进来的单暂时照旧谁都看得到（等负责人那件修好再收）。
3. 开代录时，可选的单只有自己上传的（加上定时任务的单）；同事上传、还没确认的单不会被我代录进账本。CC「单据」卡里选「处理 / 改票面」时也只列自己的单。
4. 能「看全部」的人在录入列表、CC 列单里照样看得到同事的单，只是不进自己的待处理和代录。

## 同类核对

| 入口 | 本步 |
| --- | --- |
| LINE 卡片 保存 / 取消 / 提问里取消 | 只认上传人（`card_save`） |
| LINE【查看结果】 | 原来就只认上传人 |
| 侧栏待处理、待处理页、CC 待处理工具、CC 待处理引导卡 | 同一个 `_candidates`，只列进本人待录的（本人的 + 定时任务的） |
| 代录资料、代录「这个月以外」计数 | 取回后按 `ownership.keep` 筛 |
| 代录按单据去重 `pending_documents` | 同 `_candidates` |
| 早上汇总 | 不按人（后台），按负责人发，不变 |
| CC「单据」引导卡（`guided/pending` 的 documents 那份） | 「处理 / 改票面」只列本人的（同事的不出现，确定时再核）；导出 / 删除列全部 |
| ERP | 不在本步（ERP 只看自己的在第 7 步） |

## 检查与验证

- 离线：`tests/test_cowork_companies.py` 205 条（新增「同事的单不进我的待处理、定时任务的单照样进」，代录资料按 `keep` 筛；临时去掉过滤确认会失败）；`tests/test_cowork_pending_guide.py` 新增「单据卡处理 / 改票面只列本人的、导出 / 删除列全部、确定时再核」；`tests/test_cowork_line_intake.py` 新增「卡片只认上传人」（要 Frappe 环境，候选离线里跑）。
- `check-architecture` PASS；`check-impact` 登记完整；`check-product-map` 通过。
- 全闸门、候选离线、code-review：见下方。
- 合入前在测试站点验（主会话 12-15：testcowork，轮到测试机时通知）：LINE 测试官方号用两个测试员工号，一个上传、另一个点卡片；待处理 / 代录可选单各看一次。

## 主会话 12-15 已定

1. 文件夹定时任务的单：选 B，本步不按人分（口子与解除条件见上「改什么」第 2 条）。
2. CC「单据」引导卡：选 A，「处理 / 改票面」只对进本人待录的单，同事的单不出现；导出 / 删除列全部。

## 合入前

- 全闸门（含 npm ci）：
  - `476e45cc0`（第一版）326 项全过。
  - 按主会话定的两条改完后 `f56342eec`：325 项通过；唯一失败是 `tests/test_express_operator_code_cc.py` 单独加载 `operator_source` 时没替身新模块 `folder_intake.ownership`。已补替身，并断言每页都经它筛，重跑通过（只改了这个测试）。
  - 日志 `~/pearnly-devtools/team-policy-1215/gate-s3b.log`。
- 候选离线（生产镜像 `b27e0159`）：`f56342eec` 上 LANE EXIT 0，含 `test_cowork_line_intake.py` 新用例。日志 `~/pearnly-devtools/team-policy-1215/cand-s3b.log`。
- 本机实验栈 `pearnly-tp1-cowork`（生产镜像 + 本分支源码），只写测试数据、跑完删除，5 条全过：
  - `ownership.keep` 真实查询：本人的 + 定时任务的（原件对上任务文件行），不含同事的；
  - `owners` 含本人；
  - 待处理候选不含同事的单；
  - 卡片「保存」「取消」非上传人都被拒，单子还在。
- code-review medium：2 条口径问题，已按主会话定的改（见「主会话 12-15 已定」）。
- 测试站点验：待主会话安排（testcowork）。
