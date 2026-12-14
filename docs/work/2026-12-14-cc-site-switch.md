# CC 桌面版改连本公司没反应（12-14 线上）

分支 `pearnly/cc-site-switch`，基线 origin/main `c1aa854dd`。只在本地，未推送、未合入。

## 现象与原因（只读定因）

- 测试机 1（<测试机2电脑名>，Windows 账户 skin3）上 CC 的 Cowork 成员还连着 testcowork（测试留下的）。
  erpcowork 新员工在这台 CC 里登录，设置 → 连接 显示 testcowork 和「改连 erpcowork.pearnly.com」。
  站点不是按账号定的：对话页的站点按账号定，这台电脑连哪个站点记在本机 CC 档案里，换人登录不会改。
- 点「改连」：页面向 erpcowork 登记这台电脑。这台在 erpcowork 已有电脑记录（12:45 由 mrerp 登记，钥匙从未用过），
  本机没有 erpcowork 成员，页面带 rekey 再登记。服务端要求登记人或管理员才能换钥匙（`companion/credentials.py`
  `_register_device`），新员工两者都不是 → 403 → 页面状态 `not_admin`。
- 设置页「改连」那一行只画「连接中 / 失败」，`not_admin`（以及已移除、已在另一台电脑、需更新、没有连接）都不画，按钮原样回来 = 没反应。
  CC 日志（companion.log）在这段时间没有任何配对记录，与「停在服务端登记那一步」一致。
- 用户当时的办法：用这台的登记人或 erpcowork 管理员登录 CC 点「改连」，连上后再换回员工账号（回 exists，只记登录人）。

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
2. 失效站点自动改连（已做）：`lib/desktop.ts` `staleElsewhere`——那边的成员个个都是服务端说过钥匙不再用（device_state）或连接中断
   （offline，连续 3 次连不上服务器），隔 20 秒再看一次仍是，就自动改连本页站点；暂停、需处理、正在连接、在线都算还在用，照旧让人点。
   不按站点名认测试站。
3. 对话页明显提示（已做，方案 A）：欢迎处（下载桌面版横幅下面）`components/site-banner.tsx` 写「此电脑连接的是 {站点}」+「改连 本站」，
   点了以后的结局同设置页那一行。新增文案 1 条（四语，见下）。
4. 网页「电脑离线」不改：判据已含同公司代写电脑；今晚显示离线是因为此刻 erpcowork 没有一台在线电脑。

## 新增文案（主会话 12-14 定 A）

| 键 | zh | en | th | ja |
|---|---|---|---|---|
| st.connectedTo | 此电脑连接的是 {0} | This computer is connected to {0} | คอมพิวเตอร์นี้เชื่อมต่อกับ {0} | このパソコンは {0} に接続しています |

## 真机记录

真机记录 | cowork.cc.action.computer-logs | 2026-12-14 | 998b26fc7 | 测试机 1 | 没测到：测试机 1 用户正在用，按主会话安排等还回后由接手窗口排真机 | 只改设置页「改连」那一行与连接结局，取日志本身没动
真机记录 | erp.cc.action.computer-logs | 2026-12-14 | 998b26fc7 | 测试机 1 | 没测到：同上 | 同上

## 验证

- 本地：check-architecture PASS；check-copy 新增 0 改动 0；test_assistant_ui 285 条全过；前端类型检查 tsc 通过。
- 影响清单：流程 cc.settings；人工 cc.desktop.bridge、erp.cc.connect 等（check-impact 输出），未跑。
- 闸门、Flows、真机：未做。
