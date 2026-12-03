# Claude 识别：小票 / 油票印了买方照读（问题 C，2026-12-03）

基线 a934767b2（= 线上 release-20261202-1255）。主会话 12-03 排期，窗口 4；评测费用户批约 30 美元、到 35 停。

## 现象与根因

热敏油票（PTG「ใบเสร็จรับเงิน/ใบกำกับภาษี」，底部印买方公司名、税号、地址、车牌）识别后买方为空，
`tax_documents/claude_kinds.py:17-18` 判油票要双方税号才算完整税票 → 降成简易税票 → 不抵进项（Cowork 问一次，ERP 直接清零，见 2-7 评估）。

模型其实读到了买方：原始读法里把它写进 `notes`，当成「加油站经营者（station operator）」。旧提示词只有一句 `buyer_* = customer it is addressed to`，
并把油票与 ABB 并列，模型容易当成「小票无买方」。后处理不清买方（只读调查结论见共享笔记 `cc-guided-step-order/C-buyer.md`）。

## 改动（一次一个变量：只改买方读法）

- `apps/pearnly_core/pearnly_core/claude_ocr/spec.py`：「Shop, fuel」段加一条 Buyer on slips —— 卖方是票头开票方；POS 小票、ABB、油票上
  另印的、带自己税号的公司或个人（ชื่อผู้ซื้อ / ลูกค้า / Customer / Sold to / เลขประจำตัวผู้เสียภาษีผู้ซื้อ，常在底部带地址或车牌）就是买方，
  照印的读进 buyer_name / buyer_tax / buyer_branch，字淡也照读，不挪进 notes；没印才空。「一页多张」段加上每张都读买方。
- 不把本公司税号写进提示词，不按本公司补买方。
- `tests/test_claude_ocr_rules.py`：提示词守护短语加 `Buyer on slips`。
- `scripts/claude-ocr/gate.py`（评测脚本）：`_recording_read` 补 `on_pages`；gate 容器缺 werkzeug 时给两个空名字；
  ERP 那半改成按线程交回本次读法 —— 原来临时换掉共用模块的 `client.read`，werkzeug 修好、ERP 那半真跑起来后，并发时两路交叉换回会把它
  永久卡成某一份的结果（Express 组回放 246 份串成同一张海关单），已修并复核：各组输出无 0 秒串结果行。

第一版写法（提到 station operator）在油票小样本上更差（买方 9/28），已弃用；现行是第二版。

## 闸门结果（甲骨文 gate，6QAA 直连）

| 项 | 旧提示词 | 新提示词 |
|---|---|---|
| 用户油票原件 3 份（1 张 / 3 张拼页 / 12-03 那份）× 4 遍，买方读到 | 15/28 | **28/28**（单号全对） |
| 回放基准 | `runs-prod/replay-lp`（10-27 + 11-03） | `runs-prod/replay-c1203`（12-03 全量重录 567 份，之后升级策略回放用这份） |
| Express 组 250 份（对 Express 账逐格） | 1/1011 格错 | 1/1025 格错 |
| 热敏组 86 张（对 MR.ERP 登记簿） | 1/238 格错，真票被拒 0 | 1/238 格错，真票被拒 0 |
| 金标 215 份（单次采样） | 读错 30、多填 40、漏票 3、整份错 3 | 读错 36、多填 47、漏票 6、整份错 4 |
| 金标「原来对、改后错」34 格 / 「原来错、改后对」17 格所在 28 份，新旧各 3 遍（生产读法） | 平均错格合计 62.3 | **61.3** |
| 升级率 / 每页成本（回放 552 份） | 13.6% / $0.00594 | 13.2% / $0.00578 |
| Haiku 首读耗时 p50 / p90（基准记录） | 8.58 / 13.92 s | 8.72 / 13.46 s |
| 回放压测 30 份 × 15 路 × 2 轮 | — | 失败 0、无串结果、与单线程回放逐格一致 |

逐份对照说明（金标单次采样的差异大部分是采样噪声）：
- 6701664（一页 8 张：1 张 PTG 油票 + 7 张过路费）：新版 3 遍都读对油票买方；其中 1 遍 Haiku 首读漏了 3 张小过路费票、因此没触发升级
  （旧基准同样漏过 3 张），错格 [0, 25, 14] vs 旧 [3, 5, 5]。多票页漏小票是已有波动，不是买方规则造成的错读，列为已知问题。
- 6801148（卖方抬头被纸挡住）：卖方税号填成买方的，新 3/3、旧 2/3 —— 旧问题。
- 6901191（海关收据）：回放里新版一次把进口商税号放进卖方；新旧各 3 遍都读对 —— 单次采样。
- 6700888（4 页电话费）：新版 2/3 遍读出两期账单（旧版只读一期），与买方无关。

## 共用件连带（`check-impact.py`：命中 `ocr`）

| 入口 | 结果 |
|---|---|
| `shared.ocr.pipeline` | 读法层通过（上表）；部署后三产品付费各传一张 **没测到**（要先部署甲骨文 claude-ocr，由主会话排） |
| `cowork.ocr`、`erp.ocr` | 闸门里 Cowork / ERP 正式代码出的结果（`*-c2-cowork.jsonl` / `-erp.jsonl`）；真实站点上传 **没测到**（同上） |
| `dms.ocr.id-card` | 不经过：身份证读法用 `ID_CARD_SYSTEM`，没改 |
| `shared.originals.download`、`erp.stock-count.upload`、`erp.stock-in.attach`、`erp.stock-out.attach`、`erp.cc.troubleshooting`、`cc.assistant`、`cc.operator.page`、`cc.desktop.requests`、`cowork.line.chat`、`erp.collection.server` | 不经过读法文字：只改提示词，原件存取、附件、对话、收款代码未动 |

## 费用

台账 `~/pearnly-devtools/test-window/round12/ocr-spend.md`：窗口 4 合计约 25.6 美元（基准全量重录 20.68 + 补录 1.14 + 逐份对照 3.37 + 小样本与排查 0.4）。

## 上线步骤（合入 main 后由主会话排；不在生产上试）

1. 生产部署（随批次）。
2. 甲骨文 claude-ocr 另用 `bash scripts/claude-ocr/deploy.sh`（从 main；先给现有镜像打备份标签）—— 平时生产识别走它，只换生产镜像不生效。
3. 部署后 testcowork / testerp 各传一张印买方的油票，确认买方与票种（完整税票）。

## 未做 / 交出

- 2-7（ERP 识别清零 VAT、无「抵 / 不抵」）只写评估：共享笔记 `2-7-ERP识别清零VAT-评估.md`，交主会话定。
- E（按 Express 历史推荐抵扣）等用户定，未做。
