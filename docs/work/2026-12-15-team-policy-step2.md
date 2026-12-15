# 权限层级第 2 步：判据挂到原生保存、「能管谁」上移（2026-12-15）

评估与分步计划见 [评估](2026-12-15-cowork-own-records-评估.md) 第 4、12、14 节；本步是第 14 节第 2 步。第 1 步记录见 [第 1 步](2026-12-15-team-policy-step1.md)。
分支 `pearnly/team-policy-step2`，基线 `origin/main` `3f2dff1fc`（第 1 步合入后）。

## 改什么

- **共用判据**
  - `apps/pearnly_core/pearnly_core/desk/grants.py` 加纯函数 `manages`：授予者能不能管这个人。
    - 主账号谁都管不了；授予者是主账号就能管其余所有人。
    - 对方持有只留给主账号发的值（别的管理员的「团队管理」）就管不了。
    - 其余每一维，对方的值都要全落在授予者能发的范围内。「为空即不限」的维度（公司）里对方为空也管不了：不限比任何指定公司都宽，以后新增的公司也会自动归他（原 `_in_scope` 的口径）。
  - 新增 `apps/pearnly_core/pearnly_core/desk/team_policy.py`：取数并挂到原生保存上。
    - `User.validate`（经现有 `desk/permissions.guard_user_roles`，新建账号也判）：非主账号改别人的账号，要求自己是管理员、对方在自己能管的范围内（看保存前的状态）、角色只新增自己能发的。
    - `User Permission` 的 `validate` / `on_trash`：非主账号只能给自己能管的人写自己范围内的值；自己的范围不能自己改（删掉自己的一条等于放宽自己）；没声明的 allow 表一律不许非主账号写。
    - 不判：主账号、平台账号（`Administrator`，开户、迁移、补丁都用它）、`Guest`、安装 / 迁移 / 补丁中、本人保存自己的个人页（原有规则：角色原样还原）。
- **产品自己声明**（ADR-009）：`hooks.py` 里 `pearnly_team_policy`。
  - ERP：`apps/pearnly_erp_portal/pearnly_erp_portal/team/policy.py`。功能角色与公司（`ERP Company` 的 User Permission，没设 = 不限）两维；主账号 = `ERP Admin` / `System Manager`；管理员 = 「团队管理」，只有主账号能发。
  - Cowork：`apps/pearnly_cowork/pearnly_cowork/team/policy.py`。只有功能角色一维，没有非主账号的管理员（第 4 步再加），所以别人的账号只有主账号能改，绕开团队页也一样。
  - DMS：不声明，不受影响。
- **ERP 团队服务**（`team/service.py`）改用同一套：
  - `_grantable`、`_clean_companies` 读 `team_policy.scope()` 的范围（公司那维原来读 `company.allowed_companies()`，值相同）。
  - `_in_scope` 改为 `team_policy.manages`：管理员只能管授权全落在自己范围内的人（主会话 12-15 第 12 节第 3 条），不管别的管理员。停用、重置密码、改姓名、改岗位、改公司都经 `_employee` → `_in_scope`。
  - 名单不显示范围外的人：主账号看得到全部（主账号那行锁定，原样）；管理员只看得到能管的人和自己（锁定，不能自己改自己）。
  - `_member_roles` 改名 `member_roles`（ERP 声明要用）；没有别的调用方。
- 文案：不新增。被拒沿用已有的 `Not permitted`。

## 行为变化（对线上已有的号）

- 管理员之间不能再互相停用 / 重置 / 改动，名单里也看不到别的管理员。第 1 步按线上形状核对过：一个租户有 3 个、另一个租户有 6 个管理员，原来互相改得了，本步后只有主账号能改他们。
- 管理员不再能管身上带着自己没有的岗位的员工。线上形状：有一个租户的管理员没有「收款员」，带「收款员」的 1 个员工本步后只有主账号能改（第 1 步时是「能改、收款员原样保留」）。其余三个租户的管理员持有全部岗位，不受影响。
- 主账号：行为不变。
- 第 1 步「范围外的存量原样保留」现在只对「功能被关掉的岗位」还有意义：带范围外有效岗位的人本步起管理员根本管不了。

## 同类核对：哪些入口改账号

| 入口 | 本步 |
| --- | --- |
| ERP 团队页：添加 / 编辑 / 批量停用启用 / 重置密码 / 公司 | 经 `_employee` → `team_policy.manages`；保存经原生钩子再判一次 |
| Cowork 团队页 | 只有 Cowork 管理员能进（原样）；保存经原生钩子，主账号不判，行为不变 |
| 原生 User 表单 / 原生 User Permission | 产品站点上非超管本来就打不开别人的 User、写不了 User Permission（`user_permission` 钩子、`restrict_platform_permissions`）；本步在保存层再挡一次，带 `ignore_permissions` 的代码路径也挡 |
| 开户、迁移（`provisioning`、`access/setup.migrate_members`、各补丁） | `Administrator` 或安装 / 迁移中，不判 |
| CC 里改成员的工具 | 无（全仓搜五个团队服务函数，只有团队页调用） |
| 别处写别人的 User | 全仓搜 `get_doc("User"` / `"doctype": "User"`：只有团队服务、开户、迁移、补丁、DMS 花名册（DMS 不声明）；`workspace.apply_to_new_user` 用 `db.set_value`，不触发钩子 |

## 检查与验证

（施工中，跑完补）
