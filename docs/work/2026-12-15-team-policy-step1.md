# 权限层级第 1 步：ERP 团队管理堵两个漏洞（2026-12-15）

评估与分步计划见 [评估](2026-12-15-cowork-own-records-评估.md) 第 4、14 节；本步是第 14 节的第 1 步。分支 `pearnly/team-policy-step1`，基线 `origin/main` `c1aa854dd`。

## 改什么

- **共用判据** `apps/pearnly_core/pearnly_core/desk/grants.py`：纯函数，不依赖框架与 IO。
  - `grantable`：授予者能发哪些角色。主账号（产品管理员 / 平台账号）能发全部可发角色；勾了「团队管理」的管理员只能发自己持有的，发不了「团队管理」。
  - `merge`：一次保存后对方应有哪些角色、哪些被拒。范围内的按表单为准；范围外的存量原样保留；范围外又不是存量的就是新增越权，整次拒绝。
- **ERP 团队服务**（`apps/pearnly_erp_portal/pearnly_erp_portal/team/service.py`）：
  - `_clean_roles` 改经 `grants`：入参由「对方已有的菜单角色」改成「对方全部角色」，判据在函数内分清。
  - `role_catalog` 每项多一个 `grantable`。
- **ERP 团队页**（`public/desk/team.js`）：对话框只画 `grantable` 的岗位；名单那一列仍按全目录显示岗位名。前端过滤只是呈现，服务端 `_clean_roles` 为准。
- 登记：
  - 共用件 `team-grants`（`scripts/impact/shared-parts.toml`），入口 `erp.page.team` 补上调用方 `team/service.py`；
  - 产品地图 `erp.desk.pearnly-team` 加单测 `tests/test_team_grants.py`。
- 文案：不新增。被拒沿用已有的 `Not permitted`。

## 存量超范围授权怎么处理（主会话 12-15：已发出的不自动回收）

- 管理员编辑一个身上带着自己范围外岗位的员工：表单里看不到那些岗位，保存后**原样保留**，表单照常存得下。旧页面缓存把它们原样提交回来，也不算新增。
- 别人身上已有的「团队管理」，管理员保存时摘不掉、也不报错；只有主账号能摘。
- 管理员本人（以前被发了超出主账号意图的岗位）不受本步影响：本步只管「他能发什么」，不收回他自己身上的。
- 只拦新增：管理员给人勾自己没有的岗位，或勾「团队管理」，服务端整次拒绝，对方岗位不变。
- 主账号：行为与改动前完全相同（`grantable` 对主账号返回全部可发角色，`merge` 只留功能已关掉的菜单角色，与原 `retained` 一致）。
- 单测：
  - `tests/test_team_grants.py` 覆盖上述各条（离线）；
  - 实站用例 `apps/pearnly_erp_portal/pearnly_erp_portal/access/test_entry_permissions.py::test_delegated_manager_grants_only_own_roles_and_never_team`。

## 同类核对：哪些入口改岗位

| 入口 | 是否改岗位 | 本步 |
| --- | --- | --- |
| 添加用户 `api_add_member` → `add_member` | 是 | 经 `_clean_roles` → `grants` |
| 编辑用户 `api_set_member_roles` → `set_member_roles` | 是 | 同上 |
| 批量停用 / 启用 `api_set_member_active`（`team.js:78,299`） | 否 | 不变（能管谁按 `_employee` / `_in_scope`，第 2 步统一） |
| 重置密码 `api_set_member_password` | 否 | 不变 |
| 公司 `set_member_companies` | 否（只改 User Permission，已有子集校验 `_clean_companies`） | 不变 |
| CC 里改成员的工具 | 无 | 全仓搜 `add_member` / `set_member_roles` / `set_member_active` / `set_member_password` / `set_member_companies`，只有团队页调用；ERP CC 不做团队（产品地图 `erp.desk.pearnly-team` 的 `cc_na`） |
| 原生 User 表单 | 产品站点上非超管改不了别人的 User（`core/desk/permissions.user_permission`），不是绕路 | 第 2 步把判据挂到 `User.validate` |

**Cowork 团队服务**（`apps/pearnly_cowork/pearnly_cowork/team/service.py`）：本步未改，不导入 `grants`、不调 ERP 团队服务，行为不变。只有 Cowork Admin 能进，没有「团队管理」这一层，那是第 4 步的事。

## 检查与验证

- `python3 scripts/check-architecture.py`：PASS（0 violations）。
- `python3 scripts/check-impact.py`：登记完整（67 个共用件、228 个入口）。命中 `team-grants` → `erp.page.team`，以及 `erp.company-menu`、`erp.line.binding`、`shared.navigation`、`shared.shell-gate`、`shared.team.members`。
- `python3 scripts/check-product-map.py`：一致。要跑的流程：`erp.team.actions`、`erp.team.add-member`、`erp.team.bulk-disable`、`erp.team.full-name`（本机 Flows 未跑，见下）。
- `python3 tests/test_team_grants.py`：10 条通过，已接进 `development.yml`。
- 全闸门 `gate.sh`（含 npm ci）：在 `ce7139659` 上 exit 0，324 项全过，无 FAIL。日志 `~/pearnly-devtools/team-policy-1215/gate.log`。
- 候选离线 `cand-local.sh offline`（生产镜像 `frappe@sha256:b27e0159…`）：在 `ce7139659` 上 120 组，LANE EXIT 0。
- **本机自有实验栈**（`MACLAB_STACK=pearnly-tp1`，ERP，端口 18995，挂本分支实时源码）：
  - 实站脚本 `~/pearnly-devtools/team-policy-1215/verify_step1.py` 8 项全过：
    1. 管理员可发只有采购；
    2. 发销售被拒；
    3. 发团队管理被拒；
    4. 编辑带销售的员工，销售保留；
    5. 再发团队管理被拒且不变；
    6. 存量团队管理摘不掉；
    7. 主账号全部可发；
    8. 主账号能摘团队管理。
  - 浏览器：以管理员登录团队页，「添加用户」对话框只出现「采购」一组，没有「团队管理」（截图 `~/pearnly-devtools/team-policy-1215/manager-add-dialog.jpg`）。在页面里直接调 `api_add_member`（销售）和 `api_set_member_roles`（加团队管理），都回 403 `ไม่ได้รับอนุญาต`。
  - 主账号的页面没在浏览器点，服务端第 7、8 项已覆盖，改动对主账号走原路径。
  - `test_entry_permissions.py` 要求 POS 实验栈（`pearnly_erp_pos_lab`、`db_host=db`），本机 maclab 不满足，所以没跑原测试类；同样的断言用上面的脚本在 maclab 实站跑过。
- **code-review medium**：发现 3 条。
  - 已修 2 条：新用例、setUpClass 建号缺名（名为必填）。
  - 1 条原有问题记下：管理员仍能停用 / 重置 / 改动另一个管理员（`_in_scope` 只排除 ERP Admin），属第 2 步「能管谁」，本步不改。

## 合入前补齐（主会话 12-15 第 1 步合入回复）

### 检查绑定的提交与差异

全闸门、候选离线是在 `ce7139659` 上跑的。之后为过公开扫描，把提交改写成三个（`8303e5c81` 产品代码与测试、`9475cb3db` 本记录、`3b14768ec` 评估），内容与 `ce7139659` 相比只有两处文件差异：

- `apps/pearnly_erp_portal/pearnly_erp_portal/access/test_entry_permissions.py`：两行测试假密码末尾加 `# scan: fake` 注释（公开扫描「令牌赋值」规则的豁免写法），不改逻辑。
- 评估文档一处把 MR.ERP 测试账号名换成「专属测试账号」。

之后只改文档（本记录、评估第 14 节第 2 步、共享笔记），没碰产品代码与测试。

GitHub 上 Development checks、Candidate checks、Flows（受影响的 ERP 团队流程）由推送触发；Cowork 团队三条流程（`cowork.team.full-name` / `bulk-disable` / `actions`）另以 `gh workflow run flows.yml -f scope=flows` 手动触发。结果见回报。

### 共用件连带回归（`check-impact` 命中的入口，本机自有实验栈 pearnly-tp1，挂本分支源码）

| 入口 | 结果 | 怎么测的 |
| --- | --- | --- |
| `erp.page.team` | 通过 | 主账号：名单全显示，「添加用户」对话框出全部岗位（含团队管理），添加一个勾了团队管理 + 采购的用户成功，再编辑取消团队管理、保存，服务端回读只剩采购（截图 `owner-add-team-ticked.jpg`、`owner-edit-untick-team.jpg`）。管理员：对话框只出采购一组，看不到团队管理（`manager-add-dialog.jpg`）；页面里直接调接口越权 403 |
| `erp.company-menu` | 通过 | 主账号点侧栏标题 → 公司 → 列出全部公司，切换到另一家后标题刷新为该公司；管理员只授权一家，不出切换（原有口径）。公司不到 10 家，搜索框没测到 |
| `shared.navigation` | 通过 | 同一管理员账号，本分支源码与纯镜像（`live-off`，等同 main）下团队页侧栏逐项相同（只有「团队管理」与用户菜单）；采购页侧栏出采购组 |
| `shared.shell-gate` | 通过 | 管理员（无销售）直接打开 `/desk/pearnly-sales` → 原生「无权查看此页」 |
| `erp.line.binding` | 通过（服务端；真机没测到） | 本机没测到；在 testerp 点验（见下节）：员工挂一条假 LINE 绑定，没有 LINE 岗位的管理员编辑他，LINE 岗位与绑定都原样保留；主账号摘掉 LINE 后绑定变成已解绑、菜单重挂请求 1 次。没有真人 LINE 收发（这次没排三星），「解绑后再发消息提示未绑定」没测到 |
| `shared.team.members` | 部分（建号同步没测到） | 本机：新建成员能用初始密码登录（本地密码）。testerp：测试机上测试栈的控制面是本地账本副本，不接线上身份服务，建成员在「向身份服务建号」那步报「请稍后再试」——测试机上测不到，也就不会在线上身份服务留测试号；本步没改这段代码，改语言也没测到 |
| Flows `erp.team.*`、`cowork.team.*` | 见回报 | GitHub Flows |

### 同类核对

| 入口 | 结论 |
| --- | --- |
| ERP 团队页「添加用户」 | 本次一起修：经 `_clean_roles` → `grants` |
| ERP 团队页「编辑」（岗位） | 本次一起修：同上，范围外存量保留 |
| ERP 团队页批量停用 / 启用 | 已一致：不改岗位；「能管谁」照旧按 `_in_scope`，排除别的管理员属第 2 步（见已知） |
| ERP 重置密码 / 停用单人 | 已一致：同上 |
| ERP 公司勾选 | 已一致：已有子集校验（`_clean_companies`，管理员只能发自己可见的公司、不能留空）；第 2 步并进 `grants` 的 companies 维 |
| CC 里改成员的工具 | 没有：全仓只有团队页调成员接口；ERP CC 不做团队（产品地图 `cc_na`） |
| Cowork 团队服务 | 有意不同（本步不改）：只有主账号（Cowork Admin）能进团队页，没有「团队管理」这一层，不存在下放授权；第 4 步接入同一 `grants` |

### 「只勾了发不了的岗位 → 按无权限拒绝」能否在正常操作里碰到

对话框只画 `grantable` 的岗位，正常点不出来。唯一的前端情形是**页面过期**：管理员开着团队页时，主账号刚收走了他的某个岗位，他没刷新就在旧对话框里勾了那一项，保存会得到「无权限」。这是正确结果（他已经没有这个岗位），刷新后对话框就不再出现。其余只有绕过前端直接调接口才会碰到。

### 用线上存量形状核对（第 0 步只读名单，主会话 12-15 查；账号不进仓库，这里只写数量与形状）

- 名单：每个正式 ERP 站点的产品管理员都只有 1 个（测试站 testerp 2 个）。勾了「团队管理」且不是产品管理员的：nlt 1、polymer 1、vision 3、第四个站点 5。他们几乎持有全部功能岗位（含团队管理、公司），公司都是同一家（CO-00001）。
- 做法：用线上各人的岗位集合，按本分支 `grants` 逐个模拟「管理员打开别人、原样保存」（对话框只提交他能发、对方已有的岗位）。结果在本机 `~/pearnly-devtools/team-policy-1215/prod-shape-check.txt`，按序号，不含账号。
- 结论：
  - 4 个站点里，每个管理员对每个同事原样保存后，对方岗位**完全不变**，**没有一次被拒**，范围外的存量原样保留成立。
  - vision 3 个管理员之间互相编辑（第四个站点同理）：每次留下的范围外岗位只有对方身上的「团队管理」。新规则下他们**发不了也摘不掉**别人的「团队管理」，其余岗位照常能改。互相停用 / 重置仍可以，属第 2 步「能管谁」，已记已知。
  - polymer 那位没有「收款员」岗位的管理员：可发 21 项（少收款员和团队管理）。编辑一位持有收款员的员工时，收款员原样保留、表单照常存得下；他新发收款员会被拒（对话框里本来就不出这一项）。
  - 管理员自己身上的岗位不受本步影响。
  - 公司都是同一家、都明确指了公司，所以现有「能管谁」的公司子集判断对他们都成立，不会因为本步管不到原来能管的人。
- 用作参照的「可发岗位」取的是该站点在用岗位的并集（23 项），与线上 `assignable_roles()` 的实际值可能差没开通的功能。这只会让模拟里的「自己没有的」偏少，不影响上面的结论。

### 每个 ERP 站点 `tabCustom DocPerm` 里那 1 行 if_owner=1

是 `Contact`（联系人）表上 `All` 角色的那行。这是 Frappe 自带的标准权限（官方 `frappe/contacts/doctype/contact/contact.json` 的 permissions 里就有 `All` + If Owner，v16.33.0），在某次把 Contact 的标准权限复制成自定义权限时一并复制进来的，不是我们勾的。

- 与第 5–7 步无关：那几步只动我们的记录类表，不碰 Contact。
- `provisioning._grant` 按（表、岗位、层级）找已有行、不改 If Owner，迁移也不会动它。

### 测试站点验（testerp，测试机 1，主会话 12-15 排）

- 环境：`lab-start erp`（只切 testerp，不带 REFRESH），镜像 `b27e0159…`（核过：生产 ERP 容器正在跑的就是这一份，也是发布标记 `release-20261212-1649` 的镜像），源码挂本分支 `467e7df78`（容器里有 `desk/grants.py`、`team.js` 有 `dialog_roles`）。副本调度暂停、线上那份调度在切换期间暂停，`lab-stop` 后回读 resumed + enabled。
- 做法：容器里跑脚本 `~/pearnly-devtools/team-policy-1215/testerp_step1.py`，先以现有主账号、再以本次自建的测试管理员身份调用团队服务。管理员越权再从外网经 testerp 域名真发 HTTP（会话在副本里给测试号直接生成，没有输入任何密码），测试机前端访问日志里有这几条请求，证明是测试机处理的。LINE 菜单外呼、向身份服务建号只在脚本进程里截住（后者见上表原因）。
- 测试号：前缀 `tp1b8f1a` 的 2 个（`…mgr@example.test`：采购 + 团队管理；`…staff@example.test`：销售 + LINE），只在测试机副本里。

| 点验 | 结果 |
| --- | --- |
| ① 主账号：岗位目录 | 23 项全部可勾，含团队管理 |
| ① 主账号：给员工勾上 / 摘掉团队管理 | 都成功，摘掉后回读只剩销售 + LINE |
| ② 管理员：可勾的岗位 | 只有采购（经域名取团队页数据，岗位目录 23 项里只有采购可勾；对话框按这份数据只出可勾的） |
| ② 管理员：直调接口新增「销售」员工 / 新增「团队管理」员工 / 给员工加团队管理 | 三条都 403（经域名真发，测试机日志对得上）；没有建出任何号，员工岗位不变 |
| ② 管理员：原样保存员工（只勾采购） | 员工原有的销售、LINE 原样保留，加上采购 |
| ③ LINE：管理员编辑带 LINE 的员工 | LINE 绑定仍是有效（他摘不掉范围外的 LINE，也就不触发解绑） |
| ③ LINE：主账号摘掉 LINE | 绑定变成已解绑，菜单重挂请求 1 次 |
| ③ 建成员同步身份服务 | 没测到（测试栈控制面不接线上身份服务） |

- 收尾：两个测试号已停用；假 LINE 绑定、假身份行、会话都删了，回读都是 0；旧会话再请求返回 session_expired。之后 `lab-stop erp`：Cloudflare 上 testerp 的记录已删，1.1.1.1 解析回生产地址，直连生产 ping 200；测试机 CC 进程没动，连回生产；测试机上的临时脚本已删。
- 看到的另一处（原有，非本步引入）：管理员的团队名单按公司划范围，能看到同公司里持有他范围外岗位的员工（例如只有收银相关岗位的人）。「管理员能管哪些人」按评估放在第 2 步。

### 上线前必须补（主会话 12-15 按用户口径定；第 1 步已批准合入，排在第二车、取日志修复之后）

1. 真人 LINE 收发（`erp.line.binding`：解绑后再发消息提示未绑定）：并入下次三星真机。
2. 成员同步到登录系统（`shared.team.members`：团队页新建成员能登录、改语言）：测试机测试栈不接线上身份服务，只能在线上测试租户做，上线后走查。

### 已知、留到第 2 步

管理员能停用 / 重置 / 改动另一个管理员：已写进共享笔记「已知问题与结论.md」，并写进评估第 14 节第 2 步的范围。

## 已知、留到后续步

- 管理员能管另一个管理员：第 2 步（评估第 14 节）。
- 绕过团队页直接保存 User：产品站点上非超管本来就改不了别人的 User；挂原生 `User.validate` 是第 2 步。
