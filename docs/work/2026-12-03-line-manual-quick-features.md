# LINE「使用手册」选功能改快捷按钮（12-03）

- 分支 `pearnly/line-manual-quick-features`，基线 origin/main a934767b2（线上 release-20261202-1255）。
- 来源：用户 12-02 晚更正——「点使用手册 → 按功能 → 按主题」两步都用快捷按钮、不用卡片；只有一个功能也先出功能这一步（DMS 不分功能是另定的例外）。主会话 12-03 审定评估（A / B / C 按建议）。
- 前一版记录：`docs/work/2026-12-01-line-user-manual.md`。

## 改动

| 位置 | 改动 |
|---|---|
| `pearnly_core/line_ui/tutorials.py`（共用件 line-tutorials） | 选功能那一步：Flex 分类卡 → 一条文字（现成「Choose an item to continue」+ 逐行「编号 功能名」）+ 快捷按钮（postback `a=tut&c=<格>`，displayText = 功能名，标签「编号 功能名」，≤20 字、不截在泰文组合符中间）；主题那一步同一个出法（行为不变）。目录校验加「有可看视频的功能最多 13 个」（上传拦）。签名去掉图标 / 配色 / head_icon_url / other（自带名的功能总是显示）；不再依赖 menu_card |
| ERP `integrations/line_chat_menu.py`、Cowork `line/chat_menu.py` | `tutorial()` 只传功能名与两句现成的字 |
| ERP `integrations/handlers.py`、Cowork `line/handlers.py` | 答题中点「使用手册」：两步后面都不接重出的题（A，快捷按钮只挂在最后一条）|
| ERP `integrations/line_out.py` | `_asks`：最后一条带任何快捷按钮都不重带识别后的题（C，原来只认 postback，主题那步的 YouTube 按钮会被盖掉）|
| DMS `menu/manual.py` | 只删两行不再用的传参（head_icon_url、other）与一行没用的导入，行为不变（B）。视频超过 13 条的兜底从分类卡变成选功能那一步（文字 + 快捷按钮）|

不动：富菜单（部署不重发）、R2 目录（不用重传）、主题那一步、DMS 正常路径、Cowork 第 6 格仍锁。

## 文案

check-copy：新增 0 · 改动 0 · 删除 0 · 拦截 0（「使用手册」标题字仍用于富菜单与菜单卡第 6 行）。

## 真机清单（三星 SM-A146P，先问主会话排队）

规矩同 `docs/work/2026-12-01-line-user-manual.md`「真机清单 · 通用规矩」：直达链接打开官方号、不点聊天列表、收款不确认。

1. erp.line.menu.manual（ERP-TEST，被测代码已在 testerp）
   - 点右下第 6 格「使用手册」→ 一条文字「เลือกรายการเพื่อดำเนินการต่อ」+ `1 บันทึกรับชำระ`（收款录入）+ 1 个快捷按钮，**没有卡片**。
   - 点快捷按钮 1 → 一条文字 + 3 个快捷按钮 → 逐个开第 9 / 10 / 11 集（每次用直达链接回来重走）。
   - 菜单卡第 6 行、打「6」同第一步。
   - 收款答到「输入客户代码或名称」时点使用手册 → 两步后面都不接那一步，快捷按钮在最下面能点；打「เมนู」那一步照常重出；最后打「ยกเลิก」取消。
   - 四种语言各看一眼第一步。
2. dms.line.menu.manual（DMS-TEST）
   - 「คู่มือ」→ 照旧直接一条文字 + 3 个快捷按钮（1 首次设置 / 2 建立客户资料 / 3 新建订车单）→ 点一个核对视频。

## 追加：DMS 菜单第 3 项小字去掉「Pearnly」（12-03）

用户 12-03 13:xx 在主会话确认（主会话转达）：DMS LINE 菜单第 3 项「进入 DMS」点进去打开的是 MR.ERP 那边的 DMS，不是 Pearnly，小字四种语言都去掉「Pearnly」。词条 `apps/pearnly_dms/pearnly_dms/i18n/messages.tsv` 的 `dms.card.TXT_MENU_D3`（键不变，引用只有 `menu/menu_cards.py` 菜单卡第 3 行；翻译包里旧英文原文那一行同步删除，代码不按它取词）。

| 语言 | 改前 | 改后 |
|---|---|---|
| 中文 | 无需重新输入密码，直接打开 Pearnly DMS | 无需重新输入密码，直接打开 DMS |
| English | Open Pearnly DMS without typing your password again | Open DMS without typing your password again |
| ไทย | เปิด Pearnly DMS ได้สะดวก โดยไม่ต้องพิมพ์รหัสผ่านอีกครั้ง | เปิด DMS ได้สะดวก โดยไม่ต้องพิมพ์รหัสผ่านอีกครั้ง |
| 日本語 | パスワードを再入力せずに Pearnly DMS を開く | パスワードを再入力せずに DMS を開く |

真机：DMS-TEST 菜单卡第 3 项小字（随批部署后看，DMS 不 lab-start）。

## 真机记录

（待做）
