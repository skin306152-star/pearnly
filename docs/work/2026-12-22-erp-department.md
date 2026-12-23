# ERP 部门主档：施工记录（2026-12-22 起）

分支 `pearnly/erp-department-a9ab16`，基线 origin/main `008ea28bd`。评估与证据：`docs/work/2026-12-22-erp-department-评估.md`。
用户 12-22 经主会话确认：「部门 OK 都按建议」——独立一页、这次不按部门限定谁能看单、接了 Express 的公司只从账本读回不能在 Pearnly 新建；四步依次做，单独成一批。

## 开工前核掉的未核实项

| 项 | 结论 | 依据 |
|---|---|---|
| 出入库 / 调整单（OU / JU）写 Express 是否带部门 | 载荷给了就写（`STTRN` 单头、库存卡、总账行）；**没给时留空，不取单据簿默认**（采购、销售会取），真实账套里 OU 有 12 本簿、JU 有 14 本簿设了默认 | `companion/src/companion/dbf_stock.py:331,622,652,699,735` |
| 调拨单（RL）写 Express 是否带部门 | **更正（12-22 晚）：不带。**`write_transfer` 没有部门参数，给了也被 `**_ignored` 吞掉。107 本账套里 301 张调拨有 239 张填了部门，库存卡与单头全部一致 | `companion/src/companion/dbf_transfer.py:107-116` |
| 「不记部门」用在库存单上 | 不认：`depcod_none` 只对进项 / 销项生效 | `companion/src/companion/worker.py:308` |
| 总账行的部门 | 只给设了「分部门」的科目写，同 Express 原样 | `companion/src/companion/dbf_writer.py:136-147,693` |
| 主档整读结果里有没有部门 | Express 已带 `departments`（代码、名称、简称）；MR.ERP 整读没带 | `companion/src/companion/express_masters.py:160-167,299`；`pearnly_core/mrerp/master_export.py:284-296` |
| 菜单实际位置 | 「公司」在左下角用户菜单，「仓库」在侧栏「物料与库存」组 | `hooks.py` `user_menu` / `groups` |
| 权限对话框、打印模板、ERP 的 LINE 编辑页与 CC 复核卡实际点一遍 | 12-22 晚在实验栈点过，见「第 2、3 步落点」。没点到：LINE 聊天里的确认卡本身、CC 库存单确定前那张复核卡（截图只截到结果卡），这两处只读了代码 | 截图在本机 `1222/dept-shots/` |
| Express「部门主档」维护画面 | **没看**（等主会话排测试机，只看不改） | — |

**由此第 2 步要改 CC 桌面版**（先前写的「不用改桌面版」作废）：① `dbf_transfer` 单头与库存卡写部门；② 库存单没选部门时取单据簿默认，与采购、销售同一规则；③ `depcod_none` 放宽到库存单；④ 读回核对带部门。载荷版本要升、旧版要诚实拒收或照旧不带（施工前定），并跑发版矩阵、随一次 CC 桌面版发版上线。

**上线先后（主会话 12-22 定）**：第 2 步先上服务端的单据部门栏；桌面版改动随 1.12.53 之后的下一版发，由第三批集成窗口收，与代录引擎窗口错开文件。桌面版支持之前，**调拨单不显示部门栏**（网页、CC 复核卡、列表列、打印都不出），不让人填了却写不进 Express。没接账本的公司同样不显示，等桌面版那一批一起放开，规则只有一条。

**没选部门时的差异与处理（第 2 步交表时单列）**

| 单据 | 没选部门时写进 Express 的 | 原因 |
|---|---|---|
| 采购、销售 | 单据簿默认部门，没设就空 | 桌面版 `account_rules.department` |
| 出入库、调整 | 空，不看单据簿默认 | 桌面版写库存单时直接用载荷里的值，没有调上面那条规则。是漏接，不是有意不同：Express 自己新建单据时会按单据簿预填 |

结论：**拉齐**，桌面版那一批让库存单（含调拨）也走 `account_rules.department`。拉齐之前保持现状（留空），单据上照实显示为空，不在服务端另猜一个值；手头 107 本账套里 OU 有 12 本簿、JU 有 14 本簿设了默认部门，影响面小。拉齐后「不记部门」（`depcod_none`）也要对库存单生效，否则设了默认的簿没法留空。

## 第 1 步：主档 + 从账本读回 + 部门页（提交 8c5f0138e）

**做了什么**

- DocType `ERP Department`：代码（20）、名称、第二名称、简称、公司、启用、来源账本、账本代码。同一公司代码不重；不能改归属。
- 服务 `masters/departments.py`：列表（服务端分页、搜索、排序）、新建、修改；原生权限钩子按公司拦。接了账本的公司（接 MR.ERP；接 Express；勾着 Express 但电脑离线且已有读回的部门。两种都关掉就回到自己建）拒新建。没有删除，只停用。
- 权限：读 = 能读公司资料的岗位；维护 = 管理员，或团队管理里勾了「部门」的人（新能力 `departments.manage`，不借 `company.manage`——勾部门不等于能改公司资料）。
- 读回 `express.masters._departments`（随主档同步 `apply` 一起落）：按部门码建、认领自建的同码、改名、账本里没有了停用；结果里没有部门这一键时一条不动。
- 账本锁 `express.locks`：读回的部门，账本里有的栏位不能改。
- 页面 `/desk/pearnly-departments`（左下角用户菜单「公司」后面）：列表、搜索、批量启停、新建 / 修改对话框；接账本的公司没有「新建」，各栏只读。
- CC：只读工具 `erp_departments`（同部门页的查询）。
- 四语新增 9 条（无改动已有文案）：部门、新建部门、部门编号、部门名称、名称（英文）、部门编号已存在、请在 Express 中建部门…、列出了部门、请在 MR.ERP 中建部门…。

**没做 / 有意留后**

- MR.ERP 部门读回（1b，提交 e1ea07c1f、3ee10113f）代码已写：共用层整读多读一个下拉，读不到或回空都不带这一键。12-22 晚在专属测试账套直连实测，读回 3 个部门。
- Express 的第二名称（`TYPDES2`）：CC 桌面版现在不报，栏位留着；等桌面版下一次改主档读取时带上（服务端已认 `name2`）。
- 单据上的部门栏、默认值、写入：第 2 步（已做，见下）。业务岗位对 `ERP Department` 的只读表权限也在第 2 步随 Link 栏一起发。
- 打印（调拨单、物料调整单抬头带不带部门）：等第一批打印分支进 main 后接。

**同类核对**

| 同类 | 结论 |
|---|---|
| 公司下面的主档：仓库 | 部门照它的路（按公司隔离、账本码认领、账本里没有了停用、接账本拒新建、账本锁）。有意不同：部门列表服务端分页（部门可上千，仓库一次取全）；部门没有「有货不能停」这类联动 |
| 账本来源：Express / MR.ERP | Express 本次做；MR.ERP 读回留 1b，落库函数已按两种账本的码长写好 |
| 主档同步的各入口（每小时、公司页「同步」、用时再核、写入前认领别的账套） | 都经 `masters.apply`，一处加上即全有；非现用账套只存资料不落主档（`store`），部门同仓库不落 |
| 入口：网页 / 手机 / CC / LINE | 网页与手机同一页；CC 只读工具；LINE 无主档入口（同仓库、公司） |
| Cowork、DMS | 不涉及（Cowork 的部门是按批预选，读的是连接上报的清单，不变） |

**动到的、别的窗口今天也在改的文件**（都是加行）：`hooks.py`、`access/menu.py`、`access/setup.py`、`express/masters.py`、`express/locks.py`、`masters/cc_tools.py`、ERP `i18n/messages.tsv` 与翻译包、`scripts/impact/product-map/erp.toml`、`scripts/impact/shared-parts.toml`、`tests/flows/registry.toml`、`.github/workflows/development.yml`。第一批进 main 后变基。

**检查**

| 检查 | 结果 |
|---|---|
| `tests/test_erp_departments.py`（16 条：读回落库、服务与权限、账本锁、CC 工具） | 通过 |
| 文案闸门、术语表、页头入口、产品地图、流程覆盖、架构 | 通过（文案标黄 5，无拦截） |
| 全闸门 | 见本文件末尾「运行记录」 |
| 流程 `erp.departments.rules`（两套数据 × 电脑 / 手机） | 见「运行记录」 |
| 代码审查（medium） | 见「运行记录」 |
| 真机 | 第 1 步不写账本；要看的只有：测试租户接着 Express 的公司同步后部门页出现账本里的部门（待主会话排） |

## 第 2、3 步落点（12-22 晚，实验栈点过 + 读代码；基线 008ea28bd，变基后要重核行号）

| 处 | 现在 | 部门放哪 |
|---|---|---|
| 添加用户对话框 | 「用户菜单」组里有「部门」，排在「公司」后面；左下角菜单顺序是公司、部门、个人信息、团队管理 | 已就位 |
| 采购单 | 「详细信息」左栏：单据编号、过账日期、供应商发票号 | 供应商发票号下面（`purchase-fields.js`） |
| 销售单 | 「详细信息」左栏：单据编号、日期、单据类型 | 单据类型下面；报价单不进账本，也可填（`sales-fields.js`） |
| 出入库 / 调拨 / 调整 | 日期、调入仓、用途、备注 | 日期后面（`stock-entry.js`） |
| 列表 | 采购、销售、出入库列表可选列与筛选 | 加「部门」一列与一个筛选；公司没有部门时不出 |
| 打印：出库单、收货单 | **模板上本来就有「แผนก」一栏，一直印成空白** | 填单据的部门（`goods_issue.html:24`、`goods_receipt.html:50`）。出库单另有一栏「ฝ่ายที่เบิก」（领用方），不是部门，仍空着 |
| 打印：盘点单 | 也有空白的「แผนก」（`stock_count.html:44`） | 不填：盘点单没有部门（照 Express） |
| 打印：销售单 | 没有部门栏 | 不加（加栏要改版式，没人要求） |
| CC 采购 / 销售复核卡 | 单号、对方、税号、分店、日期可就地改 | 日期下面加「部门」一行，可改（`guide_documents.py` `FACE_KEYS`） |
| CC 库存单复核卡 | 日期、仓、调入仓、用途、备注 | 仓后面加「部门」一行，指回一步可改（`stock_guide.py` `review`） |
| CC 收款卡 | 已有「部门」一行 | 文本换成主档名称 |
| LINE 确认卡 | 公司、类型、张数、仓库、单号、日期…… | 有部门时在仓库后面显示一行；不出题（`line_cards.py` `_card`） |
| LINE【编辑】打开的页 | 就是采购 / 销售表单 | 随表单自动有 |
| 写 Express：采购、销售 | ERP 调共用 `resolve` 时没传 `fixed` | 传 `fixed={"department": …}`（`express/prepare.py:236`） |
| 写 Express：出入库、调整、调拨 | 载荷里没有部门 | 载荷加 `depcod`（`express/stock_entry.py` 组 `body` 处）+ 桌面版改动（见上） |

## 第 2、3 步：单据带部门（12-22 晚）

提交：a6067cdb4、add91aff0（第 2 步）、3c72eb771（第 3 步）、33f5c37d6（建议值与 Cowork 同一条规则）、b82f43774、9e364c9b5（审查修复）、fde0c58aa（用户 D4；其中仓库页分页已撤回）、7a1b06a0f（流程脚本）。

**做了什么**

- 采购、销售、出库、入库、物料调整单头加「部门」（Link，可留空，只列本公司启用的）；公司没有部门时不出这一栏。别家公司的、停用的，服务端拒收；单上原来就带着的停用部门保留。
- 预填顺序：仓库绑的部门 → 这类单近一年固定用的 → 单据簿默认 → 空；平时基本不填部门的账套预填为不记。判法在共用层 `express_rules/push/department_usage.py`，Cowork 的批预选用同一份。旧版 CC 桌面版不报这些资料，那时没有预填。
- 有预填而人清空，或账套平时基本不填：记 `department_cleared`，写 Express 时明确不记部门；否则留空交给单据簿默认。
- 写 Express：采购、销售经共用 `resolve(fixed)`；出库、入库、调整写进载荷 `depcod` / `depcod_none`。写 MR.ERP：单上选的部门优先，没选用账套默认（MR.ERP 必填）。
- 列表列与筛选、导出（编号 · 名称）、库存流水、出库单与收货单打印的「แผนก」一格。
- CC：采购 / 销售复核卡「部门」一行，从清单改；出入库、调整的引导「已定」里可改。LINE 确认卡「仓库」下面显示部门，不出题，改在「编辑」页。
- 收款仍存部门编号（它有自己的账本清单校验），单张卡上显示「编号 · 名称」；没有改成 Link。

**没做**

- 按部门限定谁能看单：用户 12-22 定这次不做。
- 调拨单：现在的 CC 桌面版会丢掉部门，服务端这一批不出这一栏；写入与放开都在桌面版分支 `pearnly/erp-department-desktop`，归下一版发布。
- 出库、入库、调整没选部门时取单据簿默认：同在桌面版分支；那一版发布前没有预填的仍写空。

**用户已定的几处（用户 12-22 21:1x「都按建议」，经主会话转；登记在本机「同类不一致-待用户定」第二节）**

| # | 事 | 决定 | 现状 |
|---|---|---|---|
| D1 | 没选部门写什么 | 各种单都取单据簿默认，人特意清空的就是空 | 采购、销售已是；库存单随下一版桌面版 |
| D2 | 预填跟谁 | 并存：仓库跟本人上次，部门跟账本习惯 | 已是 |
| D3 | 平时换着用部门的账套 | 并存：Cowork 整批必须选，ERP 不强制 | 已是 |
| D4 | 基本不填部门的账套 | 与 Cowork 一样预填为不记 | fde0c58aa 已改 |
| D5 | 停用 | 并存：部门随时能停用，仓库有货不能停 | 已是 |
| D6 | 列表翻页 | 仓库页不动（用户 12-22 晚校正范围：不借「统一」改线上已有、没毛病的东西；先前「仓库页也分页」作废） | 仓库页曾在 fde0c58aa 改过，已撤回 |

**同类核对（第 2、3 步）**

| 同类 | 结论 |
|---|---|
| 采购、销售、出库、入库、调整 | 一致，同一个 `masters.document_department` |
| 调拨 | 随桌面版补齐，补齐前各入口都不出 |
| 收款 | 早有部门，行为不变；显示补上名称 |
| 盘点单 | 不加（Express 盘点表没有部门），由盘点生成的调整单可填 |
| Express / MR.ERP | 单上选的都写；没选时 Express 用单据簿默认、MR.ERP 用账套默认（MR.ERP 必填，第三方限制） |
| 网页 / 手机 / CC / LINE | 建议值、校验、写入同一份；LINE 不出题 |
| Cowork 批预选 | 判法合成一份；必须选与不强制的差别按 D3 并存 |
| 仓库页 / 部门页 | 列表方式不同：部门数量级不同（可上千），仓库页是已有页面不改（D6） |
| DMS | 不涉及 |

**检查（第 2、3 步）**

| 检查 | 结果 |
|---|---|
| 受影响单测（单据部门、Express 直写、库存引导、CC 单据、MR.ERP、收款、Cowork 批部门、CC 约定、库存卡导出） | 通过 |
| 本地流程 | fde0c58aa：16 条通过；`erp.departments.documents` 不过，原因是流程脚本没先切到「手动录入」、也没从控件读下拉，产品没改；7a1b06a0f 重跑 4 格全过。共用件牵到的见「运行记录」 |
| 真实账套副本只读试读部门资料 | 40 本全部读出，2 本设了单据簿默认部门 |
| MR.ERP 专属测试账套（直连，同一套载荷与导入程序，不是从 ERP 网页点提交） | 出库、赊购、现购、赊销、现销各 1 张，回看单头与明细部门都是选的那个 |
| 代码审查 medium（两轮） | 5 个要修的全部已修：空着被当成清空；CC 修改单卡片显示错部门；只记账的票按仓库取部门；网页打开又填回默认；收款列表逐行读整份账套资料 |
| Express 真机、LINE 真机 | 0346428bc 夜班测了 A 段：LINE「保存」「取消」、赊购写部门、不选写空、列表列与筛选、出库单与收货单打印通过；现购、销售、出入库与调整写入、导出没测到，见「真机记录」 |

## 运行记录

- 91c219729 全闸门：6 项不过，修在 8d2c8aabe。其中一项是真问题：ERP 管理员按能力判没有 `departments.manage`。
- 91c219729 流程：new 两格通过，old 两格不过，是流程脚本的判法（弹窗淡入时关闭无效、表头算成一行），修在 3ee10113f。
- 代码审查 medium：5 个要修的，全部修在 3ee10113f。
- 3ee10113f：全闸门通过（344 项，无 FAIL）；流程 `erp.departments.rules` 4 格全过（两套数据 × 电脑 / 手机）；自己的实验栈已收（含卷）。
- 0820c06a4：受影响流程 16 条全过；全闸门 5 项不过，4 项是老测试的替身不认部门（0346428bc 改好），1 项是产品地图等真机记录。
- 0346428bc GitHub：Development checks 只红在产品地图那两条真机记录；候选检查红 1 条，是老测试认 `build_payload` 直接取行，部门改成外层带上后要认里面的 `_build_payload`，已改；Flows 被取消，没有结果。
- 06c3283c3：全闸门 345 项通过；流程 `erp.departments.documents` 4 格、`erp.warehouses.rules` 2 格通过，`erp.departments.rules` 4 格不过：部门页打开空白，是这一提交把弹窗参数放错位置，修在 eb8746b62。
- eb8746b62：全闸门 345 项通过，无 FAIL；流程 `erp.departments.rules`、`erp.departments.documents` 各 4 格全过；自己的实验栈已收（含卷）。

## 真机记录（12-23 凌晨，A 段）

测试环境、CC 1.12.49、测试机 1 本机测试账套；识别结果是喂入的。

真机记录 | erp.line.postback.erp_save | 2026-12-23 | 0346428bc | 三星 · ERP-TEST | 通过 | 发一张采购票出卡，点「保存」→「成功」带单号；账套读回供应商、票号、410.00 + 28.70 一致；没选部门，单头、明细、税务三处都空（这本单据簿没设默认部门）
真机记录 | erp.line.postback.erp_cancel | 2026-12-23 | 0346428bc | 三星 · ERP-TEST | 通过 | 发一张采购票出卡，点「取消」→「已取消」；账套行数不变

| 步 | 结果 |
|---|---|
| A1 部门页（接 Express 的公司） | 通过：193 个、没有新建、各栏只读 |
| A2 采购写部门 | 赊购通过（单头、明细、税务三处都是选的那个）；现购没测到 |
| A3 销售写部门 | 没测到：LINE 销售卡「编辑」打开后客户为空、「已收款」被勾上，没往下做 |
| A4、A8、A9 | 没测到 |
| A5 不选写空 | 通过 |
| A6 列表 | 列与筛选通过；导出没测到 |
| A7 打印 | 通过；那两张单的部门是在测试副本里改数据挂上的，不是从页面选的 |
| A10 LINE | 通过：「保存」「取消」「编辑」；卡上没有部门一行（没设默认，也没有建议） |

真机看到的三处：

1. 列表筛选选部门时出现框架原生的「新建 ERP Department」。原因是部门没登记到「选择框去我们自己的哪一页」（`hooks.py` 的 `links`），选择框右边的箭头同样会进原生表单。已照仓库补上：新建与箭头都在原地开部门弹窗，接了账本的公司点新建只说「在账本里建」；筛选里的部门也只列当前公司的（原来多公司时会列出别家的）。流程 `erp.departments.documents`、`erp.departments.rules` 加了断言。
2. 部门下拉每项带内部编号：没改。这是框架对所有选择框统一的拼法，仓库也一样，单改部门就成了两套。
3. 销售卡「编辑」后客户为空、「已收款」被勾上：不是部门引起的，本分支基线早于两处修复。「已收款」是 4e65ec602；客户为空对应 539aa5ea4（税号对上几个客户时编辑页带出已答的客户），是按提交内容对上的，变基后要重看一次再做 A3。

## 变基与重跑（12-23 夜到 12-24 凌晨，接手窗口）

变基前留了备份分支（原头 6e3fd584a）。新起点是网页批二的本机集成头 1da5c8894（批二还没进 `main`），25 笔搬过来，其后加两笔修复。分支只在本机，不推。

**手解的冲突**（都是两边各加一段，取并集，逐个看过完整函数）：`express/contracts.py`、`express/push.py`、`express/stock_entry.py`、`mrerp/push.py`、`printing/context.py`、出库单与收货单两份打印模板、`sales-form.js`、采购与销售的 `records.py`、共用件登记表、CC 引导的 `steps.py` 与 `guide_documents.py`、`integrations/line_cards.py`、CC 复核卡 `guide-review.tsx`、两份测试。

**三条规矩**（读代码核过）：`own_rows()` 仍在全部 `_grant` 之后；`ERP Department` 不在 `rules.PERSONAL` 里；仓库页没有改动。

**变基后新修的两处**

| 问题 | 怎么发现 | 修法 |
|---|---|---|
| 一张部门空着的单再存一次（修改、重存），「不记部门」这个标记不照原单，而是按当下的建议重新判。原单特意清空的，重存后会被当成没选、写账时去取单据簿默认 | 代码审查 | 存单时带上原单的标记：没动部门那一格的照原单。采购、销售、出入库三个入口一起改 |
| 部门页的搜索自己写了认哪几列，没走批二新加的统一声明（全闸门「搜索字段」一项不过） | 全闸门 | 部门的列登记进声明，部门页用共用取法；选择框的搜索字段补上英文名，与声明一致 |

**同类核对**

| 入口 | 结论 |
|---|---|
| 采购、销售、出入库与调整的存单 | 「不记部门」标记：本次一起修，同一个函数 |
| 调拨 | 不带部门，不涉及 |
| LINE 编辑页、CC 修改单 | 都经上面三个存单入口，已一致 |
| 物料、客户、供应商、仓库的搜索 | 已走声明；部门本次补齐，几个词、`%` 按字面这些规则随之相同 |
| CC 工具 `erp_departments` | 调同一个查询，随之一致 |

**检查结果（实测）**

| 检查 | 被测提交 | 结果 |
|---|---|---|
| 点名单测（权限范围、团队授权、部门、单据带部门、Express 直写、CC 引导、MR.ERP、列表筛选、单位） | f29d48676，改动处在后两笔上重跑 | 通过 |
| 自己的实验栈流程 21 条（栈内读回提交一致、无未提交改动） | 76c098db6 | 全部通过：部门页、单据带部门、仓库页、采购新建与动作、销售动作、出库、调拨、调整、页面列表、打印全套、导出、LINE 卡片明细、CC 引导采购 / 销售 / 库存单 / 修改单、单位修法四条、LINE 销售多张 |
| 全闸门 | 76c098db6 | 两项不过：搜索字段（已修）；产品地图（见下）。其余通过 |
| 搜索字段修复后受影响的闸门步骤（搜索字段、搜索规则、无上限查询、架构、测试覆盖、未定义名、离线单测 66 组） | 4ce1aa26b | 通过 |
| 搜索修复后重跑部门页、单据带部门、仓库页、页面列表四条流程 | 4ce1aa26b | 全部通过 |
| 连带清单自动入口冒烟（本机栈） | 4ce1aa26b | 32 个通过；没有不通过；其余见下表 |
| 公开扫描（起点到头） | 4ce1aa26b | 拦截 0 |
| 代码审查 medium（起点到头，含解冲突） | f29d48676 | 1 个要修的，已修（上表第一行） |

产品地图不过的几条里，属于这一批的是两条：LINE「保存」「取消」。卡片代码变基时解过冲突，原来绑 0346428bc 的真机记录按规矩不再算数，要在真机上重测。另一条（LINE 销售卡「编辑」页勾着已付款的旧记录）是基线上原有的。

**连带回归清单**（`check-impact.py`，起点 1da5c8894 到 4ce1aa26b：命中 Link 选择框、ERP 单据共用、Express 与 MR.ERP 写账规则、打印、CC 对话、搜索声明等共用件，共 119 个入口）

合计：通过 49，不通过 0，没测到 70。第一次冒烟排在流程之前，刚初始化的站里一家公司都没有，管理员没有可用公司，8 个页面显示无权限页；在栈里直接调读接口确认是这个原因，备好数据后重跑的结果记在下表。

标「人工」没测到的入口，和这一批有关的已写进真机步骤（LINE 卡片保存 / 取消 / 编辑、采购与销售写部门、出入库写部门、导出、CC 复核卡与出库引导、打印）。其余是这些共用文件同时服务的别的入口（扫码、收款、盘点、Cowork、代录等），这一批没有改它们的行为，没点就是没测到，不写成通过。

| 入口 | 方式 | 结果 |
|---|---|---|
| `erp.page.home` | auto：page | 通过（冒烟，4ce1aa26b） |
| `erp.page.products` | auto：page | 通过（冒烟，4ce1aa26b） |
| `erp.page.inventory` | auto：page | 通过（冒烟，4ce1aa26b） |
| `erp.page.stock-in` | auto：page | 通过（冒烟，4ce1aa26b） |
| `erp.page.stock-out` | auto：page | 通过（冒烟，4ce1aa26b） |
| `erp.page.stock-transfer` | auto：page | 通过（冒烟，4ce1aa26b） |
| `erp.page.stock-adjust` | auto：page | 通过（冒烟，4ce1aa26b） |
| `erp.page.stock-card` | auto：page | 通过（冒烟，4ce1aa26b） |
| `erp.page.stock-count` | auto：page | 通过（冒烟，4ce1aa26b） |
| `erp.page.cashier` | auto：page | 通过（冒烟，4ce1aa26b） |
| `erp.page.company` | auto：page | 通过（冒烟，4ce1aa26b） |
| `erp.page.warehouses` | auto：page | 通过（冒烟，4ce1aa26b） |
| `erp.page.team` | auto：page | 通过（冒烟，4ce1aa26b） |
| `erp.page.purchase` | auto：page | 通过（冒烟，4ce1aa26b） |
| `erp.page.suppliers` | auto：page | 通过（冒烟，4ce1aa26b） |
| `erp.page.departments` | auto：page | 通过（冒烟，4ce1aa26b） |
| `erp.page.sales` | auto：page | 通过（冒烟，4ce1aa26b） |
| `erp.page.pos-receipts` | auto：page | 通过（冒烟，4ce1aa26b） |
| `erp.page.pos-shifts` | auto：page | 通过（冒烟，4ce1aa26b） |
| `erp.page.clients` | auto：page | 通过（冒烟，4ce1aa26b） |
| `erp.page.tasks` | auto：page | 通过（冒烟，4ce1aa26b） |
| `cowork.page.intake` | auto：page | 通过（冒烟，4ce1aa26b） |
| `erp.stock-in.item-scan` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.stock-out.item-scan` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.inventory.opening.item-scan` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.detail.sales.draft` | auto：doc_detail | 通过（冒烟，4ce1aa26b） |
| `erp.detail.sales.submitted` | auto：doc_detail | 通过（冒烟，4ce1aa26b） |
| `erp.detail.sales.void` | auto：doc_detail | 通过（冒烟，4ce1aa26b） |
| `erp.detail.purchase.draft` | auto：doc_detail | 通过（冒烟，4ce1aa26b） |
| `erp.detail.purchase.submitted` | auto：doc_detail | 通过（冒烟，4ce1aa26b） |
| `erp.detail.purchase.void` | auto：doc_detail | 通过（冒烟，4ce1aa26b） |
| `erp.detail.stock-in.submitted` | auto：doc_detail | 通过（冒烟，4ce1aa26b） |
| `erp.detail.stock-out.void` | auto：doc_detail | 通过（冒烟，4ce1aa26b） |
| `erp.place.header` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.products.new-dialog.opening` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.inventory.opening.row-warehouse` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.warehouses.express-new-hidden` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.report.stock-count-variance` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.cc.write` | auto：express | 没测到（本机栈不是测试租户，脚本拒跑；要测试机） |
| `erp.cc.stock-entry` | auto：express | 没测到（本机栈不是测试租户，脚本拒跑；要测试机） |
| `erp.cc.pos-day` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.cc.pos-refund` | manual | 没测到（人工入口，本机没点；见下） |
| `cowork.cc.channel` | manual | 没测到（人工入口，本机没点；见下） |
| `cowork.express.push` | auto：cowork_express | 没测到（本机栈不是测试租户，脚本拒跑；要测试机） |
| `cowork.mrerp.push` | manual | 没测到（人工入口，本机没点；见下） |
| `cowork.companies` | manual | 没测到（人工入口，本机没点；见下） |
| `cowork.connections` | manual | 没测到（人工入口，本机没点；见下） |
| `cowork.history` | manual | 没测到（人工入口，本机没点；见下） |
| `cowork.cc-chat.push` | manual | 没测到（人工入口，本机没点；见下） |
| `cc.operator.page` | offline | 通过（全闸门 76c098db6：`test_cc_operator.py`） |
| `cowork.cc.troubleshooting` | manual | 没测到（人工入口，本机没点；见下） |
| `cowork.line.item-questions` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.line.item-questions` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.trade.line-stock` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.cc.collection` | offline | 通过（全闸门 76c098db6：`test_erp_collection_cc.py`、`test_erp_write_precheck.py`） |
| `erp.page.collections` | auto：page | 通过（冒烟，4ce1aa26b） |
| `erp.mrerp.masters` | offline | 通过（`test_mrerp_master_export.py`，全闸门 76c098db6；网页那几步没测到） |
| `cc.operator.start-card` | offline | 通过（全闸门 76c098db6：`test_express_operator_code_cc.py`） |
| `erp.ocr` | manual | 没测到（人工入口，本机没点；见下） |
| `cowork.mrerp.catalog` | manual | 没测到（人工入口，本机没点；见下） |
| `cowork.cc.mrerp-setup` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.mrerp.direct` | offline | 通过（`test_erp_mrerp_direct.py` 60 条，f29d48676 单跑） |
| `erp.collection.mrerp` | offline | 通过（全闸门 76c098db6：`test_erp_mrerp_collection.py`） |
| `erp.mrerp.stock` | offline | 通过（全闸门 76c098db6：`test_erp_mrerp_stock.py`、`test_mrerp_stock_core.py`、`test_mrerp_stock_form.py`） |
| `erp.print.stock-entry` | manual | 通过（流程 `erp.print.all`，76c098db6） |
| `erp.print.purchase` | manual | 通过（流程 `erp.print.all`，76c098db6） |
| `erp.print.sales` | manual | 通过（流程 `erp.print.all`，76c098db6） |
| `erp.print.pos-receipt` | manual | 通过（流程 `erp.print.all`，76c098db6） |
| `erp.print.pos-shift` | manual | 通过（流程 `erp.print.all`，76c098db6） |
| `erp.print.stock-count` | manual | 通过（流程 `erp.print.all`，76c098db6） |
| `erp.search.fields` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.search.parties` | offline | 通过（全闸门 76c098db6：`test_master_search_rules.py`） |
| `erp.search.documents` | offline | 通过（全闸门 76c098db6：`test_check_search_fields.py`、`test_cowork_assistant_tools.py`、`test_cowork_companies.py`等） |
| `erp.masters.scope` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.entry.choices` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.collection.server` | offline | 通过（全闸门 76c098db6：`test_erp_collection.py`） |
| `erp.line.webhook-sim` | auto：line | 没测到（本机栈没有 LINE 频道配置，模拟事件发不出回复；LINE 走真机步骤） |
| `erp.stock-count.code` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.line.stocktake` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.cashier.search` | manual | 没测到（人工入口，本机没点；见下） |
| `control.assistant` | manual | 没测到（人工入口，本机没点；见下） |
| `shared.assistant` | manual | 没测到（人工入口，本机没点；见下） |
| `cowork.assistant` | manual | 没测到（人工入口，本机没点；见下） |
| `cc.assistant` | manual | 没测到（人工入口，本机没点；见下） |
| `cc.operator.thread` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.cc.companies` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.cc.chat-push` | offline | 没测到（登记里没有点名的离线单测，对话里的步骤要人做） |
| `erp.cc.stocktake` | offline | 没测到（登记里没有点名的离线单测，对话里的步骤要人做） |
| `erp.company-menu` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.purchase.detail.not-permitted` | auto：not_permitted | 没测到（没配受限账号 SMOKE_USER_ERP_LIMITED） |
| `erp.sales.detail.not-permitted` | auto：not_permitted | 没测到（没配受限账号 SMOKE_USER_ERP_LIMITED） |
| `erp.stock-in.attach` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.purchase.item-scan` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.sales.item-scan` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.serials.dialog` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.scan.pick-product` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.report.stock-summary-qty-sort` | auto：api_time | 没测到（本机栈不是测试租户，脚本拒跑；要测试机） |
| `erp.stock-out.attach` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.line.chat` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.line.precheck-questions` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.line.card-result` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.execution` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.line.binding` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.cc.masters` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.cc.connect` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.cc.stock-void` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.exports` | manual | 通过（流程 `erp.exports`，76c098db6：销售、采购、库存、盘点、班次、收款导出；任务管理导出与各模板没测到） |
| `shared.navigation` | manual | 没测到（人工入口，本机没点；见下） |
| `shared.shell-gate` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.line.intake.submit` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.products.find-by-code` | auto：find_product | 通过（冒烟，4ce1aa26b） |
| `erp.stock-count.adjust` | manual | 没测到（人工入口，本机没点；见下） |
| `shared.team.members` | manual | 没测到（人工入口，本机没点；见下） |
| `cc.guide.card` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.cc.stock-transfer` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.tax-documents` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.purchase.voucher` | manual | 没测到（人工入口，本机没点；见下） |
| `shared.conflict-catch` | manual | 没测到（人工入口，本机没点；见下） |
| `erp.provisioning` | manual | 没测到（人工入口，本机没点；见下） |

## 再变基到批三现头（12-24 凌晨）

批二集成窗口要求叠到批三现头 5f0dcb3de 上（比 1da5c8894 多收款只看自己的、查税局、收款下载、包装换算等）。上面一节里的提交号是这次变基之前的，改法没变；对应关系：不记部门标记的修复 76c098db6 → 变基后同名提交，部门搜索 4ce1aa26b → 同名提交。

**手解 4 处**，都是两边各加一段、都留：文案表（批三的行在前）；`tests/test_mrerp_master_export.py`（批三的已有物料清单与本批的部门下拉）；共用件登记表里 Express 写账规则的「不算入口」一行（取批三那行，补本批两条）；`express/stock_entry.py` 的导入行。

**自动合并处逐个看过**：MR.ERP 部门读回在单位判定与仓库之后；Express 直写的部门参数；库存单的部门码段；权限同步里 `own_rows()` 仍在全部授权之后；「只看自己的」名单批三加了收款，仍不含部门。

**集成窗口问**：桌面版没读到部门表、报回空清单时，Express 侧会不会把账本来的部门全停用。不会：落库前 `_hold_emptied` 把「原来不空、这次读空」的几张先换回上次那份，部门在其列；同一次读回里仓库或单位不空（同出一张代码表）或人点「同步」的那次才照空落。补了一条测试 `test_departments_read_back_empty_keep_the_last_list_unless_the_code_table_was_read`。

| 检查 | 被测提交 | 结果 |
|---|---|---|
| 点名单测 14 组 | 533fbf50a | 通过 |
| 全闸门整套 | 533fbf50a 起跑；跑到中途提交了上面那条测试，该文件在 14d8bc969 上单跑通过 | 359 项通过，只有产品地图不过 |
| 自己的实验栈流程 17 条（栈内读回 14d8bc969） | 14d8bc969 | 全部通过 |
| 公开扫描（5f0dcb3de 到头） | 14d8bc969 | 拦截 0 |

产品地图不过的六条里，属于这一批的仍是 LINE「保存」「取消」两条真机记录；其余四条在批三现头上原来就有。部门的真机排 12-25 白天。
