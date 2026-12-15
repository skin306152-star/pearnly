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
- 本机全闸门（`gate.sh`，f99ac26c5）exit 0（325 项；首轮只有 `i18n-build --check` 红：改术语表后没重建翻译包，已重建提交）；候选离线（生产镜像 b27e0159）LANE EXIT 0；
  文案闸门拦截 0（两条改动已登记）；公开扫描拦截 0。
- code-review（medium）：1 条真问题已修（`_options` 名称留空后，ERP 网页账套选项名称也空时显示空白 → 兜底显示编码，3caa39422）；
  1 条小问题不修（卡脚「录入中」：点了写入却没进忙时 pressed 不清；写入总经 `act` 同步置忙，碰不到）。
- 分支 CI（f99ac26c5）：Development checks、Candidate checks on the production image、Flows 全绿（Flows 第 4/11 份首轮在 GitHub 机器拉 ghcr 镜像超时、一个用例都没跑，单重跑那一份后通过）；没改 `companion/`，Companion checks 不触发。
- 真机：没测到（主会话 12-15 定不单独排，合入后随别的线上测试机时顺带看一眼）。

## 实测截图（12-15，本机无头 Chrome，f192bcfa4）

做法：
- ① 在本机自起的 Cowork 实验栈（生产镜像 b27e0159 + 本分支实时源码，项目名 `pearnly-ui4-cowork`，用完连卷删掉）开真录入页、真页面 JS，
  只把这一批票的读写接口（详情、目录、连接、仓库、`choices`、`save_choices`、`submit`）用浏览器拦截换成替身：5 张，第 3 张要问服务品口径，每张「准备 + 入队」约 0.9 秒。
- ②③④ 在 CC 标准组件展示页（`kit.html`，本分支真组件 + 替身引擎）上点：
  - ② 「确定」回包放慢 6 秒（展示页临时参数，用完还原、不提交）；
  - ③④ 喂的数据是实验栈里**真服务端函数**的中文输出：③ `readback._failed("account_busy")` → `{"status": "waiting", "wait": false, "reason_text": "账套正在使用"}`；
    ④ `write_precheck.guide._question` → `guide.documents._translate`，选项为「权责发生制 / 收付实现制」（同一函数喂改前的「名称 = 编码」得到 accrual / cash_basis）。

| # | 看什么 | 结果 | 图 |
|---|---|---|---|
| ① | 整批提交只盖一层「推送」遮罩，只在第 3 张弹题时撤，答完盖回 | 通过：5 张整批 `freeze` / `unfreeze` 各只调 2 次（开始盖 → 第 3 张弹题前撤 → 答完盖 → 结束撤）；改前每张一对，共 5 对。第 1、2、4、5 张期间遮罩一直在 | [提交前](2026-12-15-ui-four-fixes/1a-before.png) · [整批遮罩](2026-12-15-ui-four-fixes/1b-overlay-whole-batch.png) · [第 3 张弹题](2026-12-15-ui-four-fixes/1c-dialog-asks-card-3.png) · [答完盖回](2026-12-15-ui-four-fixes/1d-overlay-back-cards-4-5.png) |
| ② | 点「写入」/「允许」后回包前，卡脚出「录入中」+ 转圈；点「确定」不出 | 通过：写入、允许都出「录入中」+ 转圈；回读那类「确定」点下只灰按钮，不出 | [写入前](2026-12-15-ui-four-fixes/2a-write-before.png) · [写入](2026-12-15-ui-four-fixes/2b-write-pressed-entering.png) · [允许](2026-12-15-ui-four-fixes/2c-allow-pressed-entering.png) · [确定](2026-12-15-ui-four-fixes/2d-confirm-pressed-no-entering.png) |
| ③ | 读回结果卡 account_busy 显示「等待 · 账套正在使用」 | 通过：状态行「等待」、原因「账套正在使用」，不转圈、不露 account_busy | [图](2026-12-15-ui-four-fixes/3-readback-account-busy.png) |
| ④ | 代录补问「服务税口径」选项显示「权责发生制 / 收付实现制」 | 通过（12-14 真机露 accrual / cash_basis） | [图](2026-12-15-ui-four-fixes/4-operator-service-vat-options.png) |

① 的弹窗里，Cowork 服务品口径下拉也已是改后的「权责发生制」。
没测到（上线前必须补，并入合入后线上测试机顺带看）：
- 真 Express 连接下的整批提交（本次连接与推送是替身）；
- 真代录任务里被电脑拦下后的补问（本次是真服务端函数输出喂真组件，没走整条代录）；
- 真电脑报 account_busy 的读回（本次是真服务端函数输出喂真组件）。
