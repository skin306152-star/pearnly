# 需求影响评估：Cowork 部门按批预选（网页 / CC / LINE）

> 状态：主会话 12-15 已批方向（批复见第 14 节）；产品代码等「合并头已出」通知后从合并头起分支施工。基线 `origin/main` c1aa854dd，分支 `pearnly/cowork-dept-preselect-939da9`。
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

- 建议 C，判法：近 12 个月这份账套这一方向的有效单（会计在 Express 里录的与经我们写入的都算，作废的不算；主会话 12-15 定含我们写的）（进项 RR+HP、销项 IV+HS），≥20 张时：填部门的不到 1 成 → 预填「不记部门」；填了的里同一个部门 ≥95% → 预填它；其他 → 不预填。不足 20 张 / 没读到 → 不预填、这一格可不选。
- 历史从哪来：CC 桌面版读主档时（`express_masters.collect`，已有 `warehouses` 的 `used` 先例）顺带数 ARTRN / APTRN 单头近 12 个月按 RECTYP 的 DEPCOD 次数（只交次数），随 `reported_departments` 报上来（`usage`），旧版不报 = 没读到。
- 「每次都选」怎么落在各入口：网页、CC 每批都看到这一格（预填的也显示、可改）；LINE 每批都出这一步按钮（推荐项排第一），**例外**：历史判为「基本不填」的账套 LINE 不出这一步、汇总行写「部门：不记」——用户 12-15 已定，条件变了自动恢复，见第 20 节。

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

| # | 问题 | 结论 / 状态 |
|---|---|---|
| 1 | 初始值 | 主会话定：网页、CC 按历史预填（方案 C）。LINE：用户 12-15 定「基本不填」的账套可以不出这一步，但条件一变要自动重新出现——见第 20 节 |
| 2 | MR.ERP | 这批不动。后续项：MR.ERP 也有部门（主档从 MR.ERP 网页读回 `mrerp/masters.py:38`，导入表单头「แผนก」），现在是推送前按账套默认值问一次并记住（`mrerp_default.dept`）；若以后也要按批，走同一份声明加一个去向即可 |

## 13. 工作量与排期（机器耗时）

1. 服务端：字段与抄写、fixed 提供者、resolve、网页格、CC 卡、LINE 步、文案、测试 —— 约 4–5 小时。
2. CC 桌面版 1.12.28：ISVAT、`depcod_none`、主档 `usage`、读回核对、契约测试 —— 约 2 小时；代录配方要测试机实录 —— 约 1–2 小时（含等测试机）。
3. 闸门 + 候选离线 + 受影响 Flows + code-review —— 约 1.5 小时。
4. 测试机三表读回、三星 LINE —— 约 1 小时。
合计约 9–11 小时，排在 `ocr-party-void-1215` 合入之后。
**分步上线**：可以。服务端可先上（只发部门码；旧版 CC 桌面版照写 ARTRN / STCRD，ISVAT 缺部门、「不记部门」会被旧版诚实拒收并提示更新）；1.12.28 跟着发正式版补齐。也可等 1.12.28 一起，避免中间态。建议一起上（同一批部署 + 发版）。

## 14. 主会话批复（12-15）

① 初始值按第 12 节；② MR.ERP 不动（第 12 节）；③ ISVAT 补 DEPCOD 并入本任务（第 15 节存量影响）；④ 排在 `pearnly/ocr-party-void-1215` 合并头与自动推送整改合入之后，「界面四处小修」后开，留意 `intake-upload.js` 与引导卡前端相邻；⑤ 先做不抢文件的：用例、文案、CC 桌面版设计与契约测试草案、版本门槛方案（第 16–19 节）；代录部门格的原生实录由补部门窗口在测试机 1 上录，放 `~/pearnly-devtools/dept-backfill-1215/`，本任务直接用；⑥ 上线先后与旧版拒收（第 17 节）。

另：合并头 `ocr-party-void-1215` 也改了 CC 桌面版的 `express_masters.py`、`dbf_detail.py`、`express_operator/draft.py`——本任务的 CC 桌面版改动同样要从合并头起，不能先写。

## 15. ISVAT 部门存量影响

- 以前凡是带了部门写出去的单（不论部门来自载荷、CC 桌面版本机默认，还是单据簿默认 ISRUN.DEPCOD），单头 ARTRN / APTRN 与明细 STCRD 有部门，**税登记行 ISVAT 的部门是空的**。Cowork、ERP 两边都一样（同一套 `dbf_writer` / `dbf_sales`）。
- 影响：ภ.พ.30 税表不按部门，不影响报税；影响「按部门看的增值税报表」（Express 按部门过滤销项 / 进项税报告时，这些单落进「无部门」）。不影响分录、余额。
- 有多少张：服务端只看得到「载荷带了 depcod」的（下限），只读脚本 `~/pearnly-devtools/cowork-dept-1215/isvat_stock_query.py`（查 `Cowork Push Record` 成功且载荷带部门码，按连接 / 账套 / 部门 / 方向汇总，最后 rollback，不写）。取单据簿默认或本机默认写进去的服务端看不到，要在账套侧统计：ARTRN / APTRN `USERID=PEARNLY` 且 DEPCOD 非空、对应 ISVAT 行 DEPCOD 空的张数——可用补部门窗口在甲骨文回放语料上的同一套只读统计（`dept-backfill-1215/dept_stats_remote.py` 的做法）。
- 补不补存量：本任务只修新写入；存量补齐（只改 ISVAT.DEPCOD）若要做，用补部门窗口的 plan / apply / restore 同一套，另行授权。

## 16. CC 桌面版 1.12.28 设计（草案，从合并头起写）

| # | 改动 | 位置 | 说明 |
|---|---|---|---|
| D1 | ISVAT 写 DEPCOD | 进项 `dbf_writer.py` ISVAT append；销项 `dbf_sales.py` ISVAT append；退货 `dbf_refund.py` ISVAT 同类核对 | 值 = 这张单单头最终的部门（载荷 / 本机默认 / 单据簿默认之后的结果），账套 ISVAT 没有这一栏不写（同 `columns` 判法） |
| D2 | `depcod_none` | `worker.py` 组 `common` 处；`dbf_writer.py:532`、`dbf_sales.py:605/481` 的 `depcod or book.get("DEPCOD")` | 为真时三处一律空，不取单据簿默认、不取本机默认；GLJNLIT 部门同为空 |
| D3 | 载荷版本 | `payload_contract.py` 新增 `DEPARTMENT_NONE_PAYLOAD_VERSION = <合并头最大号 + 1>`（今天是 24） | 只在带 `depcod_none` 时服务端才盖这个版本；只带部门码不升 |
| D4 | 主档读回带部门用法 | `express_masters.collect`（合并头改过，起分支后再定位） | `departments` 每行加 `used: {"RR": n, "HP": n, "IV": n, "HS": n}`，另报 `department_usage: {"RR": {"": n, "SUTI": n}, …}`：近 12 个月、含我们写的（`USERID=PEARNLY`）、排除作废，只交次数；单头表读坏 / 超时就整份不报（同 `account_history.posting` 的不猜口径） |
| D5 | 读回核对 | `write_verify.py`、`dbf_sales` 读回 | ARTRN / APTRN、ISVAT、STCRD 三表 DEPCOD 与这张单定下的部门一致，不一致按现有读回失败处理 |
| D6 | 代录填部门格 | 配方 `express-1.0.1.94.json` 四种单 `values` 加 `"แผนก": "department"`；`express_operator/draft.py` 给值 | 输入方式按补部门窗口的原生实录（输码回车 / 查找框）；`__none__` = 清空这一格；读回核对含单头 DEPCOD |

契约测试草案（`tests/test_companion_contract.py` 与 companion 侧）：
1. 服务端带 `depcod_none` 的载荷 `payload_version` = D3 号，CC 桌面版 `SUPPORTED_PAYLOAD_VERSIONS` 含它；旧支持集（到 23）对它回 `ERR_PAYLOAD_VERSION`。
2. 只带 `depcod` 的载荷版本不变（2 起即可），旧版照写。
3. `depcod` 与 `depcod_none` 同时出现 → 服务端不出这种载荷（断言），CC 桌面版以 `depcod_none` 为准。
4. 主档读回 `department_usage` 形状：键只允许 RR / HP / IV / HS，值是非负整数，`""` 表示未填；缺这一键服务端当「没读到」。
5. companion 离线：D1 进项 / 销项 ISVAT 行 DEPCOD = 单头；D2 单据簿设了默认 + `depcod_none` → 三表都空；D5 改坏一表的 DEPCOD → 读回失败。

## 17. 上线先后与旧版 CC 桌面版

- 建议同一批：服务端部署 → 立即发 1.12.28 正式版（心跳自动更新）。
- 中间态（服务端已上、电脑还是旧版）：
  - 选了具体部门：载荷只带 `depcod`，旧版照写；ARTRN / STCRD 有部门、ISVAT 仍空（同今天），升级后新单补齐。
  - 选了「不记部门」：载荷带 `depcod_none` 并升版本，旧版诚实拒收 `ERR_PAYLOAD_VERSION`，用户看到现有词条「CC 桌面版版本过旧，请更新后重新提交」（`intake.error.ERR_PAYLOAD_VERSION`，四语已有）；更新后原按钮再交即可（重试闭环同现有）。
  - 网页 / CC / LINE 的预填：旧版不报 `department_usage` → 当作历史没读到，这一格不预填、可不选（=旧规则），不卡上传。
- 自动推送遇到旧版拒收同现有处理（停在失败，原因同上），不新增路径。

## 18. 文案清单（四语，新增；改已有：无）

| 键 | en | zh | th | ja | 用在 |
|---|---|---|---|---|---|
| （沿用）`cowork.choice.department` / `guide.q.department` | Department | 部门 | แผนก | 部門 | 网页格子标签、CC 题目、LINE 汇总行 |
| `cowork.department.none`（新） | No department | 不记部门 | ไม่ระบุแผนก | 部門なし | 三处的「不记」选项、LINE 汇总「部门：不记部门」 |
| `Choose the department`（新，LINE 问句） | Choose the department | 选择部门 | เลือกแผนก | 部門を選択 | LINE 部门步 |
| `Type a few letters of the department name to find it`（新） | 同左 | 输入部门名称的几个字查找 | พิมพ์ชื่อแผนกบางส่วนเพื่อค้นหา | 部門名の一部を入力して検索 | LINE 部门 >12 个时 |
| `No department matches “{0}”`（新） | 同左 | 没有与“{0}”匹配的部门 | ไม่พบแผนกที่ตรงกับ “{0}” | 「{0}」に一致する部門はありません | LINE 打字没找到 |
| （沿用）`intake.error.ERR_PAYLOAD_VERSION` | — | CC 桌面版版本过旧，请更新后重新提交 | — | — | 旧版拒收 |

推荐项沿用现有「推荐」标记（CC 卡 `recommended`、LINE 按钮同 `write_precheck.line_ask` 的推荐写法），不新造词。LINE 按钮标签「码 名称」截到 20 字。交付前 `check-copy.py` 过闸并附 `--report`。

## 19. 用例（施工后逐条实测，记「通过 / 不通过 / 没测到（原因）」）

| # | 入口 | 场景 | 期望 |
|---|---|---|---|
| 1 | 网页 | Express 账套有部门主档、历史基本不填 | 「进项 / 销项」后出「部门」，预填「不记部门」，推送后三表 DEPCOD 空，单据簿默认不带 |
| 2 | 网页 | 历史固定一个（如 IV 全 SUTI） | 预填 SUTI；推送后 ARTRN / ISVAT / STCRD 都是 SUTI |
| 3 | 网页 | 历史在变 | 不预填，「继续」不可点直到选定 |
| 4 | 网页 | 账套没有部门主档 / 还没读回 / 旧版不报用法 | 没有部门主档不出这一格；没读到用法时出格不预填、可不选；不卡上传 |
| 5 | 网页 | 换账套、换方向、点「重新读取」 | 选项与预填跟着变 |
| 6 | 网页 | MR.ERP、识别后导出、定时任务卡 | 不出这一格 |
| 7 | 网页 | 一批 5 张 | 5 张都带同一部门；关弹窗再开是新一批重选 |
| 8 | CC 直写 | 进项、销项各几张放进一张卡 | 进项、销项各一题；预填为推荐，要点了才算；答案只写这些票、不进账套记忆 |
| 9 | CC 代录 | 同 8，Express 界面录 | Express 表头「แผนก」填上所选部门；不记部门时清空；读回一致 |
| 10 | LINE | 部门 ≤12 | 进销项后出部门按钮（推荐在前、有「不记部门」），之后连发 3 张都按它录 |
| 11 | LINE | 部门 >12 | 打字找、选序号；打数字＝点序号 |
| 12 | LINE | 30 分钟没动静再发 | 从头选（文件先留着，选完按新选择识别） |
| 13 | LINE | 「基本不填」账套 | 不出部门步，汇总行写「部门：不记部门」，连发几张都不记部门（自动恢复的用例见第 20 节） |
| 14 | 文件夹定时任务 | 任务预设部门 / 预设「不记部门」 | 照预设写；选项与网页同一份 |
| 15 | 推送兜底 | 识别后导出的票改推 Express、老票、CC 改投到别的账套 | 不带批次部门；改投时批次部门不跟过去，码不在新账套主档就出题（无人入口停在要人选） |
| 16 | 自动推送 | 有批次部门的票 | 部门 A，按它写 |
| 17 | 旧版 CC 桌面版 | 选「不记部门」 | 拒收，显示「CC 桌面版版本过旧，请更新后重新提交」；更新后原按钮再交成功 |
| 18 | ERP | ERP 推一张 Express 单 | 行为不变；ISVAT 部门 = 单头部门（对齐原生） |
| 19 | 权限 / 隔离 | 前端伪造别的账套的部门码 | 服务端核对不在主档里，不写、出题 |
| 20 | 测试机读回 | 70EXP\TEST：进项、销项、带库存明细各一张，加一张「不记部门」（簿上设了默认） | 三表 DEPCOD 与原生一致；Express 打开正常；按部门的税报告能筛出 |

## 20. LINE 跳过部门步与自动恢复（用户 12-15）

用户原话：「LINE 上那个可以不出，但是你要考虑到一点，万一突然有一天这个套帐在 exp 主档那边加了部门呢，我们现在有数据即时同步，能不能一起同步过来，一起同步过来后以前不出，能不能自动出？」

**判定只在共用声明 `batch_fields` 一处**，回三种结论之一：`hidden`（不出这一格 / 题 / 步）、`shown`（出，带预填或不带）、`skipped_unused`（只有 LINE 会用：出不出由下面规则定）。网页、CC、LINE 只读结论，不各自判断；没有租户开关、没有人工开关。

1. **没有部门主档 → hidden**（三处一致）。主档从无到有：下一次读到主档后三处**自动出现**（网页那一格、CC 那道题、LINE 那一步），按历史预填。
2. **LINE 不出这一步**只在两个条件同时成立时：
   - 这份账套、这一方向的历史是「基本不填」（近 12 个月有效单 ≥20 张、填部门的不到 1 成；会计录的和我们写的都算）；
   - 部门主档自「第一次据此判为不出」以来没变过：用主档内容的指纹比（排好序的「代码 + 名称」做摘要）。第一次判为不出时把当时的指纹记在这份账套的选择记忆里（内部类 `department_baseline`，归类键 = 方向，不在 `KINDS` 里、不给人看，同 `detail` 先例）。
   - 任何一条变了就**自动恢复出这一步**（仍按历史预填）：主档新增 / 改名 / 删除部门 → 指纹不同；这类单开始出现填了部门的单（会计在 Express 里录的、或经网页 / CC 带部门写入的）→ 不再是「基本不填」。恢复后不会自己再藏回去（记下的指纹不自动更新），避免来回跳。
3. 网页、CC 不跳过：「基本不填」只是预填「不记部门」，这一格 / 这道题照出。
4. **LINE 跳过时**发图前的汇总行照写「部门：不记部门」（沿用「部门」+ 新增「不记部门」两个词条，不另造句）。用户想填部门，去网页「新建录入」或 CC 选——写进一屏摘要。

**同步多久一次（实查，不是即时）**：
- CC 桌面版每 30 分钟上报一次**电脑当前所选账套**的目录与主档（`companion worker._CATALOG_INTERVAL_S = 1800`）。
- 其他账套：网页 / LINE / CC 用到这份账套时，主档读过超过 30 分钟就在后台请电脑再读一次，这次先用读过的那份（`connections/account_masters.REREAD_AFTER = 30 分钟`；LINE 选定账套时 `flow._prefetch_account` 就会触发）。
- 所以 Express 里刚加的部门，最长约 30 分钟（加上电脑在线）后才进来；这段时间三处照旧看不到，属预期。
- 即时刷新：网页「重新读取」现在只重扫账套目录、**不重读这份账套的主档**——本次让它连同所选账套的主档一起强制重读（`ensure_account_masters` 加 `force`，同一时刻仍只排一个），读到后这一格刷新。**LINE 没有等价的即时刷新入口**：选账套那一步只按 30 分钟规则在后台补读，影响下一批；不新增 LINE 按钮。

**用例（补第 19 节）**

| # | 场景 | 期望 |
|---|---|---|
| 21 | LINE「基本不填」账套，连发两批 | 两批都不出部门步，汇总写「部门：不记部门」，写入三表部门空 |
| 22 | 同上，Express 里给这份账套新增一个部门，等主档同步（或在网页点「重新读取」） | 下一批 LINE 出部门步，预填「不记部门」排第一；以后每批都出 |
| 23 | 同上，改名 / 删除一个部门 | 同 22 |
| 24 | 同上，主档没变，但会计在 Express 里录了几张带部门的这类单（超过 1 成） | 同步后 LINE 出部门步，按新历史预填 |
| 25 | 同上，经网页选部门写入若干张使填部门的超过 1 成 | 同 24 |
| 26 | 账套原来没有部门主档 → Express 里建了部门 | 同步后网页一格、CC 一题、LINE 一步同时出现 |
| 27 | Express 刚加部门、还没同步，立刻在 LINE 发图 | 照旧不出（预期）；网页点「重新读取」后网页立即看到，LINE 在下一次同步后出现 |
| 28 | 进项「基本不填」、销项固定一个 | LINE 进项不出、销项出（按方向分别判） |

## 21. 施工记录（12-15，从合并头 `pearnly/ocr-party-void-1215` cdb5ea270 起）

**唯一声明**：`apps/pearnly_cowork/pearnly_cowork/push/application/batch_fields.py`（放在 push.application：push.express 是纯计算区，不许导入框架）。`judge` 出不出 / 选项 / 预填，`line_skip` LINE 跳过与自动恢复（基准指纹记在账套选择记忆的内部类 `department_baseline`，不进 `remembered` / `of_sets`），`fixed_for` 钩子只在推往同一连接同一账套时给，`intake_view` 网页接口。LINE 跳不跳过只由 `LINE_SKIP_WHEN_UNUSED` 一处决定。

| 层 | 改动 |
|---|---|
| 写账规则（共用） | `express_rules/push/choices.py`：`DEPARTMENT_NONE`；`fixed` 里的「不记部门」→ 载荷 `depcod_none`、盖 `common.DEPARTMENT_NONE_PAYLOAD_VERSION = 24`；码不在主档照旧口径 |
| 票 | `Cowork OCR Batch.target_department` → `Cowork OCR History.push_department`（`ocr/execution/service.submit` 收 `department`，`workflow._copy_targets` 抄）；钩子 `cowork_push_fixed_choices` 加 `batch_fields.fixed_for`（后登记的优先） |
| 网页 | `intake-choices.js` 进项 / 销项后加「部门」；`targets.js` `batch_department` / `prefetch_account(force)`；「重新读取」连同所选账套主档强制重读（`connections.account_masters.wants_read` + `ensure(force=)`，判定的唯一入口，留给盯守那条线合并） |
| LINE | `line/flow.py` 方向后 `department` 步：没有主档跳过（空）、基本不填且指纹没变跳过（`__none__`）、≤12 按钮、>12 打字找；汇总带「部门：…」；`line/intake.py` 带给识别受理 |
| CC 卡 | `assistant/precheck_source.py` 在 CC 对话里（直写、代录都有会话号）出部门题（按方向合一题），答案写票不进记忆 |
| 定时任务 | `folder_intake/rules.options` 部门选项首项「不记部门」，`contracts.defaults` 收 `__none__`；CC 定时任务引导、`tools._default_shown`、CC 桌面页定时任务表单显示同名 |
| 部门用法上报 | 共用净化 `report_rules.sanitize_department_usage`；`connections/reports.py` 收 `catalog.department_usage` → `reported_department_usage`（旧版不报不写空） |
| CC 桌面版 1.12.28 | ISVAT 写 DEPCOD（进项 `dbf_writer`、销项 `dbf_sales`，同单头）；`depcod_none` → `account_rules.NO_DEPARTMENT`，五处单据簿默认改走 `account_rules.department`（含退货 / POS 凭证）；载荷 24；`catalog_probe.probe_department_usage`（ARTRN / APTRN 表尾 3 万行一次预取，近 12 个月有效单，读坏不报）；写完核对多一项 `department`（服务端白名单同步） |

**与评估的出入（如实）**
1. 码不在主档（被删）：照旧口径（单据簿默认或空），没有出题——与 10-08 起的存量做法一致；评估原写「出题」，改动面大、情形极少，未做。
2. CC 卡上部门题在「没读到用法」时也要点一下才算（引导卡 HOW 档的规矩），不是「可不选」。
3. CC 公司工具的「部门规则」（账套级 `*`）保留，只作没有批次部门的票的兜底；没删工具定义。
4. 代录在 Express 界面填部门格：**未做**（实录没录成），配方与引擎留空位；此期间代录单仍由 Express 带单据簿默认，选了「不记部门」的单代录时也会带单据簿默认——实录后补。
5. 退货单 SR 的 ISVAT 没加部门（不在 Cowork 这次的单种里，原生证据只有 IV / RR / HP 侧）。
6. 读回核对只比表头与税记录，明细 STCRD 的部门与表头同一个变量写，没另读。

**待做**：候选离线、受影响 Flows、code-review、测试机三张表读回、三星 LINE 真机（产品地图 `erp.line.postback.precheck` 要真机记录行）、代录实录后补配方。

## 22. 接手（12-15 晚，自动推送收口窗口接手）

### 22.1 编辑页提交没记账套的票：弹窗也出部门格（主会话定）

合并头 52d4d0ed6 / 5cb0d6634 让编辑页「提交」遇到没记账套的票时弹「新建录入」同一弹窗（`account_only`，跳过进项 / 销项）。原来这一格要
`picked.direction` 才出，所以那里不出部门。现在：

- `intake-upload.js` 的 `account_ready` 把票自己的方向（`fields.direction || record.direction`）传进 `account_only.direction`；
  部门因方向而异，按「连接 + 方向」各问一次（同一次提交里进项、销项混着时各弹一次）。
- `intake-choices.js`：`account_only.direction` 当作已选的方向（这一排仍不摆），部门格、预填、「继续」必选条件与新建录入同一份
  （`connections.batch_fields`，服务端 `push.application.api.batch_department`）。
- 选了部门：推之前调新接口 `push.application.api.choose_batch_department`（`batch_department.choose_for`，要录入权限；值必须在这一格选项里，
  不收伪造；票上已记了别的去向不改）把部门连同这次去向写到票上，推送时由钩子 `fixed_for` 按同一连接、同一账套交给写账规则。
  没选（没有用法统计时可不选）= 不记批次部门，照旧口径。
- 用例：`tests/test_cowork_batch_department.py` 的 `SubmitPickAccount`（3 条）；流程 `cowork.intake.submit-pick-account` 加部门：
  账套造两个部门，「只记了连接」那张选 FD1 → 票上 FD1；「连接也没记」那张出格不选 → 不记。

### 22.2 真机步骤表（测试机 1，排队轮到再做；结果逐条记「通过 / 不通过 / 没测到（原因）」）

前置：
1. **CC 桌面版测试包**：CC 侧改动（载荷 24、ISVAT 写部门、`depcod_none`、读回三表、报各类单部门次数）要装本分支打的包。
   分支先推到远端（公开扫描拦截 0），`gh workflow run companion-build.yml --ref pearnly/cowork-dept-preselect-939da9`，
   跑完 `gh run download <运行编号>` 取 `CC-Setup.exe`（只构建不发布、不改 latest.json，产物留 1 天）。
   装在测试机 1 的 **skin3** 桌面账户（现装正式版的同一个账户，覆盖安装；装完以普通权限、Interactive 计划任务重启，同测试机 1 备忘）。
   `version.py` 仍是 1.12.27（版本号由发布批次统一改），所以自动更新不会把它换回正式版；测完重装正式版 1.12.27 还原。
   **装 / 重启 CC 前先问主会话**（测试机 1 桌面可能有别的窗口在用）。
2. testcowork 起测试环境：`PEARNLY_TESTENV_HOST=lenovo-office PEARNLY_TESTENV_SRC=<本工作树> PEARNLY_TESTENV_IMAGE=<线上 digest>
   PEARNLY_TESTENV_LOCAL_SPA=1 bash scripts/testenv.sh lab-start cowork`，外部读回前端是新构建；占用表登记；完了 `lab-stop`、域名回读在线上。
3. 写账只落 70EXP\TEST。动之前记下该账套 ARTRN / APTRN / ISVAT / STCRD 末行号，测完只看新增行。

| # | 入口 | 步骤 | 核对 |
|---|---|---|---|
| R1 | 网页新建录入 | 选 Express → 70EXP\TEST → 进项 → 「部门」格出现（第一项「不记部门」），选一个部门 → 传 1 张进项税票 → 复核页提交 | 推送成功；读回 APTRN、ISVAT、STCRD 三处 DEPCOD = 所选码；Express 打开这张单正常 |
| R2 | 网页新建录入 | 同上，销项，选一个部门，带库存明细 | ARTRN、ISVAT、STCRD 三处一致 |
| R3 | 网页新建录入 | 进项选「不记部门」（单据簿设了默认部门的那本） | 三处 DEPCOD 空，不带单据簿默认 |
| R4 | 编辑页提交 | 先「仅识别」一张进项票 → 编辑页提交 → 弹窗选 70EXP\TEST、部门 → 继续 | 票上记部门；写进去三处一致（22.1 的真机版） |
| R5 | CC 预选卡 | CC 对话把进项 2 张、销项 1 张放进一张卡 | 进项、销项各一题部门；答后写进去各自三处一致；账套记忆不变 |
| R6 | 三星 LINE（testcowork） | 有部门主档的账套：进项后出部门按钮 → 选一个 → 连发 2 张 | 两张都带所选部门；写进去三处一致 |
| R7 | 三星 LINE | 部门 >12 的账套（有的话） | 打字找、选序号可用；没有这样的测试账套 → 没测到 |
| R8 | 三星 LINE | 「基本不填」的账套：不出部门步、汇总「部门：不记部门」；在 Express 新增一个部门 → 网页「重新读取」→ LINE 再发恢复出这一步 | 测试账套的用法统计够不上「基本不填」（≥20 张、填的 <1 成）就造不出来 → 记没测到 |
| R9 | 产品地图 | 补 `erp.line.postback.precheck` 一行「真机记录 \| …」（R6 的结果） | `scripts/check-product-map.py` 过 |
| R10 | 旧版 CC | （可选）正式版 1.12.27 时选「不记部门」 | 拒收「CC 桌面版版本过旧，请更新后重新提交」，装测试包后原按钮再交成功 |

不在这一轮：代录填 Express 表头「แผนก」格——要用户登录 Express 录原生操作，另排；合入小表记「没测到」。
