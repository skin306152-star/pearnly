# ERP / Cowork / DMS LINE「使用手册」：选功能 → 选视频 → 打开 YouTube

- 分支 `pearnly/line-tutorial-menu-5c7aac`，基线 `origin/main = 228c6e96d`。
- 需求（第二版，覆盖第一版「LINE 内播视频」）：用户 2026-12-01「使用教程这边这样做，三个产品都要改，主要是 line 这边，加一个菜单，点菜单后，
  点击查看点功能，点击功能后，选择对应的视频，点击视频后全部跳转到对应的 yutu 站点去看，不在 line 看了，全部统一，dms 也要改」。
- 评估：`~/pearnly-devtools/handoff-1201/LINE使用教程菜单-评估.md`（第一版；第 17 节为不部署加视频）。主会话定口径：三个产品一套；
  分类与视频都用卡片；目录放 R2、加视频不部署；ERP 画第 6 格、Cowork 第 6 格继续锁、DMS 第 6 格不重画；旧 ERP / Cowork 教程片不放；
  旧富菜单清理不在本批（方案 `~/pearnly-devtools/handoff-1201/LINE富菜单旧套清理-方案.md`）。

## 做了什么

| 位置 | 内容 |
|---|---|
| `pearnly_core/line_ui/tutorials.py`（新共用件 `line-tutorials`） | 读 R2 目录 `https://media.pearnly.com/line-tutorials/<产品>.json`（有人点时才读，缓存 10 分钟，另存上一次好版本 24 小时；404 当空目录但不冲掉好版本）；校验（四语标题、YouTube 地址 https 且是 youtube.com / youtu.be、只认 code / title / youtube 三个字段）；分类卡 → 视频卡（编号 1 起，每行 uri 直接打开 YouTube）。没有可看的 → `None`，产品回主菜单卡 |
| ERP `integrations/line_menu.py` | `MANUAL = "manual"`、`MANUAL_INDEX = 5`、`MANUAL_SHOWN = True`；`TEXT` / `COLORS` 加一格；每一套富菜单都画第 6 格（不进权限组合，套数不变：60），动作 `a=tut` |
| Cowork `line/menu.py` | 同上声明，但 `MANUAL_SHOWN = False`：第 6 格继续锁，富菜单图与动作逐字节不变（不重发）；有视频后改 True 部署一次 |
| ERP `line_chat_menu.py`、Cowork `chat_menu.py` | 菜单卡第 6 行（编号 6）、打「6」/ 打格子标题 = 点第 6 格；`tutorial(data)` 组装分类（取功能格的标题、图标、配色）；「请先选择类型」那张卡不放第 6 行 |
| ERP / Cowork `handlers.py` | postback `a=tut…`：已绑定、开了 LINE 即可（不要功能权限）；不动会话，回复后按现有规则重出当前题 |
| DMS `menu/manual.py`（改写）、`menu/menu_flow.py`、`line/cards.py` | 第 6 项接共用件：分类 = DMS 菜单上的项（进入 DMS / 客户资料 / 订车，标题、图标、配色同菜单卡那一行）；分类按钮仍用 DMS 自己的动作码 `action=manual_video&item=<分类>`（10 月旧聊天的 6.1 / 6.2 按钮正好进对应分类、6.0 回分类卡）；没有可看的回 DMS 主菜单卡。原「快捷按钮子菜单 + LINE 视频消息 + 站点配置 `pearnly_dms_manual_*`」删除；DMS 富菜单与菜单卡不动 |
| `scripts/production/configure-dms-runtime.py` | 不再写 `pearnly_dms_manual_*`（旧 bench 上留着的键无人读） |
| 格子图 / 卡片图标 | 新图标 `play`；`line_menu_text.declared` 认 `MANUAL`；ERP、Cowork `tiles/manual-<语言>.png`、`card/manual.png` 新增（Cowork 的先画好不用），原有格子逐字节不变 |
| 目录源（不进镜像） | `infrastructure/line-tutorials/erp.json`（收款三条，地址未填 = 不显示）、`cowork.json`（空）、`dms.json`（三条，地址取自公开频道 @pearnlyth）、README；`scripts/publish-line-tutorials.py <产品> [--upload]` |
| 检查 | 新 `tests/test_line_tutorials.py`（Development checks 新步骤）；`tests/test_dms_menu_manual.py` 改写；`tests/test_line_menu_card.py` 加 `ManualCell`；ERP `test_line_intake.py`、Cowork `tests/test_cowork_line_intake.py`、`tests/test_erp_collection_line.py`、`scripts/production/test-dms-runtime.py` 跟着改 |
| 登记 | 共用件 `line-tutorials`（入口 erp / cowork / dms.line.chat）；产品地图 `erp.line.menu.manual`、`cowork.line.menu.manual`、`dms.line.menu.manual`；发现器认 `MANUAL` 与 DMS `menu/manual.py` |

## 目录（第一批内容）

| 产品 | 分类 | 主题 | YouTube |
|---|---|---|---|
| DMS | portal（进入 DMS） | ตั้งค่าเชื่อมต่อและพนักงาน | https://youtu.be/w6LfhValnQ8 |
| DMS | customer（客户资料） | เมนู 1 จัดทำข้อมูลลูกค้า | https://youtu.be/Exx-jFaG9KY |
| DMS | booking（订车） | เมนู 2 จัดทำใบจอง | https://youtu.be/YKyLuja5Ldg |
| ERP | collection（收款） | รับชำระหนี้ด้วย CC / บนเว็บ Pearnly ERP / ผ่าน LINE | 空（视频在剪，上传 YouTube 后填） |

地址取自公开频道页 `youtube.com/@pearnlyth/videos`（12-01 只读，22 条；没登录、没操作账号），与本机 `正式版/DMS教程/` 三条片名一致。
主题标题在目录里四语（不在术语表）；ERP 收款三条是片名草稿，视频窗口给定稿后改目录即可。

## 文案

新增 5 条（四语）：`User manual`（使用手册 / คู่มือการใช้งาน / 使い方マニュアル，同 DMS `TXT_MANUAL_PICK`）、`Video guides`（教程视频 / วิดีโอสอนการใช้งาน / 動画ガイド，同 DMS `rich.manual.sub`）各在 ERP、Cowork；
`Choose a topic to play its video`（pearnly_core，同 DMS `TXT_MANUAL_PICK_SUB`）。改动 0。
删除 7 条 DMS 词条（不再有快捷按钮子菜单和「暂未上线」）：`TXT_MANUAL_SETUP / CUSTOMER / BOOKING / NOT_READY`、`dms.manual.quick.setup / customer / booking`。
DMS 富菜单格上的字（Manual / 使用手册 / คู่มือ / マニュアル）不动；ERP 的 msgid `Manual` 已是「手动」，所以 ERP / Cowork 用 `User manual`。

## 上线顺序（重要）

1. **部署前**先上传 DMS 目录：`python3 scripts/publish-line-tutorials.py dms --upload`（旧代码不读它，先传无害）。不先传的话，部署后到上传前 DMS 点「คู่มือ」只回主菜单卡（原来能看的三条暂时看不到）。
2. 部署：ERP 每个频道新建 60 套富菜单（第 6 格图变了）；Cowork、DMS 富菜单不变、不重发。
3. ERP 收款视频上 YouTube 后：改 `erp.json` 填地址 → `publish-line-tutorials.py erp --upload`，10 分钟内出现，不部署。

## 真机清单（三星 SM-A146P，测试官方号，测试账号）

- **ERP（testerp）**：底部右下第 6 格是「使用手册」图（泰 / 中 / 英 / 日各看一眼），其余格不变；目录没地址时点第 6 格、卡片第 6 行、打「6」都回主菜单卡；
  若要验分类→视频：可临时上传一份带测试地址的 erp.json（用完改回）→ 第 6 格出「收款」分类 → 带编号的视频 → 点开 YouTube；收款答到一半点使用手册，那一步随后重出；只有盘点权限的账号也看得到。
- **Cowork（testcowork）**：第 6 格仍是锁、富菜单与卡片同改动前；打「6」回整张卡。
- **DMS（testdms）**：dms.json 已上传后，富菜单「คู่มือ」/ 菜单卡第 6 行 / 菜单态打「6」→ 三行分类（进入 DMS、客户资料、订车）→ 各一条视频 → 点了打开 YouTube（三条原来能看的现在都能点开）；订车逐问中途点手册，回来接着答；DMS 其余菜单项照旧。
- 原有格点下去照旧：盘点经 LIFF 打开、相机授权照旧（`*.scan.line.stocktake.liff-camera`）。

真机记录按产品地图固定格式写在本文件下方。

## 验证状态

- 本地：ERP LINE 单测 181、Cowork 72、`test_line_tutorials` 16、`test_dms_menu_manual` 13、`test_line_menu_card` 15、`test_erp_collection_line` 81、`test_line_surfaces`、`test_line_menu_publish_lock`、`check-dms-offline` 通过；
  `check-copy` 拦截 0、`check-architecture`、`check-impact`、`check-external-writes` 通过；`check-product-map` 只剩 4 处「需真机记录」（erp / dms 使用手册、两产品盘点相机），合入前真机补。
- 未做：真机、部署、R2 上传。全闸门、候选三车道、code-review 结果见下。
