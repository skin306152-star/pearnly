# 需求影响评估：Cowork 部门按批预选（网页 / CC / LINE）

> 状态：评估，待主会话审定。基线 `origin/main` c1aa854dd，分支 `pearnly/cowork-dept-preselect-939da9`。
> 依据：`~/pearnly-devtools/部门功能-讨论记录-1215.md`、`~/pearnly-devtools/dept-backfill-1215/部门使用统计.md`、同目录 `方案与测试机步骤.md`。

## 0. 需求原文与理解

- 原话（用户 12-15）：「有关于部门，cowork 那边，cc 出卡，网页端先出预选，line 这边也是先出预选，按批录入，这样能 100% 确保都对……只针对 cowork 的几个入口，不含 erp」「cowork 这边的部门按我们刚刚讨论的可以施工，erp 那边暂缓」「cowork 这边部门 line 这边还是做成每次都选吧，录入不是先选相关信息然后上传吗，选了后，不管上传几张，都按预选的这个录就行了」。
- 用户 12-15 补充（截图 testcowork「录入工作台 → 新建录入」对话框）：「cowork 部门预选放在这里，加个字段就好了，依赖来源于第三方 erp 嘛……这个套帐在 erp 有部门主档就给出来让用户选呗，没有就没有，没有也就是不记」。
- 起因：69SINCER 会计手录 IV 96% 填 SUTI，经我们写入的 92 + 27 张全空（规则把部门当「整份账套一个」，没人选过、单据簿也没默认 → 留空）。
- 理解：Cowork 推往 **Express** 的票，部门在「上传 / 开始之前」由人按批选定（网页新建录入弹窗、CC 开始前预选卡、LINE 发图前的选择），这一批所有票按它写；文件夹定时任务照旧用任务预设。必须有「不记部门」。
- 不在范围：ERP 的部门（主档、单据栏、同步、权限，用户定暂缓）；分店 / 客户档按批（在途「同税号多档每批必选」那条线）；69SINCER 52 张补部门（`dept-backfill` 窗口）；MR.ERP 去向（见 4.6，待定）。

## 1. 现状逐入口实证

| 入口 | 上传 / 开始前现在选什么 | 部门现在怎么来 |
|---|---|---|
| 网页「新建录入」 | 弹窗 `public/desk/intake-choices.js:24-61`：目标 ERP → 公司 → 年度（账套）→ 进项 / 销项 → （MR.ERP）付款方式。随每张原件交识别 `intake-upload.js:1137-1148` → `ocr/execution/service.py:52` 记在识别批次上（`target_connection / target_account_set / direction …`），识别完 `ocr/execution/workflow.py:277` `_copy_targets` 抄到每张票（`Cowork OCR History.push_connection / push_account_set`）| 不问。推送时 `express_rules/push/choices.py:293-301`：账套记忆 `department["*"]` 有且在部门主档里就用，否则不带 → CC 桌面版取单据簿默认（`companion dbf_writer.py:532`、`dbf_sales.py:605` `book.get("DEPCOD")`），簿上也没有就空 |
| LINE「ส่งเอกสารเข้า ERP」 | `line/flow.py:1-20`：快捷按钮依次 目标 → 账套（≤12 列序号，多了打字找）→ 进项 / 销项 →（MR.ERP）付款；存在本人 LINE 会话 `STATE=cowork_intake`，**30 分钟**（`flow.py:32`），每发一张 `ask.touch` 重新计时（`ask.py:320`），之后每张都按这组选择识别（`intake.py:28-41` 把 choices 带进后台任务）。**用户说的「先选相关信息然后上传」属实**；管的范围＝选完后到 30 分钟没动静或重新点菜单 | 同网页：不问，走同一条规则 |
| CC 引导卡（直写 / 代录） | 开始前预选卡 `pearnly_cowork/assistant/precheck_source.py:document()`：结果不明、录不录、方向、账套、入账方式、存货科目组、写账规则要人选的项；各张的项经 `write_precheck.contracts.merge` 合成一张卡（同类同归类键合一题） | 卡里不会出部门题：`resolve` 从不把 department 放进 `needed`。`guide.q.department` 只出现在 **CC 建 / 改文件夹定时任务** 的引导里（`assistant/guided/folder_task.py:708`，target 选了进项 / 销项后可选、非必答） |
| CC 对话 / 待处理里人点推送、网页复核页推送 | 无 | 同上规则；另外 CC 公司工具可记「部门规则」（`assistant/company_tools.py:461-475`，归类键 `*`，就是账套记忆那一条） |
| 文件夹定时任务 | 任务预设 `folder_intake/contracts.py:141-175`（`department` 在 `applicable` 的第一项，值核对在部门主档里） | 经钩子 `cowork_push_fixed_choices` → `folder_intake.push.fixed_for` 给 `fixed={"department": …}`，优先于账套记忆、不写进记忆（`push/application/service.py:445-455`） |
| 自动推送分档 | — | `push/express/automation.py:1047` 部门恒算 A |

**写入三张表（CC 桌面版 1.12.27）**：原生只记在 ARTRN.DEPCOD、ISVAT.DEPCOD、STCRD.DEPCOD（`方案与测试机步骤.md` 第 6 行，12-14 副本实查）。现在：ARTRN / APTRN 单头写了（`dbf_fields.audit_fields:114`）；STCRD 明细写了（`dbf_detail.py:274` → `dbf_schema.stcrd_*`）；**ISVAT 没写**（`dbf_sales.py:721-743` 销项、`dbf_writer.py:634` 进项，两处都没有 DEPCOD）——与原生不一致，本次补。GLJNLIT 只给「按部门的科目」带（`dbf_writer._gl_line:146`），原生销售分录不带，维持。
**代录**：配方 `express_operator/recipes/express-1.0.1.94.json` 四种单（RR / HP / IV / HS）表头标签第一格就是「แผนก」，但 `values` 只填 date / party / ref / vat_mode——代录从不填部门，Express 自己带单据簿默认。

## 2. 方案（同一份声明、同一个判定点，各入口只是呈现）

### 2.1 数据：部门作为「这一批的预选项」落在票上
- 识别批次加 `target_department`，票加 `push_department`（Data，值 = 部门码 / `__none__`＝不记部门 / 空＝这批没选）。和现有 `target_connection / target_account_set` 同一条路：入口交识别时带上 → `_copy_targets` 抄到每张票。不另建表、不进账套记忆。
- 判定点只有一个：推送服务的 `_fixed`。新增一个提供者（钩子 `cowork_push_fixed_choices` 再登记一项，`history` 域）：票上 `push_department` 有值、且这次推往的就是这张票的 `push_connection + push_account_set` → 给 `{"department": 值}`。文件夹任务预设走原来那个提供者；两者同时有时票上的（人这一批选的）优先。
- `choices.resolve`：`fixed` 里的部门照现在的核对（在部门主档里才用）；新增 `__none__` → `applied["department_none"]`，载荷带 `depcod_none: true`（不取单据簿默认、明确留空）。选的码这份账套主档里已没有（被删 / CC 改投到别的账套）→ 不静默换，出 `needed` 部门题（有人在场的入口问，无人在场的停在要人选）。
- 优先级：这批选的 > 文件夹任务预设 > 账套记忆 `*`（10-08 旧口径的存量）> 单据簿默认 > 空。存量的账套级 `*` 记忆**并存、不迁移**：只给没有批次部门的票（老票、改投、仅识别后再推）兜底；不再新写（CC 公司工具「部门规则」改为不提供，见 4）。不需要迁移补丁，新字段默认空，Frappe 原生 migrate 即可。

### 2.2 选项来源与初始值
- 选项 = 这份账套 CC 桌面版读回的部门主档（`reported_departments`）+ 第一项「不记部门」。账套还没读回 / 主档为空 → **这一格不出**（照旧规则，不卡上传）。
- 初始值三种方案比较（按 143 本统计）：

| 方案 | 不用部门的 72 本 | 整本 / 每类固定的 28 本 | 同类在变的 43 本 | 问题 |
|---|---|---|---|---|
| A 每批空着必须选 | 每批多一步 | 每批多一步 | 每批选一次 | 72 本白白多一步，回到 10-08 否掉的「每套账都要问」 |
| B 预填上次这份账套这个方向选的 | 第一次选后不多 | 同左 | 会带上一批的值，易错 | 就是「靠记忆」，用户这次明确不要 |
| **C 按这份账套这类单据的历史预填（建议）** | 预填「不记部门」 | 预填唯一那个（带对率 99.7%） | 不预填，必须选 | 需要 CC 桌面版报历史；历史没读到时不预填、可不选（=旧规则）|

- 建议 C，判法：近 12 个月会计手录（排除 PEARNLY 写的、作废的）这一方向的单（进项 RR+HP、销项 IV+HS），≥20 张时：填部门的不到 1 成 → 预填「不记部门」；填了的里同一个部门 ≥95% → 预填它；其他 → 不预填。不足 20 张 / 没读到 → 不预填、这一格可不选。
- 历史从哪来：CC 桌面版读主档时（`express_masters.collect`，已有 `warehouses` 的 `used` 先例）顺带数 ARTRN / APTRN 单头近 12 个月按 RECTYP 的 DEPCOD 次数（只交次数），随 `reported_departments` 报上来（`usage`），旧版不报 = 没读到。
- 「每次都选」怎么落在各入口：网页、CC 每批都看到这一格（预填的也显示、可改）；LINE 每批都出这一步按钮（推荐项排第一），**例外**：历史判为「基本不填」的账套 LINE 不出这一步、汇总行写「部门：不记」——否则 72 本每批多点一下（这条要主会话 / 用户定，见第 12 节第 1 题）。

### 2.3 各入口呈现与「一批」的边界

**同一份声明**：新增一个声明模块（Cowork 自有，`pearnly_cowork/intake/batch_fields.py`），写一次「按批预选的部门」这一格：什么时候出（目标是 Express、所选账套已读回且部门主档非空）、放在哪一项之后（`direction`）、选项怎么取（`reported_departments` → 代码 + 名称，第一项「不记部门」）、预填怎么算（2.2）、值怎么核对（码在主档里或 `__none__`）。网页经接口取它（`intake_batch_fields(connection, account_set_key, direction)`），LINE `flow._pending / _options` 直接调它，CC 卡 `precheck_source` 直接调它；三处不各写一份判断。文件夹定时任务的部门预设已经用同一份主档（`folder_task.department_options` → `folder_intake/rules._masters` → `reported_departments`），值进同一个判定点（`_fixed` → `resolve`），本次只把它的选项取法也改成调这个声明（多出「不记部门」那一项），判定点不变。

三处并排（字段顺序与规则相同）：

| 顺序 | 网页「新建录入」对话框 | CC 开始前预选卡 | LINE 发图前 |
|---|---|---|---|
| 1 | 目标卡片（MR.ERP / Express / 识别后导出 / 定时任务） | 本对话的连接（已定） | 目标按钮 |
| 2 | 年度、账套（+「重新读取」） | 本对话账套（已定；多份同期时出「账套」题） | 账套（≤12 列序号，多了打字找） |
| 3 | 进项 / 销项 | 方向（判不出时出题） | 进项 / 销项按钮 |
| 4 | **部门**（Express 且有部门主档才出；官方 Select 组合框可搜，代码 · 名称，首项「不记部门」；换账套 / 换方向 / 「重新读取」后刷新选项与预填） | **部门**（同左条件；进项、销项各一题；预填 = 推荐，要点了才算） | **部门**（同左条件；≤12 出按钮，多了打字找；首个按钮是推荐项，另有「不记部门」） |
| 5 | （MR.ERP）付款方式 | （MR.ERP 推前的菜单 / 默认值题，不变） | （MR.ERP）付款按钮 |
| 不出的情况 | MR.ERP、识别后导出、定时任务卡；账套没有部门主档或还没读回 | 同左 | 同左 |
| 一批 | 这次对话框交的全部原件 | 这一张卡覆盖的票 | 选完后发的全部图片，到会话过期（30 分钟没动静）或重新点菜单 |

- **网页**（用户 12-15 截图指定位置）：「录入工作台 → 新建录入」对话框，「进项 / 销项」之后加一格「部门」（`intake-choices.js` 的 `fields` 与 `STEP_FIELDS`，同 `direction` 的写法用字段自己的 `onchange`）。所选账套有部门主档就出、没有就不出（= 不记）；有主档也能选「不记部门」。选 / 换账套、换方向后这一格跟着刷新；「重新读取」（`catalog_reload`）后连同部门选项一起重取（账套选定时已有的 `prefetch_account` 让 CC 读这份账套主档，读到后刷新这一格）。识别后导出的票之后再推 Express，无批次部门，走兜底。
- **CC 开始前预选卡**：`precheck_source.document` 对推往 Express 的票各出一项 `{kind: department, subject: <方向>}`，`merge` 合成每个方向一题（进项、销项分别一题），HOW 档（预填 = 推荐，要点了才算；「基本不填」的放「已定」可展开改）。答案不进账套记忆，写到这一卡涉及的每张票的 `push_department`（`remember` 里单独一支，同 `document` 现 / 赊那支的做法）。一批 = 这一张卡覆盖的票。代录同一张卡。
- **LINE**：`flow._pending` 在 direction 之后加 `department` 步（Express 目标、这一格可出时）。部门 ≤12 个：快捷按钮（标签「码 名称」截到 20 字，「不记部门」+ 推荐项在前）；>12 个：沿用账套那一步的打字找（`account_search` 同一套 `typed_number` / 关键词）+「不记部门」「推荐」两个按钮。选好写进会话 payload，`intake.receive` 带给识别受理。一批 = 这次选完后发的所有图片，到会话过期（30 分钟没动静）或重新点菜单为止；过期后再发图照现有 O1 处理：文件先留着、从头选。`summary()` 加「部门」一段。
- **文件夹定时任务**：不改，照任务预设。
- **销售 / 采购分别选**：每批本来就先选了方向，一格对一个方向；CC 卡按方向各一题。

### 2.4 写入（CC 桌面版 1.12.28）
1. ISVAT 补 DEPCOD（进项 `dbf_writer.py:634`、销项 `dbf_sales.py:721`；栏存在才写，同现有 `columns` 判法），值同单头。
2. 载荷新键 `depcod_none`：真 → 单头 / ISVAT / STCRD 部门一律空，不取单据簿默认、不取本机配置默认。带这个键时载荷版本 +1（`payload_contract.py`），旧版诚实拒收；只带部门码不升版本。
3. 代录：配方四种单 `values` 加 `"แผนก": "department"`，引擎按标签填部门码（`__none__` = 清空这一格）；读回核对把单头 DEPCOD 纳入。要在测试机 69EXP\test 上实录确认 Express 部门格的输入行为（输码回车 / 弹查找框）后才改配方。
4. 主档读回加 `usage`（2.2）。
5. 读回核对（`write_verify.py` / `dbf_sales` 读回）把三张表的 DEPCOD 纳入：与载荷不一致即失败。
6. 契约测试 `tests/test_companion_contract.py` 补新键、新版本号。

本地 / 云端 Express 同一份 CC 桌面版写入代码，无差别。

## 3. 按类通用

- 一类：「Cowork 推往 Express 的票，上传 / 开始前按批定的写账口径」，已有成员：目标连接、账套、方向（同样抄在票上）。部门作为第四个，走同一条抄写路径。
- 同类核对：分店 / 客户档按批——在途「同税号多档每批必选」，时机不同（识别后按票问），不并入；仓（`location`）12-04 起按行问、不预选，维持；MR.ERP 的部门见 4.6。

## 4. 上下游与关系

1. **与 10-08 口径**：「部门不再问」被这次改掉——Cowork 三个有人在场的入口每批都出部门一格；10-08 的「单据簿默认 / 留空」只剩兜底（老票、改投、仅识别后推、CC 未读回主档）。写进 `choices.py` 部门一段的注释与记忆 `push-values-from-account-set`。
2. **自动推送**：部门维持 A；有批次部门的票按它，没有的按兜底。CC 公司工具的「部门规则」（账套级 `*`）不再提供新增（已有的照兜底用），免得和按批两套并存让人以为改了规则就生效。
3. **ERP**：共用 `choices.resolve` 只多认一个 `__none__`，ERP 不传 → 行为不变。`dbf_*` 改动 ERP 写入也走（ISVAT 补 DEPCOD 对 ERP 同样是对齐原生；ERP 没有部门来源时 DEPCOD 仍取单据簿默认，结果与单头一致）。
4. **载荷**：`depcod_none` 升版本；只写部门码不升（现有版本 2 已有 `depcod`）。
5. **在途分支交叠**（12-15 实查）：
   - `pearnly/ocr-party-void-1215`（第二车 + 同税号多档 + 识别第三车 + 作废章合并，178 提交）：动了 `choices.py`、`write_precheck/contracts|guide|line_ask|preselect`、`precheck_source.py`、`line/ask.py`、`ocr/execution/workflow.py|service.py`、`push/express/automation.py`——与本任务几乎全交叠。**应排在它之后**，它合入后变基再施工服务端部分。
   - `pearnly/auto-push-human-only-047a1d`：动 `push/application/service.py`、`folder_intake/push.py`，排在其后。
   - `car2-finish-1215` 已被上面合并分支包含（choices / contracts / preselect）。
   - 界面四处小修：没找到对应分支名，按主会话给的名字再核。
   - CC 桌面版：本任务改 `dbf_writer / dbf_sales / dbf_fields / express_masters / express_operator 配方`，近 3 天在途分支没有动这些；1.12.28 若已有别的车在排，并进同一版。
6. **MR.ERP**：有部门（导入 xlsx 单头「แผนก」，`mrerp/push/xlsx/schemas.py:51`；现取「账套默认值」`mrerp_default.dept`，在网页 / CC 推之前问一次、按账套记住）。任务书说 MR.ERP 不出这一格，但 MR.ERP 其实有部门且也是 Cowork 的去向——本批建议只做 Express，MR.ERP 维持现状，列进第 12 节由用户定。

## 5. 隔离与权限

- 部门选项只来自这张票所选连接 + 账套的主档（服务端按 `scope` 与连接归属取，不信前端传的码：推送时再核对在主档里）。
- 写到票上的 `push_department` 只在推往同一连接 + 账套时生效，改投别的账套不带过去，不串账套。

## 6. 入口

网页（桌面 / 窄屏同一弹窗）、LINE（快捷按钮 / 打字找）、CC 对话（直写、代录同一张卡）三处按 2.3；文件夹定时任务不变；相机不涉及。

## 7. 共用件与连带回归

`check-impact.py` 命中：express-rules（21 入口）、write-precheck（10 入口）、cc-dbf-write（9 入口）。重点实测：cowork.page.intake、cowork.express.push、cowork.line.chat / precheck-questions / card-result、cowork.cc-chat.push、cc.operator.start-card、cc.desktop.write、cc.desktop.operator、erp.cc.write（确认 ERP 不变）。新调用方（history 域的 fixed 提供者）补进 `scripts/impact/shared-parts.toml`。

## 8. 存储与成本

每张票多一个短字段；主档读回多两张单头表的计数扫描（只读、只交次数）。无外部调用、无固定月费。

## 9. 删除、作废、追溯

部门随票，票删即删。已写进 Express 的单作废不受影响（作废只标原单）。追溯：载荷 / 回执里有部门，推送记录可查。

## 10. 文案

新增（四语）：
| 键 | zh | en | th | ja |
|---|---|---|---|---|
| 格子 / 题目标签 | 沿用「部门」（`cowork.choice.department` / `guide.q.department`） | Department | แผนก | 部門 |
| `cowork.department.none` | 不记部门 | No department | ไม่ระบุแผนก | 部門なし |
| LINE 提问 `Choose the department` | 选择部门 | Choose the department | เลือกแผนก | 部門を選択 |
| LINE 打字提示 | 沿用账套那一步「打几个字找」同款，新键 `Type a few letters of the department name to find it` | — | พิมพ์ชื่อแผนกบางส่วนเพื่อค้นหา | 部門名の一部を入力して検索 |

改已有文案：无（CC 公司工具「部门规则」只是不再提供，不改字）。全部过 `check-copy.py`，交付附 `--report`。

## 11. 验收

- 离线：`resolve` 优先级（批次 > 任务预设 > 记忆 > 无）、`__none__`、码不在主档出题；`_fixed` 提供者只在同连接同账套生效；预填判法（不填 / 唯一 / 在变 / 不足 20 / 没读到）；LINE `_pending` 步序、≤12 与 >12；CC `merge` 按方向一题、答案写票不进记忆；companion：ISVAT DEPCOD、`depcod_none`、旧版拒收、读回核对含部门。
- 实验栈 Flows：cowork 新建录入弹窗、LINE 模拟 webhook、CC 卡片。
- 测试机（**动前问主会话**）：C 盘 T 账套 / 70EXP\TEST 直写一张进项、一张销项各选部门，一张选「不记部门」（单据簿设了默认的那本），读回 ARTRN / ISVAT / STCRD 三表 DEPCOD 与原生一致；代录同三张；Express 界面打开正常。
- 三星（**动前问主会话**）：testcowork LINE 选部门 → 连发两张 → 两张都带；30 分钟后再发 → 重新选。
- 网页：testcowork 新建录入选部门 → 推送 → 读回。

## 12. 待问（只列非问不可的）

| # | 问题 | 建议 | 不定的影响 |
|---|---|---|---|
| 1 | 初始值用哪种？LINE 上「基本不填部门」的账套出不出这一步？ | 方案 C；LINE 对这类账套不出这一步、汇总写「部门：不记」，其余每批都出 | 定 A：72 本每批多一步；LINE 全出：同样多一步 |
| 2 | MR.ERP 去向要不要也按批选部门 | 本批不做，维持「账套默认值问一次」 | 做：MR.ERP 也要按批，多一处呈现 |

## 13. 工作量与排期（机器耗时）

1. 服务端：字段与抄写、fixed 提供者、resolve、网页格、CC 卡、LINE 步、文案、测试 —— 约 4–5 小时。
2. CC 桌面版 1.12.28：ISVAT、`depcod_none`、主档 `usage`、读回核对、契约测试 —— 约 2 小时；代录配方要测试机实录 —— 约 1–2 小时（含等测试机）。
3. 闸门 + 候选离线 + 受影响 Flows + code-review —— 约 1.5 小时。
4. 测试机三表读回、三星 LINE —— 约 1 小时。
合计约 9–11 小时，排在 `ocr-party-void-1215` 合入之后。
**分步上线**：可以。服务端可先上（只发部门码；旧版 CC 桌面版照写 ARTRN / STCRD，ISVAT 缺部门、「不记部门」会被旧版诚实拒收并提示更新）；1.12.28 跟着发正式版补齐。也可等 1.12.28 一起，避免中间态。建议一起上（同一批部署 + 发版）。
