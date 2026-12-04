# 已知问题 #7 LINE 回复变泰文（窗口 6，主会话 12-04 派，用户批；#6 在 `pearnly/small-known-6`，#8 在 `pearnly/small-line-pick-number`）

清单见共享笔记「窗口6-已知问题未处理清单-1203.md」。#8「排队超 5 张多 1 次收费 push」归 `pearnly/small-line-pick-number`（排队卡分批放，测试已钉死不推送），不在本分支。

## #7 LINE 回复变泰文
- 定因：11-12 收款发凭证后那一条泰文，11-13 已真机取证（共享笔记「收款-凭证后语言-取证-11-13」）：锁定版 Frappe 的 `_()` 在后台任务里第一次调用时按任务用户（LINE webhook 排的是 Guest → 站点语言泰文）重设 `frappe.local.lang`，盖掉了任务开头设好的中文。
  已按类修进 main（6cdd86d72 共用 `pearnly_core.execution.language`：收款、Cowork、DMS 的 LINE 后台回复、识别、通知都改用它），11-13 真机复测通过。清单这条是照 11-12 的旧笔记写的。
- 本次按类再查直接设语言的后台路径，找到同一个原因还漏着的一处：LINE 道在短队列任务里排空时（`line_lane.lane.run`，扫描补投、请求线程满了时走它），任务用户是 Guest，各产品处理入口直接设本人语言、没标「已定」，这个任务处理的第一条事件会整条回成泰文——偶发、只在兜底路径上，与「只遇到一次」的现象相符。
- 修：`lane.run` 开头按站点语言（Frappe 原来给 Guest 的那个）`language.settle` 并标「已定」，各产品入口再按本人设，处理入口不设语言的路径照旧是站点语言（code-review）；导出任务（`exports.service`）设发起时页面语言也改走 `language.settle`。代录交识别（`assistant.files.start_sent`）任务用户就是本人，不改。
- 测试：`test_line_lane.test_the_first_event_in_a_background_run_keeps_the_users_language`（照 Frappe `_()` 的行为模拟，去掉修复即红）。

## 真机（交窗口 5 接手）
- #7：道的后台兜底路径真机不好触发（要请求线程满或扫描补投），只做离线；顺带确认中文手机 LINE 发凭证后回复是中文。

## 真机记录（12-04 窗口 5 接手 3，被测 77b0ef47f；testerp / testcowork 挂拼车实时源码，三星 LINE 语言中文，ERP、Cowork 测试官方号）

限制：三星只有三星输入法，adb 打不出泰文 / 中文，「打 เมนู」与「答题中打 เมนู」没测到；菜单改用富菜单点出，乱发、连发用英文和数字。

| # | 入口 | 结果 |
|---|---|---|
| 1 | erp.line.chat：富菜单「使用手册」→ 选项中文；连发 4 条英文 / 数字 → 菜单卡与第一条回复都是中文，序号 1/2/3/4/6 与富菜单一致 | 通过 |
| 2 | erp.line.collection：收款录入 → 公司 → 客户 001「没有未收清的发票」→ 5001 → 选 IV0000036 → 现金 53.50 → 保存「成功 · RE0000002」，每步中文；旧卡「编辑」网页提示失效，中文 | 通过 |
| 3 | erp.line.item-questions：采购上传识别 → 新物料题 → 逐项选择 → 选已有物料 → PN000「匹配结果过多」→ PN00055 更新复核卡，全中文；取消「已取消」 | 通过 |
| 4 | erp.line.precheck-questions：一次 3 张 → 复核卡 / 物料题 / 排队中；答题中再发 → 排队中；取消一张自动接下一张的题，全中文；没留单 | 通过 |
| 5 | erp.line.stocktake：富菜单「盘点」打开 LIFF，已登录，列表中文；扫码没测到 | 部分通过 |
| 6 | cowork.line.chat：连发 4 条 → 菜单卡与第一条回复中文 | 通过 |
| 7 | cowork.line.item-questions：发新物料票，Cowork 没出物料题、直接出「复核单据 · 进项」卡，卡上全中文 | 没触发（语言中文） |
| 8 | cowork.line.precheck-questions：一次 3 张直接回 3 张复核卡（没出题、没排队中），全中文；逐张取消中文 | 部分（语言中文） |
| 9、10 | DMS | 通过：使用手册、库存停放报表（见产品地图真机记录） |
| — | 导出 | 没测到：只改为走共用 `language.settle`，由单测守住；部署后线上走查补 |

## 产品地图真机记录（被测 77b0ef47f 与本分支 LINE 改动内容相同）

真机记录 | erp.line.menu.manual | 2026-12-04 | 77b0ef47f | 三星 SM-A146P（LINE 中文）+ testerp / testcowork 实时源码 | 通过 | 富菜单「使用手册」→ 选项中文（上表 1）
真机记录 | erp.line.postback.erp_item | 2026-12-04 | 77b0ef47f | 三星 SM-A146P（LINE 中文）+ testerp / testcowork 实时源码 | 通过 | 新物料题 → 逐项选择 → 选已有物料 → 更新复核卡全中文；取消回「已取消」（上表 3）
真机记录 | erp.line.postback.precheck | 2026-12-04 | 77b0ef47f | 三星 SM-A146P（LINE 中文）+ testerp / testcowork 实时源码 | 通过 | 一次 3 张 → 物料题 / 排队中；答题中再发 → 排队中；取消一张接下一张的题，全中文（上表 4）
真机记录 | erp.line.postback.erp_save | 2026-12-04 | b6bec5841 | 三星 SM-A146P（LINE 中文）+ ERP-TEST 官方号 + testerp 实时源码 | 通过 | 发 R6LN-1204-E1 → 采购录入 → 上传识别 → 公司 11 มานะชัยบริการ → 按票面识别 → 已付款 → 现金 → 新物料「全部只记账」→ 科目 52-07-00-00 → 复核卡全中文 → 点「保存」→ 回「成功 · HP691204-005」；PUR-2026-232834 状态为 written（70EXP\TEST）
真机记录 | erp.line.postback.erp_cancel | 2026-12-04 | b6bec5841 | 三星 SM-A146P（LINE 中文）+ ERP-TEST 官方号 + testerp 实时源码 | 通过 | 发 R6LN-1204-E2 → 新物料「全部只记账」→ 复核卡全中文 → 点卡片最下面「取消」→ 回「已取消」；收单 LI-232835 为 cancelled，没建采购单
真机记录 | cowork.line.postback.cowork_cancel | 2026-12-04 | 77b0ef47f | 三星 SM-A146P（LINE 中文）+ testerp / testcowork 实时源码 | 通过 | 一次 3 张复核卡逐张取消，回复中文（上表 8）
真机记录 | cowork.line.postback.cowork_save | 2026-12-04 | b6bec5841 | 三星 SM-A146P（LINE 中文）+ Cowork-test 官方号 + testcowork 实时源码 | 通过 | 同一张 R6LN-1204-C2 复核卡点「保存」→ 回「成功 · HP691204-006」（70EXP\TEST）
真机记录 | cowork.line.postback.precheck | 2026-12-04 | b6bec5841 | 三星 SM-A146P（LINE 中文）+ Cowork-test 官方号 + testcowork 实时源码 | 通过 | 富菜单「采购销售录入」→ 选 Express → 公司 2（70EXP · 9 มานะชัยบริการ）→ 进项 → 发 R6LN-1204-C2（新卖方，税号 0105566012346）→ 题 1「科目」（中文，带单号 · 对方）选 วัสดุสิ้นเปลือง → 题 2「付款方式」（中文）选现金 → 出「复核单据 · 进项」卡，全中文
真机记录 | dms.line.menu.manual | 2026-12-04 | b6bec5841 | 三星 SM-A146P（LINE 中文）+ testdms 实时源码 | 通过 | 菜单卡「6 使用手册」→ 22:15 回中文「选择一个主题播放教程视频」+ 三个中文快捷按钮 → 点「1 首次设置」打开 YouTube 教程
真机记录 | dms.line.stock-report | 2026-12-04 | b6bec5841 | 三星 SM-A146P（LINE 中文）+ testdms 实时源码 | 通过 | 菜单卡「5 报表查询」→ 中文「请选择报表」→ 1 库存停放报表 → 中文「请选择范围」→ 全部 → 22:17 回中文「没有可显示的车辆。」；worker 日志 query.stock_flow.run 走后台 Job OK，后台通道回复也是中文（副本无在库车辆，有数据时的报表格式没测到）

## 共用件连带回归（12-04 CC 修复收尾，`python3 scripts/check-impact.py`：line 18 个入口、exports 5 个入口）

| 入口 | 结果 |
|---|---|
| erp / cowork / dms.line.webhook-sim（auto） | 由 Flows 跑，结果以本分支 Flows 为准 |
| erp.line.chat、erp.line.collection、erp.line.item-questions、erp.line.precheck-questions、cowork.line.chat | 通过（上表 1–4、6） |
| erp.line.stocktake | 部分通过（上表 5，扫码没测到：本改动只动语言） |
| cowork.line.item-questions、cowork.line.precheck-questions | 没触发 / 部分（上表 7、8），语言中文 |
| dms.line.chat、dms.line.scheduled、dms.roster.line-oa | 菜单使用手册与库存报表两格真机通过（见上，后台通道回复中文）；其余没逐项点：改动只在 `lane.run` 开头定站点语言 |
| erp.line.stocktake.liff-camera、cowork.line.stocktake.liff-camera、shared.desk.liff-boot | 没测到：不经 LINE 道的语言路径，本改动不碰相机与 LIFF |
| control.line.channel、erp.collection.server（offline） | 离线用例随闸门跑 |
| erp.exports、shared.exports、cowork.exports、control.topup-proof | 没测到：导出只改为走共用 `language.settle`（同一函数 ERP / Cowork LINE 已过），部署后线上走查补 |

旁记：ERP 收款旧卡上点「取消」静默无回复——按 0fcd47e56 设计「取消只认最新那条消息」，有意，不改。

## 同类核对：所有排后台任务的入口（12-04 按类根治）

病根：锁定版 Frappe 16.33.0 后台任务里第一次 `_()` 按排任务的用户重设语言（`frappe/utils/translations.py:19-21`）。改法：pearnly_core 注册 `before_job` 钩子 `execution.language.before_job`（Frappe `background_jobs.py:269` 在 set_user 之后、执行任务之前调用，三产品站点都装 pearnly_core），任务一开始就按排任务的用户定下语言并标「已定」——结果与 Frappe 懒定相同，之后产品设的语言（直接赋值或 settle）都不再被冲掉。单测 `pearnly_core.execution.test_job_language.EveryJob`（直接赋值也保住、不设语言的任务照旧是排任务用户的语言、钩子已注册）。

下表是全部排后台任务的代码位置（`frappe.enqueue` / `enqueue_doc` / 队列 `.enqueue`），一律经钩子覆盖；带 * 的另有原先的入口 settle（保留、无害）。

| 文件 | 覆盖方式 |
|---|---|
| `pearnly_core/pearnly_core/account/line_login.py` | before_job 钩子 |
| `pearnly_core/pearnly_core/ai_usage/ledger.py` | before_job 钩子 |
| `pearnly_core/pearnly_core/assistant/engine.py` | before_job 钩子 |
| `pearnly_core/pearnly_core/assistant/files.py` | before_job 钩子 |
| `pearnly_core/pearnly_core/assistant/guide/composer.py` * | before_job 钩子 |
| `pearnly_core/pearnly_core/assistant/notices.py` | before_job 钩子 |
| `pearnly_core/pearnly_core/assistant/titles.py` | before_job 钩子 |
| `pearnly_core/pearnly_core/assistant/waits.py` | before_job 钩子 |
| `pearnly_core/pearnly_core/assistant/webhook.py` | before_job 钩子 |
| `pearnly_core/pearnly_core/execution/work.py` * | before_job 钩子 |
| `pearnly_core/pearnly_core/exports/service.py` * | before_job 钩子 |
| `pearnly_core/pearnly_core/express_operator/tasks.py` | before_job 钩子 |
| `pearnly_core/pearnly_core/line_lane/lane.py` * | before_job 钩子 |
| `pearnly_core/pearnly_core/line_ui/receipt.py` * | before_job 钩子 |
| `pearnly_core/pearnly_core/originals/registered.py` | before_job 钩子 |
| `pearnly_core/pearnly_core/transaction/queue.py` | before_job 钩子 |
| `pearnly_cowork/pearnly_cowork/connections/mrerp_collector.py` | before_job 钩子 |
| `pearnly_cowork/pearnly_cowork/files/service.py` | before_job 钩子 |
| `pearnly_cowork/pearnly_cowork/folder_intake/events.py` | before_job 钩子 |
| `pearnly_cowork/pearnly_cowork/folder_intake/pump.py` * | before_job 钩子 |
| `pearnly_cowork/pearnly_cowork/line/ask.py` | before_job 钩子 |
| `pearnly_cowork/pearnly_cowork/line/intake.py` * | before_job 钩子 |
| `pearnly_cowork/pearnly_cowork/line/menu.py` | before_job 钩子 |
| `pearnly_cowork/pearnly_cowork/push/mrerp/runner.py` | before_job 钩子 |
| `pearnly_cowork/pearnly_cowork/recon_center/jobs.py` * | before_job 钩子 |
| `pearnly_cowork/pearnly_cowork/recon_center/presets.py` | before_job 钩子 |
| `pearnly_cowork/pearnly_cowork/recon_center/view_store.py` | before_job 钩子 |
| `pearnly_dms/pearnly_dms/adapter/live_sync.py` | before_job 钩子 |
| `pearnly_dms/pearnly_dms/adapter/nightly_refresh.py` | before_job 钩子 |
| `pearnly_dms/pearnly_dms/booking/conversation/review_fix.py` | before_job 钩子 |
| `pearnly_dms/pearnly_dms/booking/delivery.py` | before_job 钩子 |
| `pearnly_dms/pearnly_dms/booking/recovery.py` | before_job 钩子 |
| `pearnly_dms/pearnly_dms/connections/background.py` * | before_job 钩子 |
| `pearnly_dms/pearnly_dms/connections/snapshots.py` | before_job 钩子 |
| `pearnly_dms/pearnly_dms/intake/flow.py` | before_job 钩子 |
| `pearnly_dms/pearnly_dms/line/out.py` | before_job 钩子 |
| `pearnly_dms/pearnly_dms/menu/rich_menu.py` | before_job 钩子 |
| `pearnly_dms/pearnly_dms/query/stock_flow.py` | before_job 钩子 |
| `pearnly_dms/pearnly_dms/snapshots/manual.py` | before_job 钩子 |
| `pearnly_erp_portal/pearnly_erp_portal/collection/mrerp.py` | before_job 钩子 |
| `pearnly_erp_portal/pearnly_erp_portal/collection/push.py` | before_job 钩子 |
| `pearnly_erp_portal/pearnly_erp_portal/express/companies.py` | before_job 钩子 |
| `pearnly_erp_portal/pearnly_erp_portal/express/masters.py` | before_job 钩子 |
| `pearnly_erp_portal/pearnly_erp_portal/express/push.py` | before_job 钩子 |
| `pearnly_erp_portal/pearnly_erp_portal/integrations/line_collection.py` * | before_job 钩子 |
| `pearnly_erp_portal/pearnly_erp_portal/integrations/line_menu.py` | before_job 钩子 |
| `pearnly_erp_portal/pearnly_erp_portal/integrations/line_questions.py` | before_job 钩子 |
| `pearnly_erp_portal/pearnly_erp_portal/mrerp/masters.py` | before_job 钩子 |
| `pearnly_erp_portal/pearnly_erp_portal/mrerp/push.py` | before_job 钩子 |
| `pearnly_erp_portal/pearnly_erp_portal/recognition/background.py` * | before_job 钩子 |

被排任务里设语言的入口（line_lane、exports、Cowork 收单、对账、DMS 后台、ERP 识别、work.job_language 等）原先各自 settle，照留。以前漏掉的（ERP express/push、collection/push、mrerp push、Cowork MR.ERP runner、line_ui receipt、line_ask / Cowork ask、DMS line out / text_router 等）现在都经钩子免疫。
定时任务（各 hooks 的 scheduler_events）同样经 Frappe execute_job，一并覆盖。
