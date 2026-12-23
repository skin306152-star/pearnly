# `apps/`、`scripts/` 下没人跑的测试（12-24 清点）

接 [11-08 那次](2026-11-08-orphan-tests.md)：防漏检查原来只看 `tests/`。这次把 `apps/`、`scripts/`、`scripts/production/` 也纳入，查出 25 个从来没被任何检查跑过，逐个真跑后处理如下。

| 测试 | 原来 | 处理 | 现在在哪跑 |
| --- | --- | --- | --- |
| core `test_permit_lease`、`test_region_budget`、`test_resume_unknown`，dms `test_line_account` | 过 | 直接接 | 候选 offline |
| `scripts/production/test-runner-relogin.sh` | 过 | 直接接（离线，不连网、不要凭据） | 开发检查 |
| `scripts/production/test-login-routing.py` | 红 | 过时：登录后去第一个有权限的页面（09-24，`fd7d1bc48`） | 开发检查 |
| core `test_preferences` | 红 1 条 | 过时：日语成为界面语言（11-08，`9810fed69`） | 候选 offline |
| `test-dms-customer-write-flow` | 红 6 条 | 过时：占位锁换存放处（10-02）、订车对照本地快照（09-27）、车型要有年份（12-10） | 候选 offline |
| `test-dms-customer-attempt-native`、`test-dms-ocr-timing-native` | 过 | 直接接 | 候选 snapshot |
| `test-dms-operator-advisors-native` | 红 3 条 | 过时：每次使用后补快照（09-25）；同一账号只改密码不算换来源（用户 09-27），改成换账号仍拒、只换密码照收 | 候选 snapshot |
| core、control `payments/test_history` | 站点名写死、已不存在 | 守卫改成「隔离实验栈」 | 候选 snapshot / sites |
| Cowork 录入修复、任务管理 2 个；ERP 任务管理 2 个；ERP `test_opening_native`、`test_opening_flow` | 过 | 直接接 | 候选 sites（新） |
| ERP `test_entry_company_integrity`、`test_native_boundaries` | 红 | 过时：建员工必填名（用户 10-30）、员工默认只看自己录的（用户 12-15） | 候选 sites |
| ERP `test_entry_permissions`、`test_entry_flow_acceptance` | 红 | 过时：盘点分结束 / 生成调整单 / 提交三步（11-06）、录销售的人可就地建客户（12-10）、管理员只管自己范围内的人（12-15）；另查出 D-77 | 候选 sites |
| `test-dms-manual-desk-native` | 红 | 作废删除：被测的手动更新按钮 09-25 有意去掉（`5952a5072`），那次以 `tests/test-dms-connect-overlay.cjs` 等代替，现在是 `tests/test-dms-connect-page.cjs`（开发检查在跑） | — |

D-77：只勾「盘点」的员工打不开、提交不了自己盘点生成的调整单（页面入口、行过滤都放行，漏了表的读权限和打开单据那道判据）。

新车道 `sites`：回归实验栈建 ERP、Cowork、计费控制面三个站点，按 `scripts/regression/site_tests.py` 的清单跑 12 个；本机 `CANDIDATE_APPS=1 bash scripts/ci-candidate-checks.sh sites`。
分两步（主会话 12-24）：**现在是第一步**——分支推送时单独一台机器跑，红了要看，不拦发布（生产构建、`release-gates.json`、发版预检都没登记）；
集成头在 GitHub 上连跑 3 次全绿、用时可接受后走第二步：并入 `parallel`，登记关卡与预检。
