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
