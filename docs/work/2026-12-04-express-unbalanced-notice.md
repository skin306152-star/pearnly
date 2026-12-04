# Express 他人凭证分录缺失 / 借贷不平告诉人（2026-12-04，窗口4）

分支 `pearnly/express-unbalanced-notice`，基线 `origin/main` 4571abf31。

## 背景

照写实测：CC 写单的同时有人在 Express 里存单，Express 抢 GLJNLIT 表头锁被拒会跳过一行分录，那张单借贷不平。
CC 桌面版每写一张单，核对写入时段内 GLJNLIT 尾部别人的凭证借贷，不平的随回执 `notes.express_unbalanced`
（`["凭证号: Dr x Cr y", …]`，最多 40 条；进货 / 销货 / 库存 / 退货 / 收款都带，接口由 A 层定）。
服务端原来只留 `pos_vouchers`，这一项被丢掉，ERP / Cowork 都看不到。

12-04 扩（主会话）：照写实测证实 Express 抢不到 GLJNLIT 索引锁或表头锁时会静默丢掉整张单的分录（GLJNL 有凭证头、
GLJNLIT 一行没有，借贷都是 0，会被当成「平」，HS0000065 / 066）。A 层接手 2 补报这一类；接口已发给它：
`notes.express_no_lines = ["凭证号", …]`（可带「: 说明」），或放进 `express_unbalanced` 写成 `"凭证号: no lines"`，服务端两种都认。
两类合并去重，展示同一句。
A 层接手 3 定稿（集成头 093b7a2ce）：`notes.express_no_lines` 条目两种——`凭证号: no lines`（别人新加的凭证头没有分录）、`凭证号: no head`（别人新加的分录找不到凭证头，HS0000075 型）；先前的 no voucher / no vat 因真账套误报已删。服务端不按冒号后的字样判断，原文保留，取冒号前凭证号去重，同一句。

## 改动

- 共用层
  - `express_rules/push/common.py`：净化回执留下 `express_unbalanced`（与集成分支 8798ceb36 同一段）与 `express_no_lines`；
    `unbalanced_vouchers(meta)` 取两类凭证号合并（净化后的顶层或原样回执的 `notes` 都认，冒号前、去重保序）。
  - `assistant/direct_push.py`：`unbalanced_note(numbers)` 拼成一句（四语词条在 `pearnly_core/i18n/messages.tsv`），
    `GUIDANCE_UNBALANCED` 让模型照原句说。
  - `cc_desktop/jobs.view` 带 `unbalanced`（凭证号）；`assistant/push_followup.tell` 写进去了时另起一行带上。
- ERP
  - 网页：`express/desktop.job_changed` 写成了且有不平的，在来源单据时间线记一句原生评论（同一句只记一次）；收款弹窗多一行「备注」。
  - CC 对话回执 `cc_tools._outcome`、引导卡结果（单据 / 收款 / 库存四单）、收款工具、LINE 单据卡片结果与收款结果、对话补一句。
- Cowork
  - `push/unbalanced.py`：推送记录回执 → 那一句；录入列表 / 详情钩子给推送成功的票补 `push_unbalanced`，复核页黄条显示。
  - CC：`written.express_unbalanced`（推送结果、单据详情、列表都经 `_entered`），推送工具结果另带 `express_unbalanced`；
    引导卡结果行、LINE「保存」回执、对话补一句。

文案（新增 1 条，`check-copy --report`）：Express 单 {0} 分录缺失或借贷不平，请在 Express 打开该单重新保存。

## 验证

- 离线：`tests/test_express_unbalanced_notice.py`（净化、取号、句子、ERP 时间线只记一次、写账件取句、Cowork 记录取句与标记、各入口接线）；
  受影响的 test_companion_contract、test_assistant、test_cowork_assistant_tools、test_cowork_guide_documents、test_erp_stock_entry_guide、
  test_erp_express_direct、test_line_receipt、test_erp_collection_line 等照过。
- 真机：ERP LINE 卡片「บันทึก」/「ยกเลิก」被改到（结果消息多一行），等测试站让出后交窗口5 接手 3；可用 CC 测试包造一个不平回执。

## 限制

- 真机记录未齐前不进 main。
- 只说事实，不改那张单；凭证号即 CC 回执给的号。
