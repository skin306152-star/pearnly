# CC 补齐 ERP · P2：「单据」卡作废、打印 / 凭证（2026-11-30）

分支 `pearnly/cc-erp-documents-void-print`，基 origin/main 97736a807。评估：[单据与往来类](2026-11-30-cc-erp-parity-docs.md) P2；
主会话 11-30 定：① CC 里作废只对还没写进账本的采购 / 销售单开放，已写进的不列；③ 手工新建用空白票 + 复核卡加行。
附带的只评估小项：[已写进账本的单在网页作废 / 修改怎么收口](2026-11-30-written-doc-void-评估.md)。

## 做了什么

- 现有「单据」卡（`express/cc_guide_pending.py` 的 documents 声明 + `express/guide_pending.py`）加两个操作，直写与代录同一份：
  - **作废**：方向 → 单据（只列已提交、没接账本或账本状态还是「录入中」的单，判据同列表「Express 状态」格子 `express.contracts.ledger_word`；
    写成、失败、结果不明、有账本单号的都不列）→ 作废原因（必填，同网页确认框）→ 复核 → 允许卡（只有「允许」）→ 网页同一个
    `purchasing / sales.entry.cancel`（锁单、库存回冲、排队中的写账件撤掉）→ 结果卡「已作废」。确定时按同一判据再核一次，另外电脑已领走、
    正在写的件不作废（作废撤不回它，写成后就是「ERP 作废、账本还在」），都退回选单那一步。
  - **打印**：方向 → 单据（已提交或已作废）→ 打什么（销售：销售单；采购：收货单（入过库的才有）、代收据、预扣税凭证（已提交；预扣税有金额才有），
    同网页菜单的条件）→ 复核 → 确定 → PDF 放进对话。打印格式走框架原生 `printview.get_html_and_style`（网页打印同一个格式、读权限与
    `before_print`），样式内联后 `get_pdf`（同凭证、收发存报表的出 PDF 写法）；凭证走网页同一个 `purchasing.output.voucher`（同网页：挂到单据上）。
- 「修改」（采购作废重开）**挪到 P3**：它与手工新建要用同一块「不是识别来的收单记录 + 复核卡改票面」，放在一起做，免得做两套。
- 产品地图：采购 Cancel / Print / substitute_receipt / wht_cert、销售 Cancel / Print 补 `cc = ["erp_list_documents"]`（ERP 基线本分支 73 → 67；与 P1 合起来 → 49）。
- 总表 documents 行 ERP 格仍 ◐（差改票面，P3），依据里补作废、打印与两条流程。

## 新增文案（`check-copy.py --report`）

新增 3、改动 0、拦截 0：`guide.consent.documents.void`「要作废单据吗？」（四语），步骤标题 `guide.step.documents.reason`「作废原因」、
`guide.step.documents.kind`「打印」（沿用 trade.voidReason、Print 已有译文）。操作与打印种类全部用已有词条（trade.void、Print、Substitute Receipt、
Withholding Tax Certificate、trade.state.void）。

## 验证

| 层 | 内容 | 结果 |
|---|---|---|
| 离线 | `tests/test_erp_pending_guide.py` 新增 8 条：作废只列未写进账本的已提交单（没接账本、录入中列；已写进、结果不明、草稿、已作废不列）、原因必填与允许卡、转调 entry.cancel、确定前写进了账本不作废、电脑正在写不作废 / 还在排队照常作废、打印种类同网页菜单条件、凭证走 output.voucher、销售单打印格式 | 21 条通过 |
| 本地全闸门 | `gate.sh` | 首跑只有翻译包没重新生成一处，已修；后续改动涉及的检查逐项重跑通过 |
| 候选离线 | `cand-local.sh offline` | LANE EXIT 0（118 组，4d2a34bf9；之后只改 guide_pending 与其离线测试） |
| 页面流程 | 自己的栈 pearnly-party-lab，电脑 + 手机 | 首跑 14/18：打印在实验栈出 PDF 时取站点资源地址解析不到（改成内联样式出 PDF）、作废流程判据写错结果码（产品已作废，流程改判据）；修后在 82523fbcd 重启网页进程重跑 `erp.cc.guide.documents-void`、`-print`、`erp.cc.guide.documents` 6/6 通过；回归 `erp.cc.guide.documents-delete`、`erp.cc.guide.pending`、`erp.purchase.actions`、`erp.sales.actions` 首跑已通过（12/12） |
| 真机 | 不涉及：作废只动没写进账本的单（排队件由同一个 entry.cancel 撤），打印不写账本 | — |

共用件：`check-impact.py` 没有改到登记的共用件；新调用方登记 cc-desktop 的 not_entries（只读写账件状态）。

## code-review（medium）

| 发现 | 真问题 | 修了 | 耗时 |
|---|---|---|---|
| 2 | 2 | 2 | 约 10 分钟 |

修：电脑已领走正在写的单不在 CC 里作废；结果卡写对话里实际存下的文件名。

## 限制

- MR.ERP 公司：正在导入中的单作废时没法像 Express 写账件那样判「已领走」（MR.ERP 导入不经 CC 桌面版队列），照网页现状：导入写成后转人工（VOIDED_AFTER_WRITE）。
- 作废 / 打印清单不按状态在列表查询里筛（销售列表本身没有状态筛选，同网页），一页可能比 20 张少，「显示更多」照常翻。
