# CC 桌面版改连本公司没反应（12-14 线上）

分支 `pearnly/cc-site-switch`，基线 origin/main `c1aa854dd`。只在本地，未推送、未合入。

## 现象与原因（只读定因）

- 测试机 2（<测试机2电脑名>）上 CC 的 Cowork 成员还连着 testcowork（测试留下的）。
  erpcowork 新员工在这台 CC 里登录，设置 → 连接 显示 testcowork 和「改连 erpcowork.pearnly.com」。
  站点不是按账号定的：对话页的站点按账号定，这台电脑连哪个站点记在本机 CC 档案里，换人登录不会改。
- 点「改连」：页面向 erpcowork 登记这台电脑。这台在 erpcowork 已有电脑记录（12:45 由 mrerp 登记，钥匙从未用过），
  本机没有 erpcowork 成员，页面带 rekey 再登记。服务端要求登记人或管理员才能换钥匙（`companion/credentials.py`
  `_register_device`），新员工两者都不是 → 403 → 页面状态 `not_admin`。
- 设置页「改连」那一行只画「连接中 / 失败」，`not_admin`（以及已移除、已在另一台电脑、需更新、没有连接）都不画，按钮原样回来 = 没反应。
- 证据：服务端代码加生产数据——erpcowork 上这台的设备行 12:45 由 mrerp 登记，20:41 被员工账户修改（第一次登记回 exists 时记登录人）；
  主会话把登记人改成员工后，用户再点改连就成功了，20:49 起有版本号与心跳、写入 25 张，反过来证实了 403。
  （更正：早先引用的「CC 日志没有配对记录」看的是测试机 1 的日志，不是用户那台，不作证据。）
- 当晚处理：主会话在生产把这台设备行的登记人改成员工（一次性数据改动，已记总表），员工自己点「改连」成功。

## 本分支改动

- `frontend/assistant/src/components/settings.tsx`：改连那一行除了还没点时的按钮，其余结局都走现有连接动作 `LinkAction`
  （需要管理员账号 / 电脑已移除 + 连接 / 已在另一台电脑 + 改用此电脑 / 需更新 + 下载 / 失败 + 重试），再点照旧带 `switchSite`。
- `frontend/assistant/src/lib/desktop.ts`：改连时登记回 `exists`（没拿到新钥匙、本站仍没有成员）算失败，不回 idle（Cowork 与 ERP 两条通道）。
- 只用现有文案，界面文案闸门新增 0、改动 0。
- 测试：`tests/test_assistant_ui.py` 新增 `test_switching_site_shows_every_outcome`。

## 主会话 12-14 定的三件

1. 放宽换钥匙（已做）：Cowork 通道 `_register_device` 去掉「rekey 要登记人或管理员」。安全边界：能换的只有出示了这台电脑设备
   密钥的人（摘要按设备密钥算，密钥只在这台电脑本机的 Windows 账户里），且过了 `_use`（录入 / 管理角色、在连接可用名单里）；
   只吊销这台自己的那把，别的电脑的钥匙不动，登记人不变。与共用通道 `pearnly_core.cc_desktop.devices.register` 同一口径。
   测试 `test_rekey_needs_this_computers_key_and_the_connection`（名单外 403、别的电脑的密钥换不到这台、不吊销别的电脑）。
2. 失效站点自动改连（已做；12-16 按主会话 12-15 口径收窄）：`lib/desktop.ts` `staleElsewhere`——那边的成员个个都是服务端说过钥匙**永久**不再用
   （`PERMANENT_DEVICE_STATES` = superseded / claimed_elsewhere；`rejected` 桌面端 1.12.1 起低频再探、又认就自愈，不自动改连，只出提示条），
   隔 20 秒再看一次仍是，就自动改连本页站点。只是连不上（offline）不自动改（代码审查 12-14：生产部署、断网超过 20 秒会把还在用的
   电脑拉走），由欢迎处提示条让人点；暂停、需处理、正在连接、在线都算还在用。不按站点名认测试站。
3. 对话页明显提示（已做，方案 A）：欢迎处（下载桌面版横幅下面）`components/site-banner.tsx` 写「此电脑连接的是 {站点}」+「改连 本站」，
   点了以后的结局同设置页那一行。新增文案 1 条（四语，见下）。
4. 网页「电脑离线」不改：判据已含同公司代写电脑；今晚显示离线是因为此刻 erpcowork 没有一台在线电脑。

## 新增文案（主会话 12-14 定 A）

| 键 | zh | en | th | ja |
|---|---|---|---|---|
| st.connectedTo | 此电脑连接的是 {0} | This computer is connected to {0} | คอมพิวเตอร์นี้เชื่อมต่อกับ {0} | このパソコンは {0} に接続しています |

## 真机记录

真机记录 | cowork.cc.action.computer-logs | 2026-12-14 | 998b26fc7 | 测试机 1 | 没测到：真机由主会话安排、接手窗口排测试机后补 | 只改设置页「改连」那一行与连接结局，取日志本身没动
真机记录 | erp.cc.action.computer-logs | 2026-12-14 | 998b26fc7 | 测试机 1 | 没测到：同上 | 同上

## 验证

- 全闸门（SKIP_NPM_CI，`~/pearnly-devtools/SS-gate-1d0c3e1ba.log`，1d0c3e1ba）：318 步过，4 处不过——
  共用件登记表与流程覆盖表漏登 site-banner（已补，下一提交）；产品地图「取日志」两行真机没测到（按规矩挡，进集成分支由拼车窗口安排真机）；
  `test-dms-editor-snapshot.cjs` 找不到 frontend/ 依赖（本机这棵工作树没装 frontend/node_modules，与本改动无关）。
- 本地：check-architecture PASS；check-copy 新增 0 改动 0；test_assistant_ui 285 条全过；前端类型检查 tsc 通过。
- 影响清单：流程 cc.settings；人工 cc.desktop.bridge、erp.cc.connect 等（check-impact 输出），未跑。
- Flows（12-14，b5f6bb0c0，自己的实验栈 pearnly-ss-lab）：cc.settings、cc.chat × new / old × desktop / mobile **8/8 通过**
  （`~/pearnly-devtools/SS-flows-b5f6bb0c0.log`、`.json`；未回写提交状态）。
- 真机：见下文「真机记录」，测试机 2 已腾出，按主会话安排补。

## 代码审查（medium，12-14，c1c2b4319）

- 重要 1 条，已改：自动改连原来把「连接中断」也算失效，旧站点部署 / 断网超过 20 秒时会把还在用的电脑拉走 → 改成只认服务端说过的失效。
- 小问题 1 条，不改（主会话已定口径）：名单内的人带 rekey 就能把签发人换成自己；页面只在本机没有本站连接时才带 rekey，与 ERP 共用通道一致。


## 真机验证现状（12-14 晚，派活真机接手窗口；<账套服务器> 关机收车，未做完）

- 拼车：第二车接手窗口 22:2x 把本分支 1414bc288 合进拼车，新头 4115eca08（无冲突），**前端没有 live**（收车，等明天），
  所以测试机上看到的仍是不含本修复的页面；本分支的真机项今晚**都没做**。
- 真机能造与造不出的（明天照此安排）：
  - 「改连」那一行的各种结局、欢迎处提示条「此电脑连接的是 {站点}」出现与消失、服务端说钥匙失效时自动改连 / 只是连不上时不改连：
    都要求本机同一种通道（Cowork 或 ERP）连着**另一个**站点。测试站只有 testcowork（Cowork）与 testerp（ERP）各一个，另一个
    都是正式站（erpcowork 不许碰），**两台测试机上造不出**；除非另起第二个同类测试站。目前只有本机实验栈 Flows 证据（8/8）。
  - 「未修复版本点了没反应」基线：同上，要两个同类站点；且换钥匙 403 要一个既非登记人也非管理员的账号在那台电脑上登录（e2ecowork
    需人在 auth.pearnly.com 登录），**造不出**。
  - 产品地图「取日志」两行（cowork / erp `cc.action.computer-logs`）：拼车 live 到含本分支的头后，在测试机 2 的 CC 设置 → 电脑 →
    取日志即可补 Cowork 那行；ERP 那行要一个 testerp 的会话（测试机 2 没有），明天由第二车窗口确认测试机 1 能否点到。
- 结论：本分支**还不能进车**（产品地图两行真机记录仍空，闸门按规矩挡）；其余真机项按上面记「没测到（只有一个同类测试站）」，
  要不要为此起第二个同类测试站由主会话定。

## 12-16 接手（变基到 6ffa02b4d）

- 口径（主会话 12-15 定）：自动改连只认 superseded / claimed_elsewhere；`rejected`（`device_link.STALE_KEY`，会自愈）只出欢迎处提示条、
  让人点「改连」。代价：12-14 那种测试站残留连接（多半是 rejected）不再自动改连，要人点一次。
- 与钥匙自愈（`device_link.Rejections`）不打架：rejected 的成员留在原站点由桌面端再探，页面不再把它拉走；本站的 rejected 成员照旧由
  `useAutoConnect` 重新登记（这条在 main 上原样，没改）。
- 测试：`test_a_dead_old_site_is_switched_away_from…` 补 rejected 不改连、混 rejected 不改连、两种永久状态照旧改连、未知状态不改连；
  `test_companion_contract` 新增 `PERMANENT_DEVICE_STATES` 与 `device_link` 常量一致、不含 `STALE_KEY`。
- 真机 6 场景（testcowork ↔ ccdemo）：**没测到**——并入 CC 1.12.28 发版检查（测试安装包，站点部署后、发版前）。

## 真机记录（12-16，测试机 1，主会话批）

被测：本分支 9997fa059（变基到 6ffa02b4d 后），镜像生产 b27e0159…，`lab-start` + `live`（`PEARNLY_TESTENV_LOCAL_SPA=1`），外部读回对话页入口 `index.CrPs2taR.js` 与本地构建一致（testerp 8/8、testcowork 5/5）。

真机记录 | erp.cc.action.computer-logs | 2026-12-16 | 9997fa059 | 测试机1（CC 桌面版 1.12.27 窗口，testerp 切测试机，本分支前端） | 通过 | 设置 → 连接 → <测试机1电脑名>「···」→ 真鼠标点「取日志」，子菜单开在右边 → 点「最近 6 小时」：行内出「下载日志」，下载 cc-logs-<测试机1电脑名>-20261216-1333.zip 4603 字节（companion.log / activity.log / window.log）；测试栈服务端 Pearnly CC Request companion_logs done；电脑 activity.log 记了上传最近 6 小时
真机记录 | cowork.cc.action.computer-logs | 2026-12-16 | 9997fa059 | 测试机1（CC 桌面版 1.12.27 窗口，testcowork 切测试机，本分支前端；用户在窗口里登录 Cowork 管理员） | 通过 | 设置 → 连接 → <测试机1电脑名>「···」→ 真鼠标点「取日志」，子菜单开在右边 → 点「最近 6 小时」：行内出「下载日志」，下载 cc-logs-<测试机1电脑名>-20261216-1357.zip 7927 字节（companion.log / activity.log / window.log）；测试栈 Activity Log「CC logs downloaded: <测试机1电脑名>」13:57；电脑 activity.log 记了上传最近 6 小时
