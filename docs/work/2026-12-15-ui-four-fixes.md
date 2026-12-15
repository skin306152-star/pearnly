# 界面四处小修（12-15）

来源：12-14 CC 1.12.27 实测与 12-15 文案待改清单，口径由主会话转用户定（12-15）。
分支 `pearnly/ui-four-fixes-1215`，基线 origin/main `f4b654fea`。

| # | 现象 | 改法（不新增词条） | 文件 |
|---|---|---|---|
| 1 | Cowork 录入页整批「提交」时「推送」遮罩逐张闪 | 遮罩整批只盖一层，只有真要弹窗（选择窗 / 等科目表的说明 / MR.ERP 菜单）前才撤，问完盖回；不用问的票不撤。遮罩文字不变 | `pearnly_cowork/public/desk/targets.js`（`express_choices_ready` / `mrerp_menu_ready` 加可选 `asking`）、`intake-upload.js`（`ask_unfrozen`） |
| 2 | CC 读回结果卡显示原因码 `account_busy` | 原因码换已有词条；`account_busy` 卡片状态算「等待」（不转圈），不算失败；翻不出的码不上卡 | `pearnly_cowork/assistant/guided/readback.py`（`_failed`）、`guide-review.tsx`（结果状态词加 `waiting` → 已有「等待」） |
| 3 | ERP 代录被拦补问「服务税口径」选项显示 `accrual accrual` | `express/api._options` 不再拿编码填名称（名称留空，各入口按类翻）；记住选择时的标签照旧记编码；同类：库存引导账套子题（子题不带类）用已有 `guide.option.<类>.<码>`；共用引导子题（`guide/run.py`）名称缺照旧填编码，只显示一次，不动；Cowork / ERP 网页「权责制」统一为「权责发生制」 | `pearnly_erp_portal/express/api.py`、`express/precheck.py`、`inventory/stock_guide.py`、两份 `messages.tsv` |
| 4 | 引导卡点「写入」后约 9 秒卡上没字 | 点「写入」/「允许」到回包前，卡脚出已有「录入中」+ 转圈；「确定」（填表 / 定完各步）不出 | `card-frame.tsx`（`FrameButton.pending`、`pendingText`）、`guide-review.tsx` |

## 第 2 处：读回失败码 → 已有词条

| 码（来源） | 卡上 |
|---|---|
| `account_busy`（CC 桌面版：账套被 Express 独占） | 等待 · 账套正在使用（`operator.report.reason.account_busy`） |
| `account_unreachable` / `account_unreadable` / `account_tables_missing`（CC 桌面版） | 失败 · 账套无法打开（`operator.report.reason.account_set_unavailable`） |
| `account_not_allowed`（CC 桌面版：账套不在允许的文件夹） | 失败 · 已有英文原句「None of your computers with CC Desktop can open this account set」（同电脑没来领那一行） |
| `cowork.readback.*`（读回服务自己的码，本身是词条键） | 失败 · 照词条 |
| `params_invalid` / `too_large` / `request_missing` / `expired` / `failed` 等翻不出的 | 只显示「失败」，不摆原码 |

## 改已有文案（用户 12-15 经主会话：「统一成「权责发生制」」）

| 来源·键 | 中文 旧 → 新 | English | ไทย | 日本語 |
|---|---|---|---|---|
| pearnly_cowork·cowork.choice.accrual | 权责制 → 权责发生制 | Accrual basis | เกณฑ์สิทธิ | 発生主義 |
| pearnly_erp_portal·express.option.accrual | 权责制 → 权责发生制 | Accrual basis | เกณฑ์สิทธิ | 発生主義 |

CC（`op.option.accrual`）与共用引导（`guide.option.service_vat.accrual`）本来就是「权责发生制」；ERP 网页那条同属一类，按「统一」一并改（已报主会话）。

## 验证记录

- 定向测试：`test_cowork_readback_guide`（+2：account_busy 算等待、电脑码换词条 / 不认识的不上卡）、`test_erp_blocked_question_remembered`（+1：固定选项名称留空）、
  `test_erp_stock_entry_guide`（+1：账套子题按类出字）、`test_cc_guide_card`（+2：service_vat 选项出「权责发生制 / 收付实现制」）、
  `test_cc_card_buttons`（+2：只有点了「写入」且在忙才出「录入中」）、`test_erp_write_precheck`、`test_erp_inventory_guide`、`test_erp_cc_chat_push`、
  `test_erp_express_direct`、`test_cc_guide_run_ui`、`test_cc_operator`、`test_assistant_ui` 全过；`tsc --noEmit` 过。
- 全闸门、候选离线、Flows、code-review：跑完补。
