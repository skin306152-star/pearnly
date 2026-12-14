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

## 待主会话定

1. 服务端换钥匙的权限：能出示这台电脑设备密钥的人就在这台电脑上，可让连接可用名单里的人在本机换钥匙，不再要求登记人 / 管理员。
2. 本机连着的别的站点上这台电脑的钥匙已失效或连不上时，自动改连本页站点；其余情况保留按钮让人选一次。
3. 网页「电脑离线」：判据已含同公司代写电脑；今晚显示离线是因为此刻 erpcowork 没有一台在线电脑（办公室电脑已关机），不是判据漏算。

## 验证

- 本地：check-architecture PASS；check-copy 新增 0 改动 0；test_assistant_ui 新测试通过（该文件另有 10 条与本改动无关的失败，本机依赖目录不全所致，待闸门复核）。
- 影响清单：流程 cc.settings；人工 cc.desktop.bridge、erp.cc.connect 等（check-impact 输出），未跑。
- 闸门、Flows、真机：未做。
