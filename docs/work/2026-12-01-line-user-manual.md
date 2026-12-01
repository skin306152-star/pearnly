# ERP / Cowork LINE「使用手册」（教程视频入口）

- 分支 `pearnly/line-tutorial-menu-5c7aac`，基线 `origin/main = 228c6e96d`。
- 需求：用户 2026-12-01「和 dms 一样的使用教程，line 这边加个菜单……按功能分类……点收款弹出 1、2、3 视频主题，点了出对应的视频教程；先只加菜单，视频还在剪；erp 和 cowork 都用」。
  补充：「视频剪辑好发布到 line 还会部署一次吗？如果上传视频不部署就按上面的操作……再加一个在 YouTube 看」。
- 评估（主会话审定）：`~/pearnly-devtools/handoff-1201/LINE使用教程菜单-评估.md`（第 17 节为不部署加视频与 YouTube）。主会话定：入口名「使用手册」、右下第 6 格、人人可见；
  三步不跳层；分类与主题都用卡片；目录放 R2（Q11）；YouTube 按钮放视频后的小卡（Q12）；只做 ERP 收款分类、Cowork 目录为空；DMS 不动；旧教程片不放；旧富菜单清理不在本批（方案存 `~/pearnly-devtools/handoff-1201/LINE富菜单旧套清理-方案.md`）。

## 做了什么

| 位置 | 内容 |
|---|---|
| `pearnly_core/line_ui/tutorials.py`（新共用件 `line-tutorials`） | 读 R2 目录 `https://media.pearnly.com/line-tutorials/<产品>.json`（有人点时才读，缓存 10 分钟，另存上一次好版本 24 小时；404 = 空目录）；校验（四语标题、https、视频必带封面、YouTube 域名、编码不重复）；分类卡 → 主题卡（编号 1 起）→ LINE 视频消息 + 可选「在 YouTube 观看」小卡；只有 YouTube 的主题点行直接打开 YouTube。没有可播内容 → 回 `None`，产品回主菜单卡 |
| ERP `integrations/line_menu.py`、Cowork `line/menu.py` | `MANUAL = "manual"`、`MANUAL_INDEX = 5`、`MANUAL_SHOWN = True`（改 False：第 6 格回到锁、卡片不画第 6 行）；`TEXT` / `COLORS` 加一格；富菜单每一套都画第 6 格（不进权限组合，套数不变：ERP 60、Cowork 28），动作 `a=tut` |
| ERP `line_chat_menu.py`、Cowork `chat_menu.py` | 菜单卡第 6 行（编号 6）、打「6」/ 打格子标题 = 点第 6 格；`tutorial(data)` 组装分类（取功能格的标题、图标、配色）；「请先选择类型」那张卡不放第 6 行 |
| ERP / Cowork `handlers.py` | postback `a=tut…`：已绑定、开了 LINE 即可（不要功能权限）；不动会话，回复后按现有规则重出当前题 |
| 格子图 / 卡片图标 | `scripts/line_menu_tiles.py` 新图标 `play`；`line_menu_text.declared` 认 `MANUAL`；两产品 `tiles/manual-<语言>.png`、`card/manual.png` 新增，原有格子逐字节不变 |
| 目录源（不进镜像） | `infrastructure/line-tutorials/erp.json`（收款三条，地址未填 = 不显示）、`cowork.json`（空）、README；`scripts/publish-line-tutorials.py <产品> [--upload]` 校验后 wrangler 上传 |
| 检查 | `tests/test_line_tutorials.py`（新，Development checks 新步骤）；`tests/test_line_menu_card.py` 加 `ManualCell`；ERP `test_line_intake.py` 4 条、Cowork `tests/test_cowork_line_intake.py` 2 条新用例，原有菜单卡用例补第 6 行 |
| 登记 | 共用件 `line-tutorials`；产品地图 `erp.line.menu.manual`、`cowork.line.menu.manual`；发现器认 `MANUAL` 格 |

## 文案（新增 4 条，四语；改动 0）

| msgid | zh | th | ja | 用在 |
|---|---|---|---|---|
| User manual | 使用手册 | คู่มือการใช้งาน | 使い方マニュアル | 第 6 格 / 卡片第 6 行标题、分类卡标题（同 DMS `TXT_MANUAL_PICK` 的译文） |
| Tutorial videos | 教程视频 | คลิปสอนการใช้งาน | チュートリアル動画 | 第 6 格说明小字 |
| Choose a topic to play its video | 选择一个主题播放教程视频 | เลือกหัวข้อเพื่อเปิดดูคลิป | トピックを選ぶと動画を再生します | 主题卡副标题（同 DMS） |
| Watch on YouTube | 在 YouTube 观看 | ดูบน YouTube | YouTube で見る | 视频后小卡按钮 |

分类卡副标题沿用已有「Choose an item to continue」，分类行标题沿用功能格标题（收款 = 「Record collections / 收款录入」）。
主题标题在目录里四语（不在术语表）：收款三条暂用片名草稿（泰：รับชำระหนี้ด้วย CC / รับชำระหนี้บนเว็บ Pearnly ERP / รับชำระหนี้ผ่าน LINE），视频窗口给定稿后改目录即可，不改代码。

## 加一条视频（上线后，不部署）

1. 转码 mp4（H.264 + AAC，≤200MB）+ 封面 JPEG（≤1MB），文件名带版本，wrangler 传 R2 `pearnly-media`（上传前不访问新地址）。
2. 改 `infrastructure/line-tutorials/erp.json` 那条的 `video` / `preview`（/ `youtube`），提交。
3. `python3 scripts/publish-line-tutorials.py erp` 看清单 → `--upload`。最多 10 分钟后 LINE 里出现。

## 上线影响

- 部署 surfaces 步骤会给每个 ERP 频道新建 60 套、每个 Cowork 频道 28 套富菜单（第 6 格图变了）；旧套不删（离 1000 上限远，清理是后续项）。
- 目录还没上传时（R2 404），点第 6 格回主菜单卡；上传收款视频与目录后自动出现，不再部署。

## 真机清单（三星 SM-A146P，testerp / testcowork 测试官方号，测试账号）

1. ERP 底部右下第 6 格是「使用手册」图（泰 / 中 / 英 / 日各看一眼），其余格不变。
2. 目录未上传：点第 6 格、卡片第 6 行、打「6」都回主菜单卡（卡上有第 6 行）。
3. 上传测试目录（可先用一条测试视频）后 ≤10 分钟：第 6 格 → 「收款」分类卡（只一行）→ 主题卡 1、2… → 点一条在 LINE 内播放、封面对；填了 YouTube 的下面有「ดูบน YouTube」，点开 YouTube。
4. 收款答到一半点第 6 格看视频，那一步随后重出。
5. 只有盘点权限的账号也能看到收款分类。
6. Cowork：底部第 6 格是「使用手册」图；目录为空时点进去回主菜单卡。
7. 富菜单原有格（采购 / 销售 / 盘点 / 收款、Cowork 三格）点下去照旧；盘点经 LIFF 打开、相机授权照旧（`*.scan.line.stocktake.liff-camera`）。

真机记录按产品地图固定格式写在本文件下方。

## 验证状态

- 本地：ERP LINE 单测 181、Cowork 71、`test_line_tutorials` 15、`test_line_menu_card`、`test_line_surfaces`、`test_line_menu_publish_lock` 通过；`check-copy` 拦截 0、`check-architecture` 通过、`check-external-writes` 通过。
- 未做：全闸门、候选三车道、code-review、真机、部署、R2 上传。
