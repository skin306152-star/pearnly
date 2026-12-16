# 移除的 Express 位置在改连后复活（12-16）

分支：`pearnly/cc-site-switch`（与切换站点同一分支、独立提交），随 CC 桌面版 1.12.28。

## 现象（12-15 测试机 2 真机，证据见分支 `pearnly/routing-4-bg-1215-f81dfc` 的 `docs/work/2026-12-14-device-routing-fix.md`「测试机 2 恢复」）

18:27:29 设置里移除 `\\<账套服务器>\d$\ACCOUNT`，18:27:31 心跳只报 42 套；18:27:59「改连 erpcowork」后这个位置又回来，
新成员数据根也是 d$，心跳报 634 套到真实租户。18:32:53 再移除一次，两个成员（含停用的 testerp）都回到 `P:\69EXP`。

## 根因（本机逐行证实 + 复现）

- 「移除位置」本身对所有成员生效：`desktop_settings.remove_place` → `_use_places` → `express_machine.apply_roots` 遍历
  `express_members(store)`（暂停 / 停用的也写），再在锁里 `ProfileStore.remove_place` 留墓碑。第二次移除的回读也证明这一点。
  昨晚「移除时没有改回停用成员」的推断不成立。
- 复活来自**旧副本整份写回**：
  - `ProfileStore._save_profile_locked` 存一个成员时，把本对象手里的 `_profiles`（取任务线程启动时读的）**整份**写回，只有全局设置
    按 `_globals_seen` 合并；旧副本存盘就把别的成员、它自己移除前的数据根全盖回去。取任务线程是协作式重启（`gui_tray._restart_worker`
    等这一拍做完），心跳里的 `cfg.save()` / `_adopt_machine_roots` / `_share_roots` 都可能在移除之后用旧副本存盘。
  - `set_paused` / `set_device_state` / `remove_profile` 连全局设置（含 `express_places`、墓碑）也拿手里那份整份写；
    `pairing.pair` 与 `apply_roots` 用 `dataclasses.replace(cfg)` 复制的配置没有 `_globals_seen`，`_merged_globals` 走「整份写」。
  - 改连时新成员照抄 `machine_roots`（全部成员数据根并集，不看位置清单）→ 已移除位置下的年度进了新成员；
    旧副本的 `places_of(cfg)` 也还是移除前的清单，扫描 / 上报照旧读 d$。
- 本机复现（companion 源码 + 临时数据目录，`companion/tests/test_removed_place_stays_removed.py`）：修之前移除后
  `machine_roots == [P]`，旧副本存一次盘变成 `[d$\70EXP, P]`；修之后不变。

## 修法（按类）

1. `profile_store`：成员存盘、`set_paused`、`set_device_state`、`remove_profile` 一律在锁里先重读文件、只改这一个成员；
   手里有、文件里已被别处删掉的成员不写回（改连 / 移除后旧副本不让成员复活）。新增 `refresh()`。
2. `profile_store.PLACE_FIELDS`（位置、墓碑、是否动过、位置给谁读）只由位置操作写，成员存盘一律沿用文件里此刻的值。
3. `express_machine.machine_roots`：并集只留此刻位置清单里的（没有位置清单的旧文件不筛）——新成员、`_keep_roots`、
   `_adopt_machine_roots`、`rescan` / `add_place` / `remove_place` 的原授权都经它。
4. `worker._adopt_machine_roots` 每拍心跳前 `_follow_places`：重读文件，配置副本的位置跟上，旧线程这一拍也不扫、不报、不补已移除的。

## 同类核对

| 同类 | 结论 |
|---|---|
| 添加位置 | 仍是先写成员（`apply_roots`）再加清单；筛法放在读（并集）不放在存盘，顺序不受影响。测试 `test_adding_a_place_still_reaches_every_member` |
| 移除列表（墓碑 `places_removed`） | 属 `PLACE_FIELDS`，旧副本存盘不再盖掉；`fill_default_places` 原本就按墓碑不加回 |
| 改连 / 换成员 / 重启 | 改连：新成员数据根 = 位置内并集（测试断言 `copied == [[P]]`）；原成员删后旧副本存盘不写回；重启重读文件照旧 |
| 默认账套随成员切换 | 不改：新成员的内部默认账套取并集第一个数据根下第一本（`pairing_flow`），账套由网页第一步选，不影响写账；12-15 实况 6907GIS 即此 |
| 别的整份写回 | `device_key()` 换钥的写（`replace_device`）与读文件时的 `_settle_channels` / `_settle_places` 都在加载当下、手里就是文件里的，不改 |

## 检查与没测到

- companion 单测全量、新测试修前失败 / 修后通过（见合入小表）。
- 共用件连带回归（`check-impact`）：命中 `cc-places-heartbeat`、`cc-desktop-bridge`、`cc-assistant-settings`；离线 / auto 入口随闸门跑；
  其余 manual 入口（`cc.desktop.bridge` 移除位置、`cc.desktop.places`、`erp.cc.connect`、`cowork.cc.channel`、`cc.desktop.write` 等）
  **没测到**：不上测试机（主会话定），并入 CC 1.12.28 发版检查——测试机 2「移除 Express 位置 → 改连 → 心跳仍是位置内的套数、
  companion.json 位置与各成员数据根不含已移除的」。
