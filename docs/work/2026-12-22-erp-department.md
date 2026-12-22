# ERP 部门主档：施工记录（2026-12-22 起）

分支 `pearnly/erp-department-a9ab16`，基线 origin/main `008ea28bd`。评估与证据：`docs/work/2026-12-22-erp-department-评估.md`。
用户 12-22 经主会话确认：「部门 OK 都按建议」——独立一页、这次不按部门限定谁能看单、接了 Express 的公司只从账本读回不能在 Pearnly 新建；四步依次做，单独成一批。

## 开工前核掉的未核实项

| 项 | 结论 | 依据 |
|---|---|---|
| 出入库 / 调拨 / 调整单写 Express 是否带部门 | 已带：`STTRN` 单头与库存卡都写载荷里的 `depcod` | `companion/src/companion/dbf_stock.py:331,622,652,699` |
| 总账行的部门 | 只给设了「分部门」的科目写，同 Express 原样 | `companion/src/companion/dbf_writer.py:136-147,693` |
| 主档整读结果里有没有部门 | Express 已带 `departments`（代码、名称、简称）；MR.ERP 整读没带 | `companion/src/companion/express_masters.py:160-167,299`；`pearnly_core/mrerp/master_export.py:284-296` |
| 菜单实际位置 | 「公司」在左下角用户菜单，「仓库」在侧栏「物料与库存」组 | `hooks.py` `user_menu` / `groups` |
| 权限对话框、打印模板、ERP 的 LINE 与 CC 卡片实际点一遍 | **没做**（要实验栈；第 2、3 步动到它们之前做） | — |
| Express「部门主档」维护画面 | **没看**（等主会话排测试机，只看不改） | — |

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

- MR.ERP 部门读回（1b，提交 e1ea07c1f、3ee10113f）代码已写：共用层整读多读一个下拉，读不到或回空都不带这一键。**没有实测**，等主会话安排 MR.ERP 测试账套。
- Express 的第二名称（`TYPDES2`）：CC 桌面版现在不报，栏位留着；等桌面版下一次改主档读取时带上（服务端已认 `name2`）。
- 单据上的部门栏、默认值、写入：第 2 步。业务岗位对 `ERP Department` 的只读表权限也在第 2 步随 Link 栏一起发。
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

## 运行记录

- 91c219729 全闸门：6 项不过，修在 8d2c8aabe。其中一项是真问题：ERP 管理员按能力判没有 `departments.manage`。
- 91c219729 流程：new 两格通过，old 两格不过，是流程脚本的判法（弹窗淡入时关闭无效、表头算成一行），修在 3ee10113f。
- 代码审查 medium：5 个要修的，全部修在 3ee10113f。
- 3ee10113f：全闸门通过（344 项，无 FAIL）；流程 `erp.departments.rules` 4 格全过（两套数据 × 电脑 / 手机）；自己的实验栈已收（含卷）。
