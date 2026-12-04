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
- 真机：ERP LINE 卡片「บันทึก」/「ยกเลิก」被改到（结果消息多一行），窗口5 接手 3 单独挂 testerp 测（测试机1 CC 1.12.27 D 测试包，三星 LINE ERP-TEST，中文）。
  没测到：ERP 单据时间线评论（不平记录是写成后补进回执的，`_note_unbalanced` 只在写成那一刻触发）、Cowork 复核黄条、CC 引导卡结果行——由离线单测覆盖。

## 真机记录

真机记录 | erp.line.postback.erp_save | 2026-12-04 | ba40eb090 | 三星 LINE ERP-TEST + 测试机1 CC | 通过 | ① 普通回执：W4SAV-1204-01 保存 →「成功 · HP691204-006」只有一行；② 不平回执：W4UNB-1204-01 写成 HP691204-007 后在写账件回执 meta_json 补 notes.express_unbalanced（模拟 CC 回执）→ 查看结果 → 两行：「成功 · HP691204-007」+「Express 单 JV0000099 分录缺失或借贷不平，请在 Express 打开该单重新保存。」
真机记录 | erp.line.postback.erp_cancel | 2026-12-04 | ba40eb090 | 三星 LINE ERP-TEST | 通过 | W4CAN-1204-01 出卡 → 取消回「已取消」→ 再点保存只回「已取消」，不提交

## 共用件连带回归：express-rules 21 个入口（`check-impact.py --part express-rules`）

本次对 express-rules 的改动只有两处：`common.sanitize_push_meta` 在回执带 `express_unbalanced` / `express_no_lines` 时多留这一项；
新增只读的 `common.unbalanced_vouchers`。回执不带这两项时净化结果逐字节不变（`tests/test_express_unbalanced_notice.py` 断言）。
写账本身（取号、写表、读回）没动。流程结果出自分支 Flows（f506a78b0，基 d9422a2b1，57 个流程全过）；真机出自上面的真机记录（ba40eb090）。

| 入口 | 结果 | 依据 / 原因 |
|---|---|---|
| erp.cc.write | 通过 | 真机：LINE 保存写进 69EXP\TEST（HP691204-006 普通回执、-007 带不平回执两行）；流程 erp.cc.guide.purchase / sales、erp.express.waiting-computer / send-concurrency / void-while-sending 通过 |
| erp.cc.stock-entry | 通过（到交出） | 流程 erp.cc.guide.stock-entries / stock-entry-actions 通过；写进 Express 没测到：实验栈没有真电脑，回执净化同一段已由单测覆盖 |
| erp.cc.pos-day | 没测到 | 只多留回执一项、不碰日汇总写法；要真机收银 + CC，留给集成真机 |
| erp.cc.pos-refund | 没测到 | 同上 |
| cowork.cc.channel | 没测到 | 推送回执经净化的那段有单测与 test_companion_contract；真推一张要测试机 CC，留给真机 |
| cowork.express.push | 通过（到交出） | 流程 cowork.intake.submit / actions / review、cowork.express.warehouse 通过；真写 Express + 不平回执的复核黄条、LINE 第二行没测到（同上，留给真机） |
| cowork.mrerp.push | 没测到 | MR.ERP 回执不带这两项，净化结果不变（单测） |
| cowork.companies | 没测到 | 不读推送回执，代码路径没变 |
| cowork.connections | 没测到 | 同上 |
| cowork.history | 通过 | 流程 cowork.intake.review / actions / bulk-kind 通过（列表 / 详情钩子多挂 push_unbalanced，回执不带时不加字段） |
| cowork.cc-chat.push | 通过 | 流程 cowork.cc.guide.purchase / sales / operator-* / reject、cowork.cc.approval-cards 通过 |
| cc.operator.page | 通过（离线） | 本机闸门离线检查通过 |
| cowork.cc.troubleshooting | 没测到 | 不读这两项；对话工具 golden 已重生成并比对 |
| cowork.line.item-questions | 没测到 | 只读识别与选择，不经回执；Cowork LINE 未上真机 |
| erp.trade.line-stock | 没测到 | 明细按行入库不读回执 |
| erp.cc.collection | 通过 | 离线 + 流程 erp.cc.guide.collection / collection.offset、erp.cc.typed-collection 通过 |
| erp.page.collections | 通过 | 流程 erp.page-lists、erp.web.collection、erp.collections.refused 通过（收款弹窗原因格） |
| erp.place.header | 没测到 | 仓库选择不读回执 |
| erp.mrerp.masters | 通过（离线） | 本机闸门离线检查通过 |
| cc.operator.start-card | 通过（离线） | 本机闸门离线检查通过 |
| erp.ocr | 通过 | 真机：三星 LINE ERP-TEST 上传识别 → 保存（W4SAV-1204-01 / W4UNB-1204-01） |

值得补真机的只有带不平回执的三处显示：Cowork 真推一张后复核页黄条与 LINE「保存」回执第二行；ERP 写成那一刻回执就带时单据时间线的评论。

## 限制

- 真机记录未齐前不进 main。
- 只说事实，不改那张单；凭证号即 CC 回执给的号。
