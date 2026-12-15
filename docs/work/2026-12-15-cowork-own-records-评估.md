# 需求影响评估（终版）：权限架构（账号三层、只看自己的、动作级、范围级、审批）

> 2026-12-15 评估窗口，只读核实，基线 `c1aa854dd`。本版合并了主会话的三条补充和用户 12-15 的两条决定，并按用户「用官方原生的管理系统」的口径改写。
> 依据都写「文件:行」。路径省前缀：`cowork/` = `apps/pearnly_cowork/pearnly_cowork/`，`core/` = `apps/pearnly_core/pearnly_core/`，`erp/` = `apps/pearnly_erp_portal/pearnly_erp_portal/`，`control/` = `apps/pearnly_control/pearnly_control/`。
> Frappe 原生行为对照锁定版本 **16.33.0**（`docs/p1/01-version-matrix.md:11`），源码取自官方仓库同名标签：`frappe/permissions.py`、`frappe/core/page/permission_manager/permission_manager.py`、`frappe/core/doctype/user/user.json`、`frappe/core/doctype/user/user.py`。

## 0. 需求原文与理解

- 用户原话（12-15，经主会话转述）：
  - 「cowork这边新增的用户，只能看到自己的操作记录……一个事务所一个租户，然后租户自由给他们下发账号，cc，cowork都是独立的账户登录使用，数据隔离，主租户可以看全部」
  - 「当初是不是定了一条：也可以选择这个员工是否看到所有数据……不知道是没做还是什么」
  - 「cowork这边没有公司隔离……没有公司选项，也不能建公司」
  - 「cowork这边添加用户时怎么没有权限管理，erp那边有……主租户是最高权限，可以给任意用户勾选是否是管理员岗位，但是管理员岗位添加员工时，不可以让下级是管理员……这套架构不是统一的吗」
  - 「管理按主租户添加的权限看数据，员工按管理员添加的权限看数据，就是层层权限管控嘛，能用官方原生自带的就用」
  - 「最好都用官方原生的管理系统，不要我们自己设计，我觉得官方的是最完善且因该都满足我们条件的」
- 用户已定：
  - ① **Cowork 老员工上线后也只看自己的**，不自动勾「看全部」。
  - ② **盘点不分人**。
- 理解：
  - 三层：**主账号**（开户那个号，最高）→ **管理员**（主账号勾了「团队管理」的人）→ **员工**。
  - 每一层只能按上一层给的范围看数据、往下发权限：功能、公司（ERP）/ 可用连接（Cowork）、看全部还是只看自己的。
  - 管理员不能再设管理员，也不能动主账号。
  - Cowork 员工和管理员默认只看自己的记录，主账号看全部。
  - Cowork 不做公司隔离，账套能不能用仍由连接名单管。
- **ERP 存量也只看自己的**（用户 12-15：「erp老员工按权限只能看自己的」，覆盖 12-04 的 ERP 默认看全部）：ERP 与 Cowork 口径统一，「看全部记录」两边都默认不勾、迁移不给任何人勾。上线当天的表现与必须跨人的既有规则见 14.1。
- 不在范围：
  - 记住的规则（供应商对科目、账套记法、公司规则 / 笔记）仍按账套共享。
  - 同事电脑代写保持现状。
  - 盘点、任务看板的可见范围不变。
  - 不做产品内转让主账号，不做「转交记录」，不改 DMS。

## 1. 核实结果：现状

### 1.1 Cowork「谁能看到谁的」

- 有功能的人能看到全所所有人的识别记录、待处理、复核、对账、报税草稿、首页流水，还能改、删别人的。
- 定时任务和读回按连接名单。
- 已经按人的只有：CC 对话、代录任务、引导运行、直写计划、通知、上传查重。
- 逐入口依据见附表 A。

### 1.2 12-04「只看自己的」做没做

- **ERP 做了判断，没给管理员入口**：
  - 判断在 `erp/access/guard.py:82-95` 的 `own_only`（`dfbfdb023`）：读原生 DocPerm，本人各角色在这张表上的读权限全部是 If Owner 才只看自己的。
  - 勾选只能在原生「角色权限管理」页里做，而这页的接口全是 `frappe.only_for("System Manager")`（`permission_manager.py:31,81,117,146,163,180,187,193`）。
  - 租户管理员按设计拿不到 System Manager：开户时临时给、随后拿走（`core/provisioning.py:206,288-289`），`core/desk/permissions.py:27-41` 也拦再加。
  - 而且 If Owner 是按**岗位**勾的，不是按人。用户截图里「没看到」，和代码一致。
- **Cowork 没做**：`apps/pearnly_cowork`、`core/assistant`、`core/express_operator` 里没有 `own_only` / `if_owner`，Cowork 各 DocType 的 JSON 也没有 If Owner。
- 12-04 另两条在 Cowork 也没落地：
  - 「同事未确认的收单不进别人待录」：没做（`cowork/companies/pending.py:478-492`、`cowork/assistant/operator_source.py:81-87` 都不看 owner）。
  - 「LINE 卡片只给本人点」：服务端不核本人（`cowork/push/application/card_save.py:57-61,152-156`）。

### 1.3 团队管理两边为什么不一样

- **Cowork 没有「公司」勾选**：有意的。09-26 定了不做公司隔离（`docs/work/2026-09-26-cowork-frontend.md:134`，`cowork/access/scope.py:1-7`）。
- **Cowork 没有「团队管理」勾选**：漏做的，查不到用户说过不要。
  - 09-26 第六批照 ERP 搭团队页时，只照抄了当天的业务功能清单（`cowork/access/menu.py:3-4,19-28`），团队页写死成只有 `Cowork Admin` 能进（`cowork/team/service.py:35-42`；记录 `:203`）。
  - ERP 早在 09-24 就把「团队管理」「公司」做成了菜单勾选项（`erp/access/menu.py:37-38`，`erp/hooks.py:410-411`）。
- **ERP 勾「团队管理」的实际效果**：拿到角色 `ERP Menu team`，带出能力 `team.manage`（`erp/access/menu.py:37`、`erp/access/rules.py:139-142`），**不是管理员**：
  - 拿不到 `ERP Admin`（`erp/team/service.py:190-208`），也不会因此拥有全部功能（全功能只对 `ERP Admin` 成立，`rules.admin_held:128-136`；11-15「管理员全勾、不可改」说的就是它）。
  - 能做的：加人、改岗位、重置密码、停用（`erp/team/service.py:256,357,403,428,481,522`）。
  - 已有限制：
    - 公司只能发自己可见范围内的，而且不许留空（`_clean_companies:490-503`）；
    - 只能管公司授权全落在自己范围内的员工（`_in_scope:225-238`）；
    - 改不了任何 `ERP Admin` 那一行，包括主账号（`_in_scope:231-232`）。
  - **两个漏洞**（服务端不拦）：
    - 能给别人发自己没有的功能（`_clean_roles` 只核本站可发不可发，不核授予者本人有没有）；
    - 能再给别人发「团队管理」（`assignable_roles:172-187`）。
- **有没有主账号和普通管理员之分**：站点上没有。
  - 只有产品管理员角色，开户时发给 `account_email`（`control/provisioning.py:625-635`）。
  - 「主账号是谁」只记在控制面：`Pearnly Issue.account_email`、`control/assistant_entry/registry.py:17-21` 的 `owner_email`。
  - 正式租户是否都只有一个产品管理员：**不知道**。本窗口不连生产，施工前需只读核对。

## 2. 方案总则：以 Frappe 原生权限体系为主体

### 2.1 需求 → 原生哪项满足（对照表）

| # | 需求 | 原生哪项 | 能否直接满足 |
| --- | --- | --- | --- |
| 1 | 员工按勾选的功能看菜单、用接口 | Role + Has Role + DocPerm；页面挂 Role | **满足**（现状即如此） |
| 2 | 员工只看自己的记录 | DocPerm 的 **If Owner**。`get_role_permissions` 在本人各角色只有 If Owner 的读时，把读限定为 `doc.owner = 本人`（`frappe/permissions.py:317-337`）；`get_list` 自动加 owner 条件，`has_permission` 单条拒绝 | **满足**。条件：Cowork 的读路径要走原生链路（`get_list` / `frappe.has_permission`）。现在多处用 `get_all`、裸 SQL 或 `ignore_permissions`，原生判定被绕过（见 3.2），要改成走原生，或取原生 `get_role_permissions` 的结果加条件，不另写判定 |
| 3 | 管理员给某人勾「看全部」 | 新 Role「看全部记录」，在记录表上给**不带** If Owner 的读。原生规则：任一角色给了不带 If Owner 的读，就看全部（同上 `:317-318`） | **满足** |
| 4 | 主账号看全部 | 主账号角色（`Cowork Admin` / `ERP Admin`）在记录表上给不带 If Owner 的读 | **满足**，可去掉 ERP `own_only` 里另写的「管理员放行」 |
| 5 | ERP 按公司限制 | **User Permission**（`allow = ERP Company`，现状，`erp/team/service.py:469-518`） | **满足** |
| 6 | Cowork 按可用连接限制 | 原生 User Permission 是「按人限制到这几个值，没设就全部可见」。现有连接名单是「按连接：这条只给名单上的人，那条全所可用」（ADR-021，`cowork/connections/access.py:87-104`），两者语义不同 | **不能原样满足**。保留现有连接名单，团队对话框写同一份名单（第 4 节）；硬换成 User Permission，没设限制的人会突然看到全部连接 |
| 7 | 记录算谁的 | 框架字段 `owner`：插入时为当前用户。LINE、文件夹任务、CC、自动推送都先切成对应账号再写（`cowork/line/intake.py:48-53`、`cowork/folder_intake/pump.py:184-190`、`cowork/push/automation/sweep.py:85-91`） | **满足** |
| 8 | 盘点不分人 | 盘点各表不勾 If Owner | **满足** |
| 9 | 岗位模板（一键给一组权限） | **Role Profile**（`user.py:263-278`） | 原生有，**本次不用**：用户是按人逐项勾功能，加一层模板反而多一处要对齐的东西 |
| 10 | 租户管理员自己给人勾权限 | 原生入口是 User 表单的角色勾选和「角色权限管理」页。User 只有 System Manager 能写（`user.json` 的 permissions），权限页只给 System Manager | **不满足**：只有把框架超管给租户，原生入口才能用，而超管能改系统设置、看全部账号，不能给（`core/desk/permissions.py:27-34`）。**最小补法**：沿用现有团队管理页（产品页），它在服务端写的仍是原生 Has Role / User Permission 记录 |
| 11 | 主账号与管理员之分 | 原生没有这个概念 | **不满足**。**最小补法**：用两个原生角色表达（主账号角色 + 「团队管理」角色）。「只有主账号能发 / 摘团队管理」这条规则挂在原生 `User` 的 `validate` 钩子（`doc_events`）上，即扩展现有的 `core/desk/permissions.guard_user_roles`，它已经在拦「不许发 System Manager」 |
| 12 | 授予不得超出授予者 | 原生没有「委派管理」：谁能写 User，谁就能发任意角色 | **不满足**。**最小补法**：同上，挂在 `User.validate`；公司部分挂在 `User Permission.validate`。判据是一个纯函数（`core/team_policy.py`），不另建权限表 |
| 13 | 管理员只能管自己范围内的人、不能动主账号和别的管理员 | 原生没有 | **不满足**。**最小补法**：同一钩子；团队页接口先调同一判据给出友好报错 |
| 14 | 主账号换人 / 丢失 | 原生没有 | 不在产品里做：控制面改 `account_email` 并调换角色（现有换号路径 `control/account/repool.py:192`），忘了密码走 Keycloak 原生找回 |

一句话：**数据怎么隔离，全部用原生（Role、If Owner、User Permission）；谁能给谁发权限，原生只有 System Manager 一刀切，所以要补一个纯函数判据，挂在原生 User / User Permission 的保存钩子上**。不新建权限表，不另写一套「能不能看」的判定。

### 2.2 不能写成「原生做得到」的地方

- Cowork 现在多数列表不经原生链路（见 3.2）。光勾 If Owner 不会自动生效，必须逐个改成走 `get_list` / `has_permission`，或用原生 `get_role_permissions` 的结果加条件。这是施工的主要工作量。
- 机器通道（同事电脑代写，`cowork/companion/http_auth.py:316` 以配对签发人身份进来）如果用原生读识别记录，会被原生 If Owner 挡住。这条路要保持服务端按连接名单核，不经原生读权限（验收第 6 条）。
- 只能用 Push / Folder Intake / Readback 等服务接口读、原生一律拒绝的表（`cowork/hooks.py:292-423`），没有可勾的 DocPerm 行。这些表的「只看自己的」开关统一取**识别记录表**上原生 If Owner 的结果，再按各表的 owner 列过滤。开关仍来自原生，过滤条件写在服务层。

## 3. Cowork 只看自己的记录：怎么落

### 3.1 原生配置（迁移补丁，幂等，用现有 `core/provisioning._grant`，它不会冲掉 If Owner，见 `core/provisioning.py:336-343`）

- 新建原生 Role「看全部记录」（`Cowork All Records`），在团队管理功能目录里登记（`cowork/access/menu.py`）。
- 记录类表上，功能角色的读改成 **If Owner**：
  - `Cowork OCR History`、`Cowork OCR Batch`、`Cowork Source File`
  - 银行 / 收入对账、`Cowork VAT Check`、`Cowork Tax Draft`
  - 首页流水所在的 `Pearnly OCR Record` 里 Cowork 角色那几行
- `Cowork All Records` 和 `Cowork Admin` 在这些表上给不带 If Owner 的读。
- 盘点各表、主档、公司资料、笔记 / 规则、看板：不动。

### 3.2 读路径改成走原生（不另写判定）

- 已经经原生链路的，勾了 If Owner 即自动生效：
  - 工作台、计数、待处理，以及 CC 的 `list_documents` / `push_results` / `pending`、引导卡、代录来源。它们都经 `frappe.get_list` 加 `scope.history_query`（`cowork/access/scope.py:171-176`、`cowork/companies/pending.py:478`）。
  - 单条读的原生 `has_permission` 先判 DocPerm（含 If Owner），再走 `history_permission`。
- 不经原生链路的，要逐个改：
  - `storage.read` / `update_pages` / `removal`（`cowork/history/storage.py:238-244,331,378`、`cowork/history/removal.py:54-67`）。
  - `roundtrip`（`cowork/roundtrip/service.py:37-48`）、`files.access.full_allowed`（`cowork/files/access.py:108-124`）、`require_batch`（`cowork/ocr/execution/access.py:11-18`）。
  - 对账（`cowork/reconciliation/recon_tasks.py:85`、`cowork/reconciliation/vat_check_service.py:121`）、报税（`cowork/tax/service.py:327,355`）、读回（`cowork/readback/service.py:571`）。
  - 定时任务（`cowork/folder_intake/rules.py:633,796`）、首页流水（`core/billing_www.py:112`）。
  - 改法：能换成 `get_list` 的换；裸 SQL 用原生 `get_role_permissions(meta)["if_owner"]["read"]` 决定是否加 `owner = 本人`。
  - ERP 的 `guard.own_only` 同样改成读这个原生结果（逻辑等价），上移到 `core`，两个产品共用。
- 归属列：
  - 一律用原生 `owner`，ERP 收银两表仍按 `cashier`（`erp/access/guard.py:99-107`，不变）。
  - 文件夹任务的票 owner 是任务负责人；负责人会随「谁最后保存 / 启用」漂移（`cowork/folder_intake/rules.py:366,557`），改为保存时保留原负责人。
- 顺手补 12-04 的两条：
  - 代录、直写的可选单只取本人的；看全部的人只是能看，不会进自己的待录。
  - LINE 卡片「保存 / 取消」只认上传人。
- 识别记录保存时关掉原生 `list_update`（`notify_update=False`）。

### 3.3 上线当天（用户已定：老员工也只看自己的）

- 迁移补丁**不给任何人**勾「看全部记录」。上线后，Cowork 现有员工（含将来的管理员）**只看得到自己上传、自己发起的记录**，同事的单从工作台、待处理、CC 查询里消失。数据没删，主账号照常看全部。
- 管理员怎么一次性给需要的人勾上：
  - 在团队管理里逐人打开、勾「看全部记录」、保存，原生角色立即生效（`frappe.clear_cache(user=…)`，同现有改岗位做法）。
  - 每个事务所员工通常是个位数，逐人勾即可，不另做批量工具。
- 建议上线前由我们只读列出各正式 Cowork 租户的员工名单给用户，要谁看全部，上线时一并勾好（只是替主账号点勾，不改口径）。
- 存量归属：`owner` 都可靠（各来源都先切成对应账号再写）。唯一例外是文件夹任务的历史票，可能已因负责人漂移记在「最后改任务的人」名下，不回填。

## 4. 三层管理员：怎么落（ERP 与 Cowork 同一做法）

| 层 | 原生表达 | 谁能给 |
| --- | --- | --- |
| 主账号 | 产品管理员角色 `ERP Admin` / `Cowork Admin`（现有） | 只有开户 / 控制面；产品里谁都发不了、摘不了 |
| 管理员 | 「团队管理」菜单角色：ERP 用现有的 `ERP Menu team`，Cowork 新增 `Cowork Team` | 只有主账号能勾 / 取消 |
| 员工 | 功能角色 + `看全部记录` + 公司（ERP，User Permission）/ 可用连接（Cowork，连接名单） | 主账号或管理员 |

- **判据**：`core/team_policy.py`，纯函数，挂在原生 `User.validate`（扩展 `core/desk/permissions.guard_user_roles`）和 `User Permission.validate` 上。团队页接口先调同一函数，给出友好报错。判四件事：
  1. 发出去的功能角色（含「看全部记录」）都在授予者本人持有的范围内。主账号视为持有本租户已开通的全部（沿用 `erp/access/rules.admin_held`）。
  2. 公司（ERP）/ 可用连接（Cowork）是授予者自己的子集（ERP `_clean_companies` 的子集判断上移）。
  3. 「团队管理」角色只有主账号能发、能摘；产品管理员角色谁都发不了（现有）。
  4. 能管的对象：不是主账号，也不是别的管理员（除非自己是主账号），并且对方现有授权全落在自己范围内（ERP `_in_scope` 推广）。停用、重置密码、改姓名走同一判据。
- **数据范围随层级**：主账号看全部；管理员和员工一样按被勾的范围看，管理员没被勾「看全部记录」也只看自己的。
- **Cowork 团队页**：
  - 放开给「团队管理」角色。
  - 「用户菜单」组加「团队管理」一项（同 ERP）。
  - 在 ERP「公司」那一格的位置放原生 MultiCheck「可用连接」，写进现有连接名单（仍只经 `cowork/connections/service.py` 的 `set_members`）。管理员只看得到自己在名单上的连接；「全所可用」的连接不出现在这颗勾选里。
- **ERP 团队页**：
  - 补两个漏洞（发不了自己没有的功能、不能再发团队管理）。
  - 加「看全部记录」，默认不勾（用户 12-15），属第 14 节第 7 步。
- **存量**：
  - 现有产品管理员即主账号。
  - ERP 已勾「团队管理」的人归为管理员，新规则在下次保存时判，已发出去的不自动回收（第 12 节第 4 条）。
  - Cowork 无存量管理员。
- **Keycloak / 开户**：不变。权限全在站点原生角色里，Keycloak 只管身份（`erp/team/service.py:136-160`）；开户仍只给开户账号发产品管理员角色。

## 5. 上下游数据

- Express / MR.ERP 写入不变：推送记录 `actor` 为发起人（`cowork/push/application/service.py:53`），执行电脑另记（`cowork/push/native/service.py:675`）。
- 同事代写：派活仍按连接名单与在线电脑（`cowork/companion/pool.py:4-19`）。风险见 2.2，验收第 6 条。
- 导出跟随各自列表范围；`export_facts` 回执列沿用 12-04「单据看得到，回执就填」。
- CC 桌面版载荷不变。DMS 不涉及。

## 6. 入口

- 网页（电脑 / 窄屏同一后端）、CC 网页版与桌面版、LINE 都经服务端同一判定。
- LINE 没有查记录类菜单（`cowork/line/menu.py:36-59`），只补卡片本人校验。
- 相机不涉及。

## 7. 共用件与连带回归

- `check-impact` 命中：
  - `[auto] erp.page.team`、`[auto] cowork.page.team`
  - `[manual] erp.company-menu`、`[manual] shared.navigation`（含团队页菜单权限）、`[manual] shared.shell-gate`
- 动了共用层：`core/team_policy.py`、`core/desk/permissions.py`、`core/billing_www.py`、ERP `own_only` 上移。合入前要在生产镜像跑候选离线检查；新共用件补进 `scripts/impact/shared-parts.toml`。

## 8. 存储与成本

- 无新增文件或外部调用，无新增固定月费。
- 识别记录表加组合索引（`owner, modified`），保证员工列表仍按索引只取 20 行（参考 `cowork/access/scope.py:211-214`）。

## 9. 删除、停用、追溯

- 删除口径不变：能删的范围随能看的范围收窄。
- 员工停用 / 离职：记录原样保留、归属不变，主账号照常看全部。要人接手，就给接手人勾「看全部记录」。不做「转交」。
- 主账号换人：控制面处理（2.1 第 14 条）。

## 10. 文案与官方 UI

- **新增**：
  - 「看全部记录」：看全部记录 / ดูรายการทั้งหมด / See all records / すべての記録を表示。
  - Cowork「团队管理」勾选项：沿用共用词条 `nav.team`，不新写。
  - Cowork「可用连接」标题：沿用连接页现有词条；没有才新增四语，施工时跑 `scripts/check-copy.py`。
- **改已有文案**：无。
- 组件：沿用团队页的原生 Dialog / MultiCheck / Check，无自定义样式。

## 11. 测试与验收

- **单元 / 离线**：
  - 照搬 `tests/test_erp_record_scope.py`，按产品参数化：默认只看自己 / 勾看全部看全部 / 主账号看全部 / 单条读改删被拒 / 计数与列表一致 / 迁移不冲掉 If Owner。
  - 新增授予判据用例：超范围功能、超范围公司或连接、发团队管理、改主账号、改别的管理员，都被拒；绕过团队页直接保存 User，也被钩子拒。
- **测试站逐入口**（testcowork，主账号 + 管理员 A + 员工 B、C）：
  1. B、C 各在网页、LINE、CC 传一张；B 的工作台、待处理、CC「查单据」只见自己的；主账号见全部。
  2. 给 C 勾「看全部记录」，C 立刻看到 B 的；取消后再看不到。
  3. B 打开 C 的单据链接，出原生无权限页。
  4. LINE：伪造 postback 点别人的卡片，被拒。
  5. 定时任务：B 建的 C 看不到；主账号改 B 的任务，负责人仍是 B。
  6. **同事代写**：B 发起代录，派到 C 的电脑（C 没勾看全部），写入成功、读回一致。
  7. 代录可选单：看全部的人代录时，候选里没有同事没确认的单。
  8. 对账、报税草稿、读回、首页流水各点一遍；盘点仍全员可见。
  9. 三层：主账号给 A 勾团队管理 + 录入；A 加人时只看得到录入；伪造请求发对账 / 团队管理 / 看全部被拒；A 改不了主账号和另一个管理员；A 只在连接 P 名单上，给人勾连接 Q 被拒。
  10. ERP（第 7 步）：团队对话框「看全部记录」默认不勾；老员工只看自己录的；勾上后看全部；结班、往班里收款仍本人 + 主账号；漏洞两条回归。
- **用户要亲自看**：两个团队对话框（截图），以及 B、C 两号工作台对比截图。

## 12. 已定事项（12-15）

| # | 事项 | 结论 | 谁定 |
| --- | --- | --- | --- |
| 1 | Cowork 老员工上线后 | 也只看自己的，不自动勾「看全部记录」 | 用户 |
| 2 | 盘点分不分人 | 不分 | 用户 |
| 3 | 管理员能管哪些员工 | 对方授权全落在管理员自己范围内的人，不论谁建的 | 主会话 |
| 4 | ERP 已勾「团队管理」的号 | 先只读列名单（附录 B）再定是否收窄；已发出的不自动回收 | 主会话 |
| 5 | 推进方式 | 纳入主线、逐步做，不急和当前批次一起，每车能带多少带多少；尽量用官方原生；界面沿用现有「添加 / 编辑用户」对话框 | 用户 |
| 6 | ERP 老员工 | 也按权限只看自己的，「看全部记录」默认不勾、迁移不给任何人勾（覆盖 12-04 ERP 默认看全部） | 用户（12-15） |

已定、不再问：规则共享、代写不变、主账号看全部、不做转交与产品内转让主账号。

## 13. 工作量与排期（机器耗时）

| 步骤 | 内容 | 耗时 |
| --- | --- | --- |
| 1 | 原生配置与迁移：两个新角色、If Owner 补丁、目录与词条、`own_only` 上移改读原生 | 约 1.5 小时 |
| 2 | Cowork 读路径改走原生（3.2 各处）+ 负责人不漂移 + LINE 卡片 + 代录可选单 + `list_update` + 索引 | 约 3 小时 |
| 3 | 三层：`core/team_policy.py` + User / User Permission 钩子 + 两团队服务接入（含 ERP 两漏洞）+ Cowork 团队页放开、团队管理项、可用连接勾选 | 约 4 小时 |
| 4 | 测试与闸门：单测约 1.5 小时；全闸门 + 候选离线约 1.5 小时 | 约 3 小时 |
| 5 | 测试站逐入口与同事代写真机（第 11 节 1–9） | 约 2.5 小时 |
| 6 | code-review medium 与修正 | 约 1 小时 |

- **第一车**（步骤 1–6）合计约 **15 小时**。
- **第 7 步**：ERP「看全部记录」。ERP 记录表功能角色改 If Owner、迁移不给任何人勾（老员工也只看自己的）、收款补上同一开关、回归采购 / 销售 / 收银 / 收款 / CC 待处理。约 **5.5 小时**。
- **总计约 19–20 小时**。
- 按用户定的推进方式，实际按第 14 节分 7 步上车（每步各跑闸门，合计约 30 小时）。
- 和在途几车（第二车、同税号多档、识别）只共碰 `cowork/assistant/tools.py`，本方案原则上不改它。但因为动了共用层、要测同事代写真机，**不挤进今天的车**，等它们合入后从最新 main 单独开。


## 14. 分步上车（用户 12-15 定：纳入主线、逐步做，每车能带多少带多少）

> 每一步都能单独合入、单独上线，上线后自洽，不留半截；界面只在现有「添加 / 编辑用户」对话框里加勾选项，不另做页面。
> 机器耗时 = 写代码 + 单测 + 本步闸门（含共用层候选离线）+ 测试站，不含排车等待。拆成 7 步后每步都要各跑一遍闸门，所以合计比第 13 节一次做完多约 8 小时。

| 步 | 改什么 | 依赖 | 上线后用户看到什么 | 机器耗时 | 要不要真机 | 碰哪些共用件 |
| --- | --- | --- | --- | --- | --- | --- |
| **0** | 只读查名单（附录 B）：ERP 各租户勾了「团队管理」的号及其授权、每个租户有几个产品管理员、Cowork 各租户员工名单 | 无（主会话并入生产只读） | 没有 | 约 0.2 小时 | 不要 | 无 |
| **1** | ERP 团队服务堵两个漏洞：①发出去的功能不得超出授予者本人持有的；②「团队管理」只有主账号能发 / 摘。判据写成共用纯函数 `core/team_policy.py`（本步只给 ERP 团队服务调）；可勾清单按同一函数过滤 | 0 的名单与用户「是否收窄」的决定（已定：已发出的不回收） | ERP 的管理员（非主账号）打开「添加 / 编辑用户」时，只看得到自己有的功能，看不到「团队管理」；主账号无变化 | 约 3.5 小时 | 不要（testerp 测试站点验即可） | 新增 `core/team_policy.py`；`erp.page.team`；`shared.navigation`（团队页菜单权限） |
| **2** | 判据挂到原生钩子：`User.validate`（扩展 `core/desk/permissions.guard_user_roles`）与 `User Permission.validate` 调 `team_policy`，绕过团队页直接改账号也被拒；ERP「能管谁」改成「对方授权全落在自己范围内」（第 12 节已定）并上移到同一函数；并排除别的管理员：管理员不能停用、重置、改动另一个带「团队管理」的人（第 1 步 code-review 发现的原有问题，已记共享笔记「已知问题与结论.md」） | 1 | 没有（界面同第 1 步；只是绕路也挡住） | 约 4 小时 | 不要 | `core/desk/permissions.py`、`core/hooks.py`（User 钩子登记，`shared.page-head-declared`）；`erp.page.team`、`cowork.page.team`（Cowork 账号保存也经钩子，回归） |
| **3** | Cowork 补 12-04 两条：LINE 卡片「保存 / 取消」只认上传人；代录、直写的可选单只取本人的 | 无（可与 1、2 并行） | Cowork：别人的卡片点不动；代录候选里不再出现同事没确认的单 | 约 2.5 小时 | 要（LINE 卡片走测试官方号；代录一单真写） | `cowork/line/*`（LINE 共用通道 `pearnly_core.line` 不改）；`cc.assistant`（代录来源） |
| **4** | Cowork 三层：新增「团队管理」角色 `Cowork Team`；团队页放开给它；对话框「用户菜单」组加「团队管理」，在 ERP「公司」那格位置加「可用连接」MultiCheck（写现有连接名单，只经 `set_members`）；全部经 `team_policy` | 2 | Cowork 主账号能把人设为管理员；管理员能进团队管理、加员工，只能发自己有的功能和连接 | 约 4.5 小时 | 不要（testcowork 测试站点验） | `cowork.page.team`；`shared.navigation`；`core/team_policy.py`（加连接维度） |
| **5** | Cowork 只看自己的（识别记录一族）：新角色「看全部记录」进对话框；If Owner 迁移补丁（不给任何人勾，用户已定）；`own_only` 上移到 `core` 改读原生 `get_role_permissions`（ERP 调用点改转调，行为不变）；工作台、计数、待处理、单条读 / 改 / 删、往返单、原件、识别批次、CC 查询 / 引导卡 / 代录来源、首页识别流水改走原生；关 `list_update`；加 `(owner, modified)` 索引 | 4（对话框里「看全部」的授予要受管理员范围限制）；3 | Cowork 员工（含老员工、管理员）只看得到自己的票据、识别结果和首页流水；主账号看全部；管理员可在对话框给人勾「看全部记录」 | 约 7 小时 | **要**：同事电脑代写（测试机两台电脑，第 11 节第 6 条）、LINE / CC 三个来源各一张 | `core/billing_www.py`（`shared.home.*`）；ERP `guard`（`erp.page.purchase` / `sales` / `cashier` / `pos-*` 回归）；`cowork.page.intake`、`cowork.intake.viewer`、`cowork.page.home`、`cc.assistant` |
| **6** | Cowork 只看自己的（其余记录）：银行 / 收入对账、销项税核查、报税草稿、读回、文件夹定时任务（含负责人不随改任务漂移）按同一原生开关收窄 | 5 | Cowork 员工的对账、报税草稿、读回、定时任务也只看自己的；主账号与勾了看全部的人不变 | 约 4 小时 | 要（定时任务在测试机跑一轮） | `cowork.page.recon-*`；`cc.assistant`（对账 / 报税 / 定时任务工具）；盘点不动 |
| **7** | ERP「看全部记录」：同一个勾进 ERP 对话框，**默认不勾**；ERP 记录表功能角色改 If Owner、**迁移不给任何人勾**（用户 12-15：老员工也只看自己的）；收款（`ERP Collection`，11-14 起是「勾了收款看全部」、没接 `own_only`）接上同一开关；上线前按附录 B5 给用户圈「谁要看全部」 | 2、5（共用 `own_only` 已上移）；B5 名单 | ERP 员工上线当天只看得到自己录的采购 / 销售 / 收款单、自己的小票与班次、CC 待处理里自己的单（详见 14.1）；主账号看全部；勾了「看全部记录」的人看全部 | 约 5.5 小时 | 要（收银退货 / 作废、结班、CC 待处理、收款各一遍） | `erp.page.team` 与 ERP 采购 / 销售 / 收银 / 收款全部详情页；`cc.assistant` |

- 合计约 30 小时机器耗时（第 0 步除外）。
- 可并行：第 3 步与第 1、2 步互不依赖；第 7 步可排在第 5 步之后任何一车。
- 每步自洽的理由：
  - 第 1、2 步只收紧授予，不动看数据。
  - 第 4 步上线时，Cowork 还是「看全部」，多了管理员也不改变谁看到什么。
  - 第 5 步先收识别记录一族，对账等仍是原样「看全部」（属另一类记录，第 6 步收）。不会出现「列表看不到、详情还能看到」的半截：同一类记录的列表、单条、导出、CC 在同一步一起改。
- 文案：
  - 第 4 步：「团队管理」沿用 `nav.team`；「可用连接」沿用连接页词条，没有才新增四语。
  - 第 5 步：新增「看全部记录」四语。
  - 其余步无文案变化。

### 14.1 ERP 上线当天（第 7 步，用户 12-15 定老员工也只看自己的）

迁移不给任何人勾「看全部记录」，除主账号外，ERP 员工（含勾了「团队管理」的管理员）当天起的表现：

| 地方 | 表现 | 依据（现有判定点，第 7 步后 `own_only` 对员工默认为真） |
| --- | --- | --- |
| 采购单列表 / 详情 / CC 查单 | 只见自己录的（按 `owner`）；打开同事的单出原生无权限 | `erp/purchasing/access.py:28,36`、`erp/purchasing/records.py` |
| 销售单列表 / 详情 | 同上 | `erp/sales/access.py:29,37`、`erp/sales/records.py:110` |
| 收银小票列表、退货、作废 | 只见、只能退 / 作废自己收的（按 `cashier`）；同事收的单当作不存在 | `erp/cashier/sales.py:288,366,400,497` |
| 班次列表 / 查看 | 只见自己的班 | `erp/cashier/shifts.py:123-126,297` |
| 收款 | 现在不分人（11-14），第 7 步接上同一开关后只见自己录的 | `erp/collection/service.py`（目前无 `own_only` 调用） |
| CC 待处理 / 代录可选单 / 写账前核对 | 只见自己录的 | `erp/express/pending.py:234`、`erp/express/operator.py:59,285`、`erp/express/cc_tools.py:113,597`、`erp/express/precheck.py` |
| 库存余额、收发存、出入库 / 调拨 / 调整单、盘点 | **不变，全员可见**（余额与报表是汇总数；盘点不分人，与 Cowork 同口径；出入库单现在也没接 `own_only`） | `erp/access/guard.py:99-107` 的 `SCOPE_FIELDS` 只含收银两表；库存域无调用点 |
| 打印班次汇总 | 不变（打印取数不按人） | `erp/printing/context.py:366`（`summary(own_only=False)`） |

**必须跨人的既有规则，逐条核**（12-04 `dfbfdb023` 提交说明）：

1. 「cashier shift close stays with the drawer owner」：结班、往班里收款只限本人 + 主账号（`erp/cashier/shifts.py:110-118` 的 `_own_shift`，判 `rules.ADMIN_ROLES`），**仍成立**，且与只看自己不冲突。注意：「团队管理」管理员不在 `ADMIN_ROLES`，代结同事的班仍不行（现状如此）。
2. 「CC pending and search no longer narrow stock and cashier documents to the entering user」：库存单不按人，**仍成立**。收银单在 CC 里随 `own_only` 只见本人的，与网页一致。
3. 「Cowork export fills ERP receipts whoever pushed」：Cowork 导出回执列不分推送人，**仍成立**，导出范围随 Cowork 自己的列表收窄。
4. **会变的跨人场景**（如实写出）：
   - 顾客拿 A 收银员卖的小票来退货，B 收银员看不到这张单、退不了。需要代退的收银员，要由主账号或管理员勾「看全部记录」。
   - 同理，同事录的采购 / 销售单出错，没勾看全部的人看不到也改不了。
   - 这些是「只看自己的」的直接后果，不另做例外，靠勾「看全部记录」解决。

建议上线前按附录 B5 把各租户员工名单给用户圈一遍，要看全部的当天一起勾好。

## 15. 权限架构：七步之后的阶段二至四（12-15 用户定：按官方原生做完整，11-14「不分看 / 写两级」可推翻）

> 起因：岳父（Express / MR.ERP 老用户）的两条要求。一是每个 USER 对哪些菜单的数据能查看、新增、修改、删除、复核、审核、审批；二是每个 USER 能访问哪些部门、分店、仓库、ORDER、项目的数据。
> 用户 12-15：「先把原生的做出来，到时候岳父要改什么再说吧，最起码我们要满足这些东西」「没有这类主档就加呗……纳入主线一步步推进，一批批上线，又不急」。
> 原生行为对照锁定版本 Frappe **16.33.0** 源码（官方仓库同名标签）。ERPNext 主档字段形状取官方 erpnext `v16.63.0`，与锁定的 ERPNext 16.34.1 之间的字段差异**没有比对**。

### 15.0 底座事实（决定「原生」指什么）

- 镜像基于官方 `frappe/erpnext:v16.34.1`（`infrastructure/images/frappe.Dockerfile:3-4`），bench 里有 ERPNext 代码。但**租户站点只装 Frappe + 我们的 App，不装 ERPNext**：
  - `infrastructure/production/site-step.py:389-397`：只装请求的 App，用户 2026-09-21 不要 ERPNext；
  - `apps/pearnly_erp_portal/pearnly_erp_portal/product_manifest.py:24`：must_not「默认安装 ERPNext 全套业务」；
  - `apps/pearnly_core/pearnly_core/hooks.py:355-363`。
- 所以「原生」只指 **Frappe 框架**：Role / DocPerm（含 If Owner）/ User Permission / Workflow / Workflow Action / Role Profile。
- 部门、项目、分店、仓库、成本中心这些主档 **Frappe 框架没有，ERPNext 有**：
  - Frappe 16.33.0 全部 310 个 DocType 里一个都没有；
  - ERPNext 里 Department 在 `setup/`，Project 在 `projects/`，Branch 在 `setup/`，Warehouse 在 `stock/`，Cost Center 在 `accounts/`。
  - 我们参照 ERPNext 的字段形状在自有 App 里建，不引入整个 ERPNext。

| 维度 | ERPNext 形状（参照） | 我们现在 |
| --- | --- | --- |
| Department | 树形（`parent_department`、`is_group`、lft / rgt），必带 `company`，`disabled` | 无主档 |
| Project | `project_name`、`status`、`is_active`、`department`、`company`（必填）、`users` 子表 | 无主档 |
| Branch | 只有 `branch` 一个字段，不挂公司 | 无组织分店主档（见 15.3.2） |
| Warehouse | 树形，必带 `company`，`disabled` | 有 `ERP Warehouse`（带 `company` 与库位子表） |
| Cost Center | 树形，必带 `company` | 无 |

### 15.1 原生能力核实（Frappe 16.33.0）

- **DocPerm 权限位**（`frappe/core/doctype/docperm/docperm.json`）：read、write、create、delete、submit、cancel、amend、report、export、import、print、email、share、select、if_owner、permlevel（另有 v16 新增的 mask，作用未核实）。
  - **submit / cancel / amend 只对 `is_submittable` 的表有效**：保存权限时就拒绝（`doctype.py:1920-1924`），运行时置 0（`permissions.py:248-249`）。
  - **我们 ERP 的单据全部 `is_submittable=0`**，状态是自己的 `status`（draft / submitted / void 等）。所以原生「提交 / 作废」位对我们**用不上**，除非把单据改成原生可提交，那是大改，见 15.2。
- **If Owner 按动作分别生效**：`get_role_permissions` 对每个 ptype 单独算 if_owner（`permissions.py:309-334`），可以做到「看全部、只改自己的」。
- **User Permission**：
  - 没设即不限（`permissions.py:357-360,383,433-434`）；
  - 同一类设多个值是「其中任一」（`query.py:1508-1516`）；
  - 不同链接字段之间是「并且」（`query.py:1598`）；
  - 树形表默认连下级一起放行，勾 `hide_descendants` 不带下级（`user_permission.py:136-139`）；
  - 链接字段为空默认放行，系统设置 `apply_strict_user_permissions` 打开后不放行（`permissions.py:366-378,430`）。
  - 列表过滤在 `frappe/database/query.py:1471-1609`，单条在 `permissions.py:351-478`。
- **Workflow**（`frappe/model/workflow.py`）：
  - **不要求表可提交**：全部状态 `doc_status=0` 时，每次转移都是 `save`（`:207-208`）。
  - 转移有：允许的岗位（一个 Role）、`allow_self_approval`（默认 1）、`condition`。`condition` 用 `safe_eval` 求值，可以写金额条件，也可以调 `frappe.db.get_value` 查库（`:81-101`）。
  - `get_transitions` / `apply_workflow` / `bulk_workflow_approval` 都是 whitelisted（`:44,119,314`）。
  - 普通保存也会校验转移，绕不过（`document.py:839,890-898`）。
  - **按钮只在标准 Form 视图自动出现**（`form/workflow.js:99-130`）。我们的自拼 Desk 页要自己调 `get_transitions` / `apply_workflow` 画按钮。
  - **Workflow Action**：给下一步有权的岗位建待办，可发邮件审批（`workflow_action.py:92-128,374-391`）。
- **Role Profile**：一组角色的模板。用户保存时，角色改成所有档案的并集，**档案外的角色会被移除**（`user.py:263-278`）。
- **Module Profile**：屏蔽模块，只管可见。

### 15.2 阶段二：动作级（查看 / 新增 / 修改 / 删除，另加「写入账本」「作废」）

**原生怎么表达**：DocPerm 是**按岗位**给权限位的，所以按人分动作 = 给人发不同的岗位。

- 每个功能拆出可选的动作岗位：`<功能> 查看` / `新增` / `修改` / `删除`。
- 现有的功能岗位 = 全部动作，默认仍是「勾了功能就全能做」。
- 对话框里功能那一勾可以展开，四个动作单独勾；四个全勾就等于原来的功能岗位。
- 一个人持有多个岗位，权限取并集（原生规则），所以只勾「查看」= 只读。

**「写入账本」「作废」怎么对应**：

- 原生的 submit / cancel 要表可提交，我们的单据不是，**用不了**（15.1）。
- **写入 Express / MR.ERP**：单独一个动作岗位「写入账本」（原生 Role）。判定放在写账共用入口（ERP `express/push.py:124 queue` → `:477 send`；MR.ERP `mrerp/push.py:78`；收款 `collection/service.py:924 release`；Cowork `push/application/service.py:1086 submit`）。这是我们的判定点，挂的是原生 Role。
- **作废**：建议并进「修改」（作废是改状态并留痕）。要单独管，就再加一个「作废」岗位，判定放在各域的 void 函数。
- 改成原生可提交（`is_submittable=1`、docstatus）就能直接用原生 submit / cancel 位，但要动全部单据状态机与存量数据，**不建议**。

**生效前提（与第 5–7 步的关系）**：

- 我们的服务层大多用 `get_all` / 裸 SQL / `ignore_permissions`，再按自己的能力码判（ERP `guard.has`），原生 DocPerm 的 create / write / delete 位现在**不起作用**。
- 每类记录要先「接回原生权限链路」：读走 `get_list` / `has_permission(doctype, "read")`，写、删前调 `frappe.has_permission(doctype, "write"|"delete", doc)`。
- 第 5–7 步本来就要把读路径接回原生，**建议在那几步里顺带把写 / 删也改成原生判定**（同一批函数，每类约多 1 小时）。这样阶段二只剩「建岗位 + 对话框 + 迁移」。

| 小步 | 改什么 | 依赖 | 上线后用户看到什么 | 机器耗时 | 真机 | 共用件 |
| --- | --- | --- | --- | --- | --- | --- |
| 2.1 | ERP 余下各域（库存、收银、收款、主档）的写 / 删判定改调原生 `has_permission`；Cowork 对账、报税同理 | 5、6、7 | 没有（权限位与现在一致） | 约 8 小时 | 不要 | ERP `guard`、各域服务 |
| 2.2 | 建动作岗位 + DocPerm 位（`access/setup.sync_roles`，经 `provisioning._grant`），迁移让现有功能岗位持有者不变 | 2.1 | 没有 | 约 3 小时 | 不要 | `core/provisioning.py` |
| 2.3 | 对话框：功能可展开成四个动作勾 + 「写入账本」；`grants` 的 roles 维自然覆盖（管理员只能发自己有的动作） | 2.2、第 4 步 | 管理员能给某人只开「查看」或「新增但不能删」 | 约 4 小时 | 要（各域点一遍按钮的显隐与拒绝） | `erp.page.team`、`cowork.page.team` |
| 2.4 | 「写入账本」在各写账入口判定；被拒时的状态与文案 | 2.2 | 没勾「写入账本」的人能录单，但不能写进 Express / MR.ERP | 约 4 小时 | 要（网页、LINE、CC 各一单） | ERP `express/push.py`、`mrerp/push.py`、Cowork `push/application/service.py` |

阶段二合计约 19 小时。

### 15.3 阶段三：范围级（分店、仓库、部门、项目、ORDER）

通则：原生 User Permission（`allow = 主档表，for_value = 值`）。

- 单据上**有这个链接字段**，按它限定才生效；字段为空默认放行。
- 存量单据没有这个字段时，限定对它们不起作用。要么回填，要么打开严格模式，严格模式下空值也挡。
- 对话框在 ERP「公司」那颗 MultiCheck 旁边各加一颗。`grants` 加对应维度，用 `open_dims` 表达「没设即不限」。
- 服务层要走原生链路（阶段二的前提同样适用）。

#### 15.3.1 仓库（ERP）

- 主档 `ERP Warehouse` 已有（带 `company`）。带 `warehouse` 字段的单据：采购、销售（含行）、POS 小票、出入库（另有 `to_warehouse`）、盘点、库存余额 / 流水 / 期初、序列号、收银台、LINE 录入。
- 现在只按公司过滤（`inventory/warehouses.py:332 scope_filter`），不是 User Permission。
- 做法：对话框加「仓库」勾（列本人可见公司下的仓库），写 User Permission `allow=ERP Warehouse`；`scope_filter` 与列表改为同时认 User Permission。
- 默认：不勾 = 本公司全部仓库（同公司口径）。存量单据都有仓库，不用回填。
- Cowork：不涉及（Cowork 没有仓库维度；账套能不能用由连接名单管）。
- 约 6 小时，要真机（采购入库、POS、盘点各一单）。

#### 15.3.2 分店

- **ERP**：同一税号的分店在 ERP 里是**单独一条 `ERP Company`**，带 `branch` 字段。公司菜单「同名带分店号」，ERP 公司主档 `erp_company.json:73` 有 `branch`。
  - 所以「按分店限定」**已经由公司的 User Permission 做到**（团队对话框的「公司」勾）。
  - ERP 客户 / 供应商上的 `branch_no` 是对方的税务分店号，不是组织维度。
- **MR.ERP**：单据另有组织分店 `txtothcombrh`（`core/mrerp/masters.py:36-49`），我们写入时按默认取。
  - 它是否与我们的 `ERP Company` 分店一一对应，**未核实**。施工前要用 MR.ERP 专属测试账号只读核对。对应就沿用公司维度，不对应再建「分店」主档（参照 ERPNext Branch），从 MR.ERP 主档同步。
- **Express**：业务分店用公司的 `ORGNUM`（`docs/work/2026-09-27-express-branch.md`），就是 ERP 的公司分店，无需另建。
- **Cowork**：分店 = 连接 / 账套，已由连接名单管（第 4 步把它放进对话框）。
- 约 2 小时（核对 + 记录）；不对应时另加约 8 小时（主档同步 + 单据字段 + 勾选）。

#### 15.3.3 部门

> **暂缓**（用户 12-15 定「只记，不纳入主线，不开工，单独记一个文档」；讨论记录在本机 `~/pearnly-devtools/部门功能-讨论记录-1215.md`）。不随阶段三开工；下面的设计只作记录，阶段三工时已扣掉这一项。

**主档**：没有。Express 单据有 `DEPCOD`（APTRN、ARTRN、GLJNLIT、ISRUN、STCRD、STTRN、BKTRN），MR.ERP 有部门 `dept`。我们写入时现在都按「记住的 → 本机配置 → 单据簿默认」取（`express_rules/push/choices.py:296`、`account_rules.py:86-97`），**不问人**（11-12 D-1 决定）。

**建议**：同「公司、仓库」做法，**从账本同步，不另建一套**。

- 主档 `ERP Department`（参照 ERPNext Department 形状：名称、代码、`company`、停用；Express 部门不分级，先不做树形）。
- 从 Express 的部门表、MR.ERP 的部门清单（`core/mrerp/masters.py` 已能取）同步。Express 部门主档的表名**未核实**，施工前在测试账套只读确认。

**单据字段**：采购、销售、出入库、收款加 `department`（Link）。

- 收款已有 `department` 但是 Data 只读（`erp_collection.json:111`），改成 Link。
- 谁填：单据上可选，默认沿用现在的取值规则（单据簿默认 / 记住的），所以不增加录入步骤。
- **写回**：写 Express `DEPCOD`、MR.ERP `dept` 时取单据上的部门，代替现在的规则。
- **存量**：已写入 Express 的单据可以从回读的 `DEPCOD` 回填，没写入的留空；限定前要决定是否打开严格模式。

**限定**：User Permission `allow=ERP Department`。

**Cowork**：识别记录推 Express 时也写 `DEPCOD`（按同样规则），但 Cowork 没有部门维度；岳父的需求在 ERP 一侧，**Cowork 暂不做**。

| 小步 | 内容 | 依赖 | 耗时 |
| --- | --- | --- | --- |
| 3.3a | 主档与同步 | 无 | 约 5 小时 |
| 3.3b | 单据字段与默认、写回 | 3.3a | 约 7 小时 |
| 3.3c | 回填已写入单据 | 3.3b | 约 3 小时 |
| 3.3d | 对话框勾选 + User Permission + 各入口生效 | 3.3b、阶段二 2.1 | 约 5 小时 |

合计约 20 小时，3.3b、3.3d 要真机（写一单核 `DEPCOD`）。

#### 15.3.4 项目 / 工程

**主档**：没有。

- MR.ERP 单据有工程 `job`（`txtothsuborder_h` / `txtsuborderd[]`），我们写入时按默认取。
- Express 的工程 `JOBCOD` 只在总账分录明细（GLJNLIT）里，我们**现在不写**，只在修复比对时读（`companion` 的 `express_repair.py`）。Express 工程主档的表名**未核实**。

**建议**：主档 `ERP Project`（参照 ERPNext Project：名称、代码、`company`、状态 / 启用；`users` 子表不做，由 User Permission 表达谁能看），从 MR.ERP 工程清单、Express 工程表同步。

**单据字段**：采购、销售、出入库加 `project`（Link），可选、默认空。

- 写回 MR.ERP `job`；写回 Express 要在分录明细写 `JOBCOD`。这会改 Express 写入（照写、自动补齐都要回归），**量级大，单列一步**。
- 存量为空。

**限定**：User Permission `allow=ERP Project`。Cowork 暂不做。

| 小步 | 内容 | 耗时 |
| --- | --- | --- |
| 3.4a | 主档与同步 | 约 5 小时 |
| 3.4b | 单据字段 + MR.ERP 写回 | 约 6 小时 |
| 3.4c | Express 分录 `JOBCOD` 写回 | 约 10 小时，真机必做 |
| 3.4d | 勾选 + User Permission | 约 4 小时 |

合计约 25 小时。

#### 15.3.5 ORDER

岳父原话「哪些 ORDER」有两种读法，**原文含义不确定**：

1. **单据类型**（采购、销售、出入库……）：由功能 + 动作（阶段二）管，不另做。
2. **具体某几张单 / 某个订单号**：原生是 DocShare（把单据分享给某人）或对订单表设 User Permission。
   - 我们**没有订单表**（ERP 10-28 删了采购订单类型）。
   - Cowork 现在主动拒绝 DocShare（`cowork/access/scope.py` 的 `reject_share`），ERP 的列表也不经 share 路径。
   - 要做需先有订单主档，量级同项目。

建议先按读法 1 落地，读法 2 等岳父给出场景再评估（不阻塞）。

#### 15.3.6 成本中心

岳父没提。Express `COSCOD` 只在分录明细，不做。

### 15.4 阶段四：审批（复核 / 审核 / 批准，只出方案与量级）

**原生**：Workflow，挂在我们的单据表上。

- 表不可提交也能用，状态全设 `doc_status=0`，状态字段用原生 `workflow_state`。
- 状态示例：草稿 → 待复核 → 待批准 → 已批准 / 退回。
- 转移的 `allowed` 岗位：复核员、审批员，可以是阶段二的动作岗位，也可以是新的审批岗位。
- `allow_self_approval=0`。
- `condition` 写金额，例如 `doc.grand_total > 50000` 才走批准，否则复核后直接已批准。
- 待办用原生 Workflow Action。不发邮件：本租户不接邮件通道，`send_email_alert` 关。

**卡在写账之前**：写账共用入口先判「这张单是否已批准（或这类单不需要审批）」，没批准就停在「待批准」，不进写账队列。

- ERP：`express/push.py:124 queue`、`mrerp/push.py:78 queue`、收款 `collection/service.py:924 release`（收款已有一道人工确认，衔接进同一状态）。
- Cowork：`push/application/service.py:1086 submit`。现在 `native/service.reserve` 已支持 `prepared` 状态（`:276`），`confirm`（`:534`）前就是天然的批准点。
- 同一个判定由两边各自的入口调，判据放共用层（`core`），产品只声明哪类单要审批。

**按钮**：我们是自拼 Desk 页，原生工作流按钮不会自动出现。单据详情页调 `frappe.model.workflow.get_transitions` 画按钮，点击调 `apply_workflow`。列表加「待批准」筛选（原生 `workflow_state` 字段）。批量批准用原生 `bulk_workflow_approval`。

**各入口怎么认「待批准」**：

- **网页**：详情页按钮；列表状态列。
- **LINE 卡片**：录入人看到状态「待批准」。审批人不推 LINE 消息（LINE 只 reply 不 push 的规矩），在网页 / CC 的待办里批。
- **CC 引导 / 直写 / 代录**：写账前同一判定。未批准的单在引导卡上停在「待批准」，不进直写；代录候选排除未批准的单。CC 待处理给审批人列「待你批准」（Workflow Action）。
- **文件夹与定时任务**：识别后的单进入「待批准」，自动推送巡检（Cowork `automation/sweep.py`、`folder_intake/push.py`）跳过未批准的单。

**与三层权限衔接**：

- 员工交 → 管理员批：转移 `allowed` = 「团队管理」岗位。
- 管理员交 → 主账号批：转移的 `condition` 查交单人是否持有「团队管理」岗位，是则只给主账号岗位。`condition` 可调 `frappe.db.get_value`（15.1），原生能表达。
- 主账号自己交：`allow_self_approval` 按需。
- 管理员只能批自己数据范围内的单：Workflow 本身先做读权限检查（`get_transitions` 先 `has_permission`），范围由阶段三的 User Permission 管。

**新增状态词「待批准」**：与「状态词统一」的口径冲突，要用户定（第 12 节之外的新问题）。

**量级**：

| 内容 | 耗时 |
| --- | --- |
| 共用判定与 Workflow 定义 | 约 6 小时 |
| ERP 各单据状态字段与按钮 | 约 10 小时 |
| 写账入口闸 | 约 6 小时 |
| LINE / CC / 定时各入口 | 约 10 小时 |
| Cowork 同步做 | 约 8 小时 |
| 真机 | 约 6 小时 |

合计约 45 小时，可拆成「先 ERP 采购一类单走通，再按类推开」。

### 15.5 回头审前七步：会被阶段二至四推翻或返工的地方（已改设计）

1. **「只看自己的」要按动作分**：原生 If Owner 对每个 ptype 单独算（15.1）。阶段二后可能出现「看全部、只改自己的」。
   - **改**：第 5 步上移到 `core` 的 `own_only(doctype, user, ptype="read")` 带上动作参数，读原生 `get_role_permissions(meta)["if_owner"][ptype]`。第 5–7 步的写 / 删路径传 `"write"` / `"delete"`。
2. **第 5–7 步顺带把写 / 删接回原生判定**（15.2「生效前提」）：否则阶段二要把同一批函数再改一遍。每步多约 1 小时：第 5 步约 8 小时，第 6 步约 5 小时，第 7 步约 6.5 小时。
3. **「看全部记录」现在是一个全局岗位**：阶段二可能要按功能分（看全部采购、只看自己的销售）。
   - **定**：第 5、7 步仍先做一个全局岗位（界面最简），岗位名带产品前缀。
   - 阶段二若要按功能分，迁移把全局岗位换成「每个功能的看全部」并逐人映射，迁移脚本可确定、无歧义，返工约 2 小时，不推翻。
4. **对话框布局**：
   - 现在：组 → 功能（MultiCheck）。
   - 阶段二要「功能可展开成动作」，阶段三要多几颗范围勾选。
   - **定**：第 4 步起，范围类勾选（公司 / 可用连接 / 仓库 / 部门 / 项目）都放在功能区下面，同一排版（原生 MultiCheck + 搜索），「看全部记录」放在范围区第一项。
   - 阶段二的动作勾用每个功能一行的原生 MultiCheck（查看 / 新增 / 修改 / 删除 / 写入账本），默认折叠。
   - 不另做页面，不推翻已有布局。
5. **授予判据**：已在第 1 步改成按维度（本提交，`core/desk/grants.py`），阶段二的动作岗位（roles 维）、阶段三的范围（companies / warehouses / departments / projects 维，`open_dims`）都不改签名。
6. **迁移补丁**：一律经 `provisioning._grant`（按表、岗位、层级找已有行，不冲掉 If Owner），阶段二的动作岗位同一路径，不返工。
7. **Role Profile**：原生保存用户时会用档案覆盖角色（15.1）。我们对话框直接写 Has Role，**不用 Role Profile**，否则管理员勾的单项会被档案冲掉。第 1–7 步不受影响，记下以免后来误用。

### 15.6 总对照表：岳父的七个动作 + 五种范围

| 岳父要的 | 官方原生 | 我们现在 | 在哪一步落地 |
| --- | --- | --- | --- |
| 查看 | DocPerm read（+ If Owner 只看自己的） | 勾功能即看本公司全部（ERP）/ 全所（Cowork） | 第 5–7 步（只看自己 / 看全部）；阶段二 2.3（只读岗位） |
| 新增 | DocPerm create | 勾功能即可 | 阶段二 2.1–2.3 |
| 修改 | DocPerm write | 勾功能即可 | 阶段二 2.1–2.3 |
| 删除 | DocPerm delete | 勾功能即可（已写账的不能删） | 阶段二 2.1–2.3 |
| 复核 | Workflow 状态 + 转移（按岗位） | 无（ERP 收款有一道人工确认） | 阶段四 |
| 审核 | 同上 | 无 | 阶段四 |
| 审批 | 同上，`condition` 写金额；Workflow Action 待办 | 无（采购单有 `approval_status` 字段但无逻辑） | 阶段四 |
| （写入账本） | 原生 submit 需可提交表，**用不上** | 勾功能即可 | 阶段二 2.4，用 Role 表达、在写账入口判 |
| 部门 | User Permission（ERPNext 有 Department，**Frappe 框架没有**） | 无主档；Express `DEPCOD` / MR.ERP `dept` 按规则写 | 暂缓（用户 12-15 定，见 15.3.3），不随阶段三开工 |
| 分店 | User Permission（ERPNext 有 Branch） | ERP 分店即一条公司，已由公司 User Permission 管；MR.ERP 组织分店对应关系未核实 | 已有；阶段三 3.2 核对 |
| 仓库 | User Permission（ERPNext 有 Warehouse） | 有主档；只按公司过滤 | 阶段三 3.1 |
| ORDER | 读法 1 = 功能 / 动作；读法 2 = DocShare 或订单表的 User Permission | 无订单表；Cowork 拒绝 DocShare | 读法 1 随阶段二；读法 2 待场景 |
| 项目 | User Permission（ERPNext 有 Project） | 无主档；MR.ERP `job` 按默认写，Express `JOBCOD` 不写 | 阶段三 3.4 |

原生做不到、要补的（前文已列）：

- 授予不得超出授予者；
- 主账号与管理员之分；
- 租户管理员够不着原生权限页；
- 「写入账本」不能用原生 submit；
- 审批按钮要在自拼页里自己画。

### 15.7 总量级（机器耗时）

| 部分 | 耗时 |
| --- | --- |
| 第 1–7 步 | 约 33 小时（含 15.5 第 2 条每步多出的约 3 小时） |
| 阶段二 | 约 19 小时 |
| 阶段三 | 约 35 小时（分店核对 2、仓库 6、项目 25；分店若要另建主档再加约 8；部门约 20 小时暂缓，不计入） |
| 阶段四 | 约 45 小时 |

合计约 130 小时（部门暂缓后）。都可以按小步单独上线、一车一车带。

## 附录 B：第 0 步只读查询（各租户库各跑一次，只 SELECT）

```sql
-- B1 每个租户的产品管理员（主账号候选；应只有 1 个）
SELECT hr.parent AS user, u.enabled, hr.role
FROM `tabHas Role` hr JOIN `tabUser` u ON u.name = hr.parent
WHERE hr.parenttype = 'User' AND hr.role IN ('ERP Admin', 'Cowork Admin')
ORDER BY hr.role, hr.parent;

-- B2 ERP：勾了「团队管理」的号（非主账号），连同他持有的全部 ERP 角色与公司授权
SELECT u.name AS user, u.enabled,
       (SELECT GROUP_CONCAT(r.role ORDER BY r.role SEPARATOR ', ') FROM `tabHas Role` r
         WHERE r.parent = u.name AND r.parenttype = 'User' AND r.role LIKE 'ERP %') AS roles,
       (SELECT GROUP_CONCAT(p.for_value ORDER BY p.for_value SEPARATOR ', ') FROM `tabUser Permission` p
         WHERE p.user = u.name AND p.allow = 'ERP Company') AS companies
FROM `tabUser` u
WHERE EXISTS (SELECT 1 FROM `tabHas Role` t WHERE t.parent = u.name AND t.parenttype = 'User' AND t.role = 'ERP Menu team')
  AND NOT EXISTS (SELECT 1 FROM `tabHas Role` a WHERE a.parent = u.name AND a.parenttype = 'User'
                  AND a.role IN ('ERP Admin', 'System Manager'))
ORDER BY u.name;

-- B3 ERP：这些号已经发出去的、超出他本人范围的授权（用于判断收窄的影响面；本查询只看他们管得到的员工）
-- 施工前按 B2 结果逐个人工比对即可，人数通常是个位数，不写成通用 SQL。

-- B4 Cowork：员工名单（第 5 步上线前给用户圈「谁要看全部」）
SELECT u.name AS user, u.full_name, u.enabled,
       (SELECT GROUP_CONCAT(r.role ORDER BY r.role SEPARATOR ', ') FROM `tabHas Role` r
         WHERE r.parent = u.name AND r.parenttype = 'User' AND r.role LIKE 'Cowork %') AS roles
FROM `tabUser` u
WHERE u.name NOT IN ('Administrator', 'Guest')
  AND EXISTS (SELECT 1 FROM `tabHas Role` t WHERE t.parent = u.name AND t.parenttype = 'User' AND t.role LIKE 'Cowork %')
ORDER BY u.enabled DESC, u.name;

-- B5 ERP：员工名单（第 7 步上线前给用户圈「谁要看全部」），带岗位与公司
SELECT u.name AS user, u.full_name, u.enabled,
       (SELECT GROUP_CONCAT(r.role ORDER BY r.role SEPARATOR ', ') FROM `tabHas Role` r
         WHERE r.parent = u.name AND r.parenttype = 'User' AND r.role LIKE 'ERP %') AS roles,
       (SELECT GROUP_CONCAT(p.for_value ORDER BY p.for_value SEPARATOR ', ') FROM `tabUser Permission` p
         WHERE p.user = u.name AND p.allow = 'ERP Company') AS companies
FROM `tabUser` u
WHERE u.name NOT IN ('Administrator', 'Guest')
  AND EXISTS (SELECT 1 FROM `tabHas Role` t WHERE t.parent = u.name AND t.parenttype = 'User' AND t.role LIKE 'ERP %')
  AND NOT EXISTS (SELECT 1 FROM `tabHas Role` a WHERE a.parent = u.name AND a.parenttype = 'User'
                  AND a.role IN ('ERP Admin', 'System Manager'))
ORDER BY u.enabled DESC, u.name;
```

查询只读，不写库；按「别 exec 进生产数据库容器」的规矩，由主会话走已有的只读通道执行。

## 附表 A：Cowork 现状「谁能看到谁的」（逐入口）

| 入口 | 现状 | 依据 |
| --- | --- | --- |
| 录入工作台列表、总数、按归属读 | 全员可见 | `cowork/history/api.py:95,166,76`；`get_list` 只经 `cowork/access/scope.py:171-176` → `_scope_query` `:208-221`（注释写明「不按人过滤」） |
| 单条详情 / 复核 / 保存 / 完成 | 全员可见，有录入功能就能改任何人的 | `cowork/history/storage.py:238-244,331,378`；`scope.history_permission:165-169` |
| 勾选删除 | 有录入功能就能删任何人的（已推的跳过） | `cowork/history/removal.py:54-67` |
| 识别批次、原件 | 全员可见（原件：上传人直接放行，其他人页数全覆盖即可看） | `cowork/ocr/execution/access.py:11-18`；`cowork/files/access.py:108-124` |
| 往返单导出 | 全员可见 | `cowork/roundtrip/service.py:37-48` |
| 待处理列表 / 计数 / 侧栏月份 | 全员可见 | `cowork/companies/pending.py:473-492,575,598,607` |
| 早上待处理汇总通知 | 已按人（推送发起人，没推过的找上传人） | `cowork/companies/pending.py:621-623,669-700` |
| 对账列表 / 详情 / 导出 / 删除 | 全员可见（有对应角色） | `cowork/reconciliation/recon_tasks.py:79-104`、`vat_check_service.py:117-144`、`bank_recon_service.py:1318-1328` |
| 盘点列表 / 详情 / 导出 | 全员可见（注释「No per-user company filter」） | `cowork/stocktake/upload.py:117-132`、`stocktake/access.py:38-50` |
| 报税草稿 | 全员可见（`ignore_permissions`） | `cowork/tax/service.py:315-355` |
| 读回读取 / 月度状态 | 按连接名单 | `cowork/readback/service.py:200-220,549-577` |
| 文件夹定时任务列表 / 运行记录 / 启停删 | 按连接名单（不看负责人） | `cowork/folder_intake/rules.py:43-56,587-600,626-665,793-799` |
| 推送记录列表 / 单条 | 按连接名单 + Push Log 角色（实际只有管理员） | `cowork/push/application/service.py:997,1263`；`cowork/connections/service.py:716-730` |
| 主档、公司资料、笔记 / 规则 | 全员可见（共享，不改） | `cowork/companies/service.py:398-405`、`companies/notes.py:31` |
| 任务看板 | 按看板成员 / 可见范围 | `cowork/work/access.py:150-159` |
| 首页识别流水 | 全员可见 | `core/billing_www.py:112` |
| LINE 上传 | 记到绑定账号名下，卡片只发本人 | `cowork/line/handlers.py:187`、`line/intake.py:38-53,163-176` |
| LINE 卡片「保存 / 取消」 | **服务端只核权限，不核是不是本人** | `cowork/line/handlers.py:134-142` → `push/application/card_save.py:57-61,152-156` |
| CC 对话 / 引导运行 / 直写计划 / 代录任务 | 已按人 | 见上 |
| CC 查询工具（`cowork_list_documents` / `push_results` / `pending` / `document_detail` / `recognition_results` / `recon_*` / `stocktake_list` / `vat_draft`…） | 全员可见（公司对话里只按公司 + 连接名单收窄） | `cowork/assistant/tools.py:587-649,1871,2476-2484,5842-5850`；`company_tools.py:326-333` |
| 引导卡（待处理 / 单据卡）、代录可选单 | 全员可见 | `cowork/assistant/guided/pending.py:102-157`；`assistant/operator_source.py:81-87` |
| 实时刷新 | 全部按人推（`user=`）；只有识别记录保存时 Frappe 原生 `list_update` 没关 | `cowork/history/push_state.py:26-33`；`history/storage.py`（没设 `notify_update=False`） |
| 桌面版本地缓存 | 对话只有本人的；写账台账按连接（会有同事单的任务号） | `companion/src/companion/task_journal.py:25-26`、`folder_store.py:1-25` |

## 收尾记录

- 本窗口只写本评估与一屏摘要（`~/pearnly-devtools/cowork-own-records-1215/一屏摘要.md`），没改产品代码，没连测试机和生产。Frappe 原生行为读的是官方仓库 `v16.33.0` 标签的源码。
