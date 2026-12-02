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
| `pearnly_core/line_ui/tutorials.py`（新共用件 `line-tutorials`） | 读 R2 目录 `https://media.pearnly.com/line-tutorials/<产品>.json`（有人点时才读，超时 2 秒；读到了以 R2 为准、缓存 10 分钟并存为好版本 24 小时；读不到——还没上传 404、网络、超时、格式不对——用上一次好版本，再没有用产品内置，失败后 60 秒内不再去读）；校验（四语标题、YouTube 地址 https 且是 youtube.com / youtu.be、只认 code / title / youtube 三个字段、**一个地址只给一条主题、同一功能下主题键与各语言标题不重复**）；分类卡 → 视频卡（编号 1 起，第 N 行打开目录第 N 条自己的地址）。没有可看的 → `None`，产品回主菜单卡 |
| ERP `integrations/line_menu.py` | `MANUAL = "manual"`、`MANUAL_INDEX = 5`、`MANUAL_SHOWN = True`；`TEXT` / `COLORS` 加一格；每一套富菜单都画第 6 格（不进权限组合，套数不变：60），动作 `a=tut` |
| Cowork `line/menu.py` | 同上声明，但 `MANUAL_SHOWN = False`：第 6 格继续锁，富菜单图与动作逐字节不变（不重发）；用户 12-02「cowork 那边可以先不放视频」，有视频后改 True 部署一次 |
| ERP `line_chat_menu.py`、Cowork `chat_menu.py` | 菜单卡第 6 行（编号 6）、打「6」/ 打格子标题 = 点第 6 格；`tutorial(data)` 组装分类（取功能格的标题、图标、配色）；「请先选择类型」那张卡不放第 6 行 |
| ERP / Cowork `handlers.py` | postback `a=tut…`：已绑定、开了 LINE 即可（不要功能权限）；不动会话，回复后按现有规则重出当前题 |
| DMS `menu/manual.py`（改写）、`menu/menu_flow.py`、`line/cards.py` | 第 6 项接共用件，**内置三条兜底**（`BUILTIN`：功能 → 原手册标题词条 → YouTube 地址，与 `dms.json` 同内容、有单测钉住；R2 从没读到过或读失败又没好版本时用它，不比改接前差）：分类 = DMS 菜单上的项（进入 DMS / 客户资料 / 订车，标题、图标、配色同菜单卡那一行）；分类按钮仍用 DMS 自己的动作码 `action=manual_video&item=<分类>`（10 月旧聊天的 6.1 / 6.2 按钮正好进对应分类、6.0 回分类卡）；没有可看的回 DMS 主菜单卡。原「快捷按钮子菜单 + LINE 视频消息 + 站点配置 `pearnly_dms_manual_*`」删除；DMS 富菜单与菜单卡不动 |
| `scripts/production/configure-dms-runtime.py` | 不再写 `pearnly_dms_manual_*`（旧 bench 上留着的键无人读） |
| 格子图 / 卡片图标 | 新图标 `play`；`line_menu_text.declared` 认 `MANUAL`；ERP、Cowork `tiles/manual-<语言>.png`、`card/manual.png` 新增（Cowork 的先画好不用），原有格子逐字节不变 |
| 目录源（不进镜像） | `infrastructure/line-tutorials/erp.json`（收款三条，地址未填 = 不显示）、`cowork.json`（空）、`dms.json`（三条，地址取自公开频道 @pearnlyth）、README；`scripts/publish-line-tutorials.py <产品> [--upload]` |
| 检查 | 新 `tests/test_line_tutorials.py`（Development checks 新步骤）；`tests/test_dms_menu_manual.py` 改写；`tests/test_line_menu_card.py` 加 `ManualCell`；ERP `test_line_intake.py`、Cowork `tests/test_cowork_line_intake.py`、`tests/test_erp_collection_line.py`、`scripts/production/test-dms-runtime.py` 跟着改 |
| 登记 | 共用件 `line-tutorials`（入口 erp / cowork / dms.line.chat）；产品地图 `erp.line.menu.manual`、`cowork.line.menu.manual`、`dms.line.menu.manual`；发现器认 `MANUAL` 与 DMS `menu/manual.py` |

## 12-02 增量

- 收款三集换成重传后的新地址（旧的三条已从频道删除）：第 9 集 `6RQpn8tZ2Fs`、第 10 集 `Zt179DOzO5c`、第 11 集 `q3LFCz_9kgY`；从 YouTube 公开 oEmbed 只读核对，片名与集数一一对应。
- 目录支持**不对应菜单格的分类**（如 ERP「仓库与库存」、Cowork「银行对账」）：分类写 `code` + 四语 `name`（代替 `cell`），分类行用产品「使用手册」那一格的图标与配色
  （ERP / Cowork `card/manual.png`，DMS `menu-6.png`，三个产品同一做法）。校验扩展：`cell` 与 `code` / `name` 不能同时写、分类只认 `cell` / `code` / `name` / `topics`、
  `code` 格式同主题键且不能与产品菜单格同名、分类 `code` 不重复、`name` 四语齐全且各语言不重复；一个地址只给一条主题（跨两种分类）。产品不给 `other` 时这类分类不显示。
- Cowork 第 6 格**不打开**（用户 12-02「cowork 那边可以先不放视频」；没内容的入口不算交付）。
- 以后 Cowork 有视频：先登记并上传 `cowork.json`，再把 `MANUAL_SHOWN` 改 True 随一批部署（第 6 格是富菜单图上的格子，锁 → 使用手册要换图、每频道新建 28 套，传目录本身变不出来）。
- 自带名的分类与菜单格分类的标题重名，校验不拦（服务端不知道格的译文）；登记时人工核对。
- 用户 12-02 定（主会话转）：Q1–Q5 全按对照表建议——只放新录的，旧片、总览 / 宣传片都不放。目录最终内容：DMS 现有 3 条不变；ERP 只放收款 3 条（菜单格「收款录入」下）；Cowork 先不放。即上表 6 条，无需再登记。
- 画面里的 Express 字样：12-02 抽帧看片，第 9、10、11 集都有（ERP 网页 / CC 界面自身的「ซิงค์ Express」「โฟลเดอร์ข้อมูล Express」等）。用户 12-02（主会话转）：「不用打码，没关系」——三集照放；LINE 里显示的标题与文案仍不写 Express。
- R2 已上传（主会话 12-02，对应 4412a661d）：erp、dms 两份，外部读回 200、与源文件逐字节一致；cowork 未传（404）。

## 12-02 交互改为快捷按钮（用户：「按功能，选收款后，出现1，2，3， 视频主题名字，点击后跳转，用快捷按钮」）

- 选功能：保持分类卡（主会话定，同 12-01 卡片菜单）。
- 选了功能：回**一条文字**——现成那句「Choose a topic to play its video」+ 逐行「编号 完整标题」；下面是 LINE 原生**快捷按钮**，
  每条主题一个，URI 动作，点了直接开 YouTube（LINE 文档：快捷按钮支持 URI 动作，标签 ≤20 字，最多 13 个）。
  标签「编号 标题前段」截到 20 字，不截断在泰文组合符中间（`tutorials.label_of`）。只有 1 条也照样出这一步（三产品同一套）。
- 一个功能下可看的主题最多 13 条：多了校验不过、上传脚本拦住，不会有视频悄悄不显示。
- 快捷按钮只挂在最后一条消息上：ERP / Cowork 答题中看手册，**分类卡之后**照旧重出当前这道题，**主题那一步之后不再接**（否则按钮看不到）；DMS 本来就不重出。
- 打字发「1 / 2 / 3」不认成主题（主会话定：数字照原规则认菜单格）。
- 目录文件结构不变，R2 上已传的两份不用重传。
- 文案：新增 0、改动 0。

## 12-02 DMS 不分功能（用户：「dms那边功能很少，就做汇总吧，点使用手册，就出现各视频的按钮点击后跳转，就不要功能这一步了」）

- 共用件 `tutorials.answer(..., grouped=)`：产品自己声明分不分功能（ADR-009 口径，不写「if DMS」）。DMS `menu/manual.py` 声明 `GROUPED = False`；ERP、Cowork 用默认（分）。
- 不分时点「使用手册」直接回一条文字（现成那句 + 全部视频按目录顺序连续编号、完整标题）+ 快捷按钮，点了开 YouTube；超过 13 条放不下时退回分类卡（不丢视频）。
- 旧聊天里的分类按钮（6.1 / 6.2）照样出该分类那一条；认不出的（6.0）回全部视频。
- `dms.json` 结构不变（分类照留，以后改回只改 `GROUPED`），R2 不用重传。

## 目录（第一批内容）

| 产品 | 分类 | 主题 | YouTube |
|---|---|---|---|
| DMS | portal（进入 DMS） | ตั้งค่าครั้งแรก（首次设置） | https://youtu.be/w6LfhValnQ8 |
| DMS | customer（客户资料） | จัดทำข้อมูลลูกค้า（建立客户资料） | https://youtu.be/Exx-jFaG9KY |
| DMS | booking（订车） | จัดทำใบจอง（新建订车单） | https://youtu.be/YKyLuja5Ldg |
| ERP | collection（收款）1 | รับชำระหนี้ด้วย CC | https://youtu.be/6RQpn8tZ2Fs（频道「ERP ตอนที่ 9」） |
| ERP | collection（收款）2 | รับชำระหนี้บนเว็บ Pearnly ERP | https://youtu.be/Zt179DOzO5c（「ตอนที่ 10」） |
| ERP | collection（收款）3 | รับชำระหนี้ผ่าน LINE | https://youtu.be/q3LFCz_9kgY（「ตอนที่ 11」） |

地址取自公开频道页 `youtube.com/@pearnlyth/videos`（12-01 只读，22 条；没登录、没操作账号），与本机 `正式版/DMS教程/` 三条片名一致。
主题标题在目录里四语（不在术语表）。ERP 收款三条 12-01 晚从公开频道页只读核对（地址打开即对应片名），泰文用片名原文，中英日按官方简短写法：

| # | ไทย | 中文 | English | 日本語 |
|---|---|---|---|---|
| 1 | รับชำระหนี้ด้วย CC | 用 CC 收款 | Collect payments with CC | CC で入金を記録 |
| 2 | รับชำระหนี้บนเว็บ Pearnly ERP | 在 Pearnly ERP 网页收款 | Collect payments on the Pearnly ERP web | Pearnly ERP の Web で入金を記録 |
| 3 | รับชำระหนี้ผ่าน LINE | 在 LINE 收款 | Collect payments in LINE | LINE で入金を記録 |

## 文案

新增 5 条（四语）：`User manual`（使用手册 / คู่มือการใช้งาน / 使い方マニュアル，同 DMS `TXT_MANUAL_PICK`）、`Video guides`（教程视频 / วิดีโอสอนการใช้งาน / 動画ガイド，同 DMS `rich.manual.sub`）各在 ERP、Cowork；
`Choose a topic to play its video`（pearnly_core，同 DMS `TXT_MANUAL_PICK_SUB`）。改动 0。
删除 4 条 DMS 词条（不再有快捷按钮子菜单和「暂未上线」）：`TXT_MANUAL_NOT_READY`、`dms.manual.quick.setup / customer / booking`；
`TXT_MANUAL_SETUP / CUSTOMER / BOOKING`（首次设置 / 建立客户资料 / 新建订车单）保留，作三条视频的标题（内置与 `dms.json` 同字）。
DMS 富菜单格上的字（Manual / 使用手册 / คู่มือ / マニュアル）不动；ERP 的 msgid `Manual` 已是「手动」，所以 ERP / Cowork 用 `User manual`。

## 上线顺序（重要）

1. 上传 DMS 目录：`python3 scripts/publish-line-tutorials.py dms --upload`（旧代码不读它，先传后传都无害）。没传也不出事：DMS 用内置三条。
2. 部署：ERP 每个频道新建 60 套富菜单（第 6 格图变了）；Cowork、DMS 富菜单不变、不重发。
3. ERP 收款视频上 YouTube 后：改 `erp.json` 填地址 → `publish-line-tutorials.py erp --upload`，10 分钟内出现，不部署。

## 真机清单（三星 SM-A146P，测试官方号，测试账号）

- **ERP（testerp）**：底部右下第 6 格是「使用手册」图（泰 / 中 / 英 / 日各看一眼），其余格不变；点第 6 格 / 卡片第 6 行 / 打「6」→ 分类卡（收款）→ 点收款回一条文字「1 / 2 / 3 + 完整标题」，下面 3 个快捷按钮，逐个点开核对是第 9 / 10 / 11 集；泰文标签没有半个字；收款答到一半点使用手册，分类卡后那一步重出，点了收款后快捷按钮在最下面能点；只有盘点权限的账号也看得到。
- **Cowork（testcowork）**：第 6 格仍是锁、富菜单与卡片同改动前；打「6」回整张卡。
- **DMS（testdms）**：dms.json 已传 R2；富菜单「คู่มือ」/ 菜单卡第 6 行 / 菜单态打「6」→ 直接回一条文字（1 首次设置 / 2 建立客户资料 / 3 新建订车单，按手机语言）+ 3 个快捷按钮 → 逐个点开核对是 DMS ตอนที่ 1 / 2 / 3；泰文标签没有半个字；订车逐问中途点手册，回来接着答；DMS 其余菜单项照旧。
- 原有格点下去照旧：盘点经 LIFF 打开、相机授权照旧（`*.scan.line.stocktake.liff-camera`）。

真机记录按产品地图固定格式写在本文件下方。

## 验证状态

- 本地：ERP LINE 单测 181、Cowork 72、`test_line_tutorials` 18、`test_dms_menu_manual` 15、`test_line_menu_card` 15、`test_erp_collection_line`、`test_line_surfaces`、`test_line_menu_publish_lock`、`test-dms-runtime`、`check-dms-offline` 通过；
  `check-copy` 拦截 0、`check-architecture`、`check-impact`、`check-external-writes` 通过；`check-product-map` 只剩 4 处「需真机记录」（erp / dms 使用手册、两产品盘点相机），合入前真机补。
- code-review medium：两轮。第一轮真问题 1（收款格旧测试，已修）；第二轮 0（提醒的「部署前先传 DMS 目录」已由内置兜底解决，webhook 读 R2 超时已降到 2 秒并加失败短缓存）。
- 未做：真机、部署、R2 上传。全闸门、候选三车道结果见下。

## 真机记录（train-1202，C 窗口 12-02 做）

真机记录 | erp.line.menu.manual | 2026-12-02 | 075d7573b | 三星 SM-A146P · LINE · ERP-TEST · testerp 副本（测试机1） | 通过 | 富菜单右下「使用手册」→ 卡片只「收款录入」→ 主题文字 3 行 + 3 个快捷按钮 → 依次开 YouTube 第 9/10/11 集；菜单卡第 6 行、打「6」同；收款答题中看手册后重出「输入客户编号或名称」、点主题后不接收款题；四语（中/泰/英/日）标题正确
真机记录 | erp.scan.line.stocktake.liff-camera | 2026-12-02 | 075d7573b | 三星 SM-A146P · LINE LIFF · testerp 副本（测试机1） | 通过 | 富菜单「盘点」经 LIFF 打开盘点页（已登录）→ 开始盘点 → 扫码 → LINE 相机授权「仅允许本次」→ 读测试机屏幕 Code128「P-000028」→ 认出 ใหม่ 1202T-5；未提交
真机记录 | dms.line.menu.manual | 2026-12-02 | 075d7573b | 三星 SM-A146P · LINE · DMS-TEST · testdms 副本（测试机1） | 通过 | 富菜单「使用手册」直接回主题文字 + 3 个快捷按钮（不出分类卡）→ 依次开 YouTube 第 1/2/3 集；菜单卡第 6 行、打「6」同；订车第一问中看手册后会话不丢；四语（中/泰/英/日）正确
真机记录 | cowork.scan.line.stocktake.liff-camera | 2026-12-02 | 075d7573b | 三星 SM-A146P · LINE LIFF · testcowork 副本（测试机1） | 通过 | 富菜单「库存盘点」经 LIFF 打开盘点页（已登录）→ 123 → 开始盘点 → 扫码 → LINE 相机授权「仅允许本次」→ 读测试机屏幕 Code128「P-0004」→ 认出 ข้าวหอมมะลิ ตราฉัตร 5 กก.；未提交
