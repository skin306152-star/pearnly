# 权限层级第 4 步：Cowork 三层（2026-12-15）

评估见 [评估](2026-12-15-cowork-own-records-评估.md) 第 4、14 节；本步是第 14 节第 4 步，依赖第 2 步（共用判据挂到原生保存）。
分支 `pearnly/cowork-team-step4`，起点是第 2 步分支头 `cced42099`（第 2 步还没合入 main；它合入后本步变基到 main）。

## 改什么

- **新角色「团队管理」`Cowork Team`**（`access/menu.py`）：
  - 进功能目录（`team` → 团队管理页），由 `team.setup.sync_roles` 随迁移建（`OWN_ROLES`）；
  - 团队页权限放开给它（`hooks.py` `pearnly-team: any_role [Cowork Team, Cowork Admin]`）；
  - 勾选框归在「用户菜单」组（同 ERP，`permission_groups` 的 `User Settings` 加 `pearnly-team`），名称沿用 `nav.team`。
- **Cowork 声明**（`team/policy.py`）：
  - 管理员 = `Cowork Team`，只有主账号能发 / 摘（`reserved`）。
  - 两维：功能角色、连接。连接 = 各连接的使用名单 `allowed_users`；开了「全所可用」的 Express 池谁都能用，不算在这一维、也不出现在勾选里。
  - 连接这一维不是「为空即不限」：没在任何名单上就是一条都不能用。
- **团队服务**（`team/service.py`）：
  - 进团队管理改成主账号或管理员（`require_manage`，替代只认主账号的 `require_admin`）。
  - 能发什么、能管谁全经共用判据（`desk.team_policy` / `grants`，同 ERP）：
    - 管理员只能发自己有的功能和自己在名单上的连接，发不了团队管理；
    - 只能管功能与连接全在自己范围内、又不是别的管理员的人；
    - 名单不显示范围外的人，自己那行锁定、按真实授权显示。
  - 新增 `connections` 参数（添加 / 编辑），没给就不改连接。
- **连接名单的写入**（`connections/service.py`）：
  - 把设置里「全所可用」名单的写入抽成一处 `_apply_members`（新加的人照旧逐个核、不升 `record_revision`），设置里的 `set_members` 和团队页新加的 `set_user_connections` 都只经它。
  - 团队页只动授予者范围内的连接，范围外的原样。
  - 勾掉后某条连接名单空了（谁都用不了），同设置里一样拒绝。
- **团队页**（`public/desk/team.js`）：
  - 对话框只画能发的功能（`grantable`）；
  - 功能区下面加原生 MultiCheck「连接」（沿用已有词条 `Connection`，不新增文案），只画能发的连接；
  - 锁定行只有主账号那行画成全勾，管理员自己那行按真实授权显示。
- **架构登记**：`docs/development/architecture-policy.json` 的 Cowork 域依赖 `team` 加 `connections`（团队页要读写连接名单，只经连接域的服务函数）。

## 行为变化（大白话）

1. Cowork 老板（主账号）在团队管理里多了一个可勾的「团队管理」；勾了的人就是管理员，能进团队管理。
2. 管理员加人、改人时，只看得到、也只能发自己有的功能和自己能用的连接，发不了「团队管理」；别的管理员、带着他没有的功能或连接的人，他管不了，名单里也看不到。
3. 添加 / 编辑用户对话框里多一栏「连接」，可以直接勾这个人能用哪些连接（就是设置里各连接的使用名单）；开了「全所可用」的连接不在这里。
4. 主账号原来的用法不变。线上 Cowork 现在没有管理员（第 0 步只读名单），上线当天谁看到什么都不变。

## 同类核对

| 入口 | 本步 |
| --- | --- |
| Cowork 团队页：添加 / 编辑 / 批量停用启用 / 重置密码 | 经 `require_manage` + 共用判据；保存经原生钩子再判（第 2 步） |
| 设置里连接的「全所可用」与名单（`set_members`） | 仍只给主账号（原样），写入与团队页共用 `_apply_members` |
| 原生 User / User Permission | 第 2 步的钩子：Cowork 声明现在有管理员角色，管理员改范围外的人照样被拒 |
| ERP 团队页 | 不变（第 1、2 步） |

## 检查与验证

- 离线：`tests/test_team_grants.py` 23 条（新增 Cowork 三层 3 条：角色与页面权限登记、判据声明与连接写入只经一处、对话框只画能发的）。
- `check-architecture` PASS（登记 team → connections）；`check-impact` 登记完整（`cowork.page.team` 补上 `team/service.py`）；`check-product-map`、`check-entries`、`check-copy`、`check-unbounded-queries` 通过。
- 本机实验栈 `pearnly-tp1-cowork`（生产镜像 + 本分支源码），只写测试号与测试连接、跑完清掉，16 条全过：
  - 主账号发的连接落进名单；
  - 管理员进得了团队管理；能发的功能里没有团队管理；连接只有自己在名单上的可发，全所可用的不出现；
  - 名单不显示范围外员工与别的管理员，自己锁定；
  - 范围内员工照常改；发范围外连接、发团队管理都拒；范围外员工 / 别的管理员停用都拒；
  - 管理员新增员工、连接落进名单；勾掉连接即移出名单；
  - 绕开团队页停用范围外员工被拒；
  - 主账号全部可发、全部人在、能停用管理员；数据未被管理员改动。
- 浏览器（管理员会话，服务端为测试号生成）：「添加用户」只出现「录入」一项（没有团队管理），「连接」只列他在名单上的那一条。
- 全闸门、候选离线、code-review：见下方。

## 合入前

- code-review medium：2 条，已修（`1fd294e17`）——
  - 编辑时连接写入挪到 LINE 解绑（会提交）之前，被拒时整次回滚（实站补验：勾掉唯一成员被拒，角色与名单都回到原样）；
  - 团队页连接列表去掉 200 条上限（不悄悄截断）。
- 全闸门（含 npm ci）在 `1fd294e17` 上 323 项通过、3 项失败，都已修并重跑通过：
  - `check-loop-queries`：名单循环里两处传的是循环外取好的 `rows` / `sc`，不查库，已标 `loop-query`；
  - `check-mixed-ternary`：`team.js` 两处三元加括号，顺带把该文件基线 1 → 0；
  - `tests/test_cowork_team_menu.py`：目录多了「团队管理」（排在个人信息后、LINE 前），期望值更新。
  - 日志 `~/pearnly-devtools/team-policy-1215/gate-s4.log`。
- 候选离线（生产镜像 `b27e0159`）：`1fd294e17` 上 LANE EXIT 0。日志 `~/pearnly-devtools/team-policy-1215/cand-s4.log`。
- 修完的这一提交只重跑了受影响的 7 项（上面三项 + `test_team_grants`、`test-serials-register`、`check-copy`、JS 语法），没有再跑全闸门；合入前变基到 main 后整套重跑。
- 未推送（主会话 12-15 收工：第 2–4 步今天都不合）。
- 测试站点验：待安排（testcowork）。
