# 派给哪台电脑：统一规则施工记录（2026-12-14）

评估见 [2026-12-14-device-routing-audit.md](2026-12-14-device-routing-audit.md)。主会话 12-14 审定：按统一规则施工，ERP、Cowork 两产品一起改，
落在共用的 `route_contracts`，不发 CC 桌面版；公共读取也「发起的这台优先」；失败 / 读回空 / 领了超时立刻换下一台，全部试过才停；
让最多 15 秒；11-17 兜底口径不变；「结果不明钉回原电脑、防重写」不得削弱。

分支 `pearnly/device-routing-fix`，基线 `origin/main` = `a70570e4a`。

## 规则（一条，两产品共用）

候选顺序：**发起的这台**（提交人此刻在用的对话页开在哪台 CC 的窗口里）→ **提交人名下其他在线的电脑** → **公司里能替他做的电脑**
（11-17：他名下一台在线、够得到的都没有才替）→ 都不在线排队。

- 「发起的这台」怎么认：CC 窗口里的对话页 12-04 起每次心跳带 `attention_device`（页面编号），站点现在把它存到电脑行
  （`page_device`）；提交人最后在用的页面（`assistant.attention.last_device`，页面报「在看」时记）对上哪台，就是哪台。浏览器、手机、
  LINE 发起的认不出，从第 2 步排（同以前）。CC 窗口刚打开、下一次心跳（约 1 分钟）之前也认不出，同上。
- 拉模式下「先给」= 来领的电脑不是发起的这台、而发起的这台在线也能做，就让一让；这件可以领了 15 秒（`PREFER_SECONDS`）还没人领，
  谁来谁做，不卡住。
- 换台：读请求（ERP `cc_desktop.requests`；Cowork `request_service`、读账套资料 `connections.refresh`）领走的电脑报失败或领了超时，
  还有没试过、在线、能做的电脑就记下这台（`tried_devices`）、回到排队给别的，试过的那台不再领这件；全部试过才按失败收尾。
  ERP 主档整读交回的内容不能用（`masters._land` 回 `masters_invalid`：读不出；fix-guide-held 合入后还包括科目表为空）时，
  `_sync_once` 换一台没试过的再读。写账（ERP `jobs`、Cowork `transport`）普通失败回到排队后，刚失败的那台先让给提交人别的在线电脑
  （15 秒内）；等账套（整本账套的事）不算失败。
- 不变：黏住的那台（主档索引没重建）不让；定时任务只归读文件夹的那台；**结果不明钉回原电脑**（`jobs._recover` / Cowork
  `_redeliver` 一行没动，场景测试守住）；写者锁、3 次转人工、替写的旧件闸都不变。

## 改动

| 位置 | 改了什么 |
|---|---|
| `pearnly_core/cc_desktop/wire/route_contracts.py` | `Peer.page`；`origin`、`yields`、`order`、`next_try`、`tried_of` / `with_tried`、`stored_page`；`decide` 多 `origin` / `tried` / `waited`（不给 `waited` 与以前完全一样） |
| `cc_desktop/devices.py`、`machine.py` | 心跳存页面编号（报离线清掉，旧版不报不动）；`peers()` 带 `page`；`origin(actor)` |
| `cc_desktop/jobs.py`（ERP 写账） | 领单时传发起的这台、刚失败的那台、可领了多少秒 |
| `cc_desktop/requests.py`（ERP 读） | 领取让位与试过的不再领；失败 / 领了超时换台；`untried`、`create(tried=)`；视图带 `device` / `tried` |
| `pearnly_erp_portal/express/masters.py` | `_sync_once`：交回的整读不能用就换一台没试过的再读（`_read_again`） |
| `pearnly_cowork/companion/heartbeat.py`、`devices.py`、`credentials.py` | 心跳存页面编号；池里各台带 `page` |
| `companion/transport.py`、`queue_heads.py`（Cowork 写账） | 同 ERP 写账 |
| `companion/request_service.py`（回读、查单、核单、科目历史） | 同 ERP 读 |
| `connections/refresh.py`（读账套资料） | 按账套读的领取让位、试过的不再领；失败 / 领了超时换台 |
| DocType | `Pearnly CC Device` / `Cowork CC Desktop Device` 加 `page_device`；`Pearnly CC Request` / `Cowork Companion Request` / `Cowork ERP Refresh` 加 `tried_devices`（只读，空值 = 以前的行为，不用补丁） |
| 术语表 | 字段标签两条（Page In Use、Tried Computers）四语，`i18n-build` 重生成翻译包 |

线上形状不变：领取、交回、心跳的请求体与回复都没动；CC 桌面版不发版。

## 同类核对（按类通用）

派给电脑的每一类都过了一遍（评估表 R1–R10、W1–W6）：

- 已接统一规则：W1 直写 / W2 代录 Express / W4 收款、库存单、照写补齐（同一个写账队列，两产品）；R2 读账套资料（ERP 整读、Cowork
  按账套读）；R3 主档变化标记、R5 未收发票（ERP 共用读通道，同一个 `lease_next`）；R4 科目历史、R6 回读 / 对话查单、R7 核单（两产品）。
- 不用改：R1 整目录读（各台各读一份取并集）；R8 读文件夹、R9 取日志（定向那一台）；W3 MR.ERP 代录（只给选定的那台）；W5 定时任务
  （冻结给读文件夹的那台，11-17 口径）；W6 写后核对（随写账件同一台）；R10 心跳带回的东西（各台报自己的）。

## 与相邻分支

- `pearnly/fix-guide-held`（3707b1739 起）：Cowork `collector.ingest` 把空科目表判失败（`ERR_CHART_EMPTY`）交给 `refresh.finish`、ERP
  `_land` 空科目表不存不落库。**评估里 ERP「空也照写」那条路径它已覆盖**，本分支不重复。本分支让 `refresh.finish` 收到失败就换台、
  `_sync_once` 收到 `masters_invalid` 就换台——**两个合在一起，「一台读回空科目表」才会自动换别的电脑再读**；只合本分支时，空科目表
  仍按「成功」收（同今天），换台只对电脑明确报的失败、领了超时生效。同一文件 `express/masters.py`：它改 `ensure` 末尾与 `_land`，
  本分支改 `_sync_once`，不同函数、不交叠。建议它先合。
- `pearnly/fix-ghij-bcd2c2`：CC 桌面版主档读不出时报失败（K），走的正是本分支的「失败就换台」。只改 `companion/` 与写入计划，
  与本分支没有同一文件。
- `pearnly/line-decision-shared-696112`：同改 `tests/test_companion_contract.py`（它在文件末尾加类，本分支插在 `CloudExpressWire` 之后）、
  `.github/workflows/development.yml`（它在 424 行附近，本分支在 302 行附近）、`scripts/impact/shared-parts.toml`（它改 express-rules 的
  `entries` 一行，本分支改 cc-desktop 与 assistant 的 `not_entries`）。都不是同一段，后合的变基即可。

## 验证

### 本地（已做）

- 纯规则单测 `tests/test_cc_device_routing.py`（15 条，进 CI）。
- 模拟电脑走真实领取 / 交回接口的场景测试（一人两台 + 同事一台）：
  - ERP `test_cc_desktop_channel.DeviceRouting`（13 条）：在用的这台先写、另一台最多等 15 秒；浏览器发起任一台马上写；在用的这台离线 /
    够不到不卡；写失败先让给他另一台、没有别的才回原台；等账套不换台；他名下都不在线才替写；**结果不明仍只回原电脑**（发起的这台
    在线也不给）；心跳存 / 清页面编号；公共读先给在用的这台、15 秒后谁来谁读；读失败换没试过的、全部试过照实停；读领了超时换台；
    产品判结果不能用后换台。
  - Cowork 按需读 `test_cowork_companion_requests.DeviceRoutingTests`（5 条）：回读先给在用的这台；浏览器发起任一台、15 秒后不再让；
    回读失败换他另一台、他名下都试过才停；科目历史失败换到同事的电脑；领了超时换台。
  - Cowork 读账套资料 `test_cowork_any_set_catalog.DeviceRouting`（4 条）：读失败 / 读回空（`ERR_CHART_EMPTY`）换另一台、期间状态是
    「正在读」不是「读不到」；两台都失败才照实说；先给在用的这台；领了超时换台。
- 契约 `test_companion_contract.PageDeviceWire`：心跳照旧带 `attention_device`，两个站点都交给同一个 `stored_page`，页面造的编号认得
  （只加检查，不改形状）。
- 原有测试照跑通过：`test_cc_desktop_channel`、`test_cowork_express_dispatch`、`test_cowork_cc_desktop_devices`（两处夹具补了新列 /
  新字段，没删断言）、`test_cowork_companion_requests`、`test_cowork_any_set_catalog`、`test_cowork_readback`、`test_cowork_folder_intake`、
  `test_cowork_express_account_sets`、`test_erp_express_direct`、`test_erp_collection(_cc)`、`test_companion_contract` 等。
- `check-architecture` 0 违规；`check-impact` 登记对齐（新调用方写进 `not_entries` 并写明守它的测试）；`check-product-map` 一致；
  `check-copy` 无拦截；`check-unbounded-queries` 未超基线。

全闸门、候选离线、Flows、code-review 结果见文末「闸门记录」。

### 实验栈（模拟电脑）与测试机 1（待排）

只有一台 Windows（测试机 1），按主会话的三条：

(a) 实验栈里的模拟电脑：上面三组场景测试已经用模拟电脑走了真实的领取 / 交回接口（含注入失败、读空、超时、离线），**换台、让位、
防重写这几条分支只有模拟证据**。实验栈全站（真 Frappe + 真库）再跑一遍同样的场景要等本机重活空出来，排在候选离线之后。

(b) 测试机 1 当「发起的这台」，模拟电脑当「名下另一台 / 同公司另一台」（实验栈或测试租户上用同一账号登记一台模拟电脑，按 3 秒节奏
领单）。从真实入口走：
1. 测试机 1 的 CC 窗口里走引导上传一张采购票 → 读账套资料、写账都落在测试机 1（读回电脑行 `lease_device` / 推送记录 `written_by_device`）；
2. 同一账号在浏览器里提交 → 测试机 1 或模拟电脑都可以，不落同事那台；
3. 测试机 1 上把这本测试账套临时改名（读不到）→ 读账套资料 15 秒内换到模拟电脑、引导卡显示「正在读」而不是「读不到」；改回；
4. 测试机 1 退出 CC → 模拟电脑马上接；
5. 写账中途断测试机 1 的网 → 这件钉回测试机 1，模拟电脑领不到（防重写）。
测试机 1 现在归同行判定窗口，要用时先报主会话排队。

(c) 测试机 1 上再开一个 Windows 账户跑第二个 CC：**可行**。设备密钥按 Windows 账户存（`%APPDATA%\Pearnly\companion.json` 加
`HKCU\Software\Pearnly\CC Desktop` 备份，DPAPI 只有本账户能解），第二个账户第一次打开 CC 会生成自己的密钥、在站点上是另一台电脑；
单实例锁 `PearnlyCompanionSingleInstance` 不带 `Global\` 前缀，只管本会话，两个账户各开一个不冲突。条件与要先确认的：两个账户都保持
登录（快速切换用户，不注销）；第二个账户要能打开同一本测试账套（S 盘映射 / 权限，测试机 1 已有 skin3 等账户可用）；两个 CC 的本机
端口（默认 8765，启动器遇占用会换）第一次实测时看一眼日志；两台在站点上同名（同一电脑名），看记录时按设备号分。可行就把 (b) 的
「模拟电脑」换成第二个账户的真 CC，场景 1–5 全部真机跑一遍；这样只剩「两台物理电脑之间的网络 / 账套映射差异」是模拟证据。

### 第二车补验结果（12-14，拼车 HEAD 278211ac0，含本分支 e33c52c2a）

- 合入无冲突；全闸门 323 步（产品地图真机记录那条由第二车补齐）；Flows 76 条 / 151 格全过，含 erp.company.connect / create / settings。
- 真实入口：只有测试机 1 一台在线，本轮 ERP 写账 `written_by_device` 全是测试机 1。场景 1 记「部分」（落在发起的这台，但无别的电脑可比）；
  场景 2–5 记「没测到（无第二台）」。
- 第二个 Windows 账户 cc2 没建：建账户要设密码、要在测试机屏幕上交互登录，按规矩由用户本人做。建好后再排一轮跑场景 1–5。
- 带电脑名的新文案没在真实入口看到（没造出「读失败」的卡）；只见过旧的「CC 桌面版不在线，无法读取此账套的科目表」（源码 CC 连旧地址时）。
  新文案目前只有单元测试证据。
- 测试机 1 已还原正式版 CC 1.12.27。

## 文案（要改已有文案，先给用户看）

照主会话：先照现有文案做通（已做，失败卡仍是现有那句）。要改的清单（`{0}` 换成电脑名，几台用「、」连）：

| 键 | 语言 | 原文 | 新文 |
|---|---|---|---|
| `cowork.masters.failed` | 中 | 无法读取此账套的科目表。请确认该电脑上的 Express 能打开此账套。 | 无法读取此账套的科目表。请确认 {0} 上的 Express 能打开此账套。 |
| | 英 | The computer could not read this account set's chart of accounts. Check that the account set opens in Express on that computer. | The computer could not read this account set's chart of accounts. Check that the account set opens in Express on {0}. |
| | 泰 | คอมพิวเตอร์อ่านผังบัญชีของชุดบัญชีนี้ไม่ได้ กรุณาตรวจสอบว่าเปิดชุดบัญชีนี้ใน Express บนคอมพิวเตอร์เครื่องนั้นได้ | คอมพิวเตอร์อ่านผังบัญชีของชุดบัญชีนี้ไม่ได้ กรุณาตรวจสอบว่าเปิดชุดบัญชีนี้ใน Express บน {0} ได้ |
| | 日 | パソコンでこの会計データの勘定科目表を読み込めませんでした。そのパソコンの Express でこの会計データを開けるか確認してください。 | パソコンでこの会計データの勘定科目表を読み込めませんでした。{0} の Express でこの会計データを開けるか確認してください。 |
| `cowork.masters.update_needed` | 中 | 请更新该电脑上的 CC 桌面版以读取此账套的科目表。 | 请更新 {0} 上的 CC 桌面版以读取此账套的科目表。 |
| | 英 | Update CC Desktop on that computer to read this account set's chart of accounts. | Update CC Desktop on {0} to read this account set's chart of accounts. |
| | 泰 | กรุณาอัปเดต CC เดสก์ท็อปบนคอมพิวเตอร์เครื่องนั้นเพื่ออ่านผังบัญชีของชุดบัญชีนี้ | กรุณาอัปเดต CC เดสก์ท็อปบน {0} เพื่ออ่านผังบัญชีของชุดบัญชีนี้ |
| | 日 | この会計データの勘定科目表を読み込むには、そのパソコンの CC デスクトップを更新してください。 | この会計データの勘定科目表を読み込むには、{0} の CC デスクトップを更新してください。 |

`{0}`：失败时 = 试过的那几台（`tried_devices` 的电脑名）；要更新时 = 够得到这本账套的那几台。ERP 公司页「同步失败」那句本身不提电脑，
不改字，只在失败原因后面带上试过的电脑名（同现有原因码的显示方式），同样等批准后再做。用户同意后按 `scripts/i18n/copy-approved.tsv`
登记、再改代码。

### 文案改动已做（用户 12-14 经主会话同意）

- Cowork：新增 `cowork.masters.failed_on`、`cowork.masters.update_needed_on`（文字就是上表的新文，四语）。原键 `cowork.masters.failed` /
  `cowork.masters.update_needed` **不改字、照旧保留**：`cowork.masters.failed` 也被当作原因码存进推送记录、按词条显示（`tools._choices_view`
  抛的、`v0_0_28` 补丁迁过的存量），直接给它加 `{0}` 会让这些地方显示出字面的 `{0}`。知道是哪几台时（`account_masters.view` 新给
  `computers`：读不到 = 读过它的电脑，含试过的与最后领它的那台；要升级 = 够得到它的电脑）用新键带电脑名（`push.application.service.masters_message`，
  中文 / 日文用「、」，英文 / 泰文用「, 」），认不出时照旧用原来那句。登记在 `scripts/i18n/copy-approved.tsv`（2026-12-14，本记录）。
- ERP：公司页「同步失败」那一行原因后面接「 · 电脑名」（`ERP Company.express_sync_computers`，只在失败时记：读过那件整读的电脑，含试过的；
  `masters._record` / `_computers`，`company.js` 显示）。不新增文字，只多一个字段标签「Tried Computers」四语。
- `check-copy --report`：新增 7（字段标签 5、两条新句子），改动 0，拦截 0，标黄 2（两条新句子长度 R-LEN↑，与原句同长）。

## 部署与发版

- 服务端：随下一批正常部署（两产品，迁移只加字段）。**不发 CC 桌面版**：12-04 以后的版本都带页面编号；更旧的版本认不出发起的这台，
  只是从第 2 步排，其余规则照常。
- 发布顺序建议：`pearnly/fix-guide-held` 先合，本分支变基后再合（「读回空就换台」要两边都在）。

## 闸门记录

| 检查 | 提交 | 结果 |
|---|---|---|
| 本地全闸门 `gate.sh`（同 Development checks） | `6f8618752` | 通过，323 步全 ok（第一轮在 `78697c294` 拦两条：循环查库没写有界说明、心跳写页面编号没标「以最后为准」，已补） |
| 候选离线 `cand-local.sh offline`（生产镜像 `b27e0159`） | `6f8618752` | 通过，119 组，LANE EXIT 0 |
| 本地全闸门（文案改动后） | `7f266f2ee` | 通过，323 步全 ok |
| 候选离线（文案改动后） | `e33c52c2a` | 通过，119 组，LANE EXIT 0 |
| code-review（medium） | `7ef6a2578` 起 | 6 条（3 条要修、3 条小问题）全部修掉并补测试，见 `aa51f919a`：读坏过的电脑在没有别的可试时再来（不让一件挂着、不丢真原因）；回读换台包括能替读的同事电脑；参数 / 大小这类换哪台都一样的失败不换台；不等太旧领不了的发起电脑；读账套资料先判够不够得到再排先后 |
| 受影响 Flows（`--changed`，11 条 / 19 格） | — | **未跑**：要起回归实验栈；本机当时另有窗口的实验栈在跑流程，按「实验栈先问再起」排给主会话。名单：erp.company.masters.latest-tie、erp.company.masters.same-period、erp.express.waiting-computer、cc.machine.operator-ai、erp.company.actions、erp.cc.operator.intake.book-item、erp.express.send-concurrency、erp.office-actor、erp.writer-at-claim、cowork.office-writer、cowork.writer-at-claim |
| 共用件连带回归闸门（`check-impact`） | `6f8618752` | 登记对齐；命中 cc-desktop、assistant 两个共用件的入口逐个「没测到」：实机入口要测试机 1 与实验栈，见上「实验栈与测试机 1」 |

### 两台真电脑补验（12-14 晚，测试机 1 + 测试机 2，testcowork 拼车栈 88327d5e2，含本分支 09416aa48 的规则）

环境：testcowork 指向测试机 1 上的拼车实验栈；测试机 2（<测试机2电脑名>，正式版 CC 1.12.27，登录 pearnlyai）、测试机 1
（<测试机1电脑名>，CC 1.12.27，登录过 e2ecowork + pearnlyai）都够得到同一本测试账套 `\\<账套服务器>\d$\account\70exp\test`
（两台可达行规范键相同；测试机 2 临时加了 P:\70EXP 位置，验完去掉）。入口：测试机 2 的 CC 窗口 → 新对话 → 公司
มานะชัยบริการ → 账套「70EXP · 9.ข้อมูลทดสอบเวอร์ชั่น 1」→「采购」→ 上传票据图（真识别）→ 复核卡「写入」。票面单号前缀 SSW-，
供应商用账本里已有的 คาร์ทู ขนส่ง（ค019）。读回：推送记录 `written_by_device` / `write_route`；Express 账本复制 APTRN / STCRD 只读解析。

| 场景 | 做法 | 结果 | 证据 |
|---|---|---|---|
| 1 发起的这台优先（测试机 2） | 两台都在线、都可写；测试机 2 窗口里的对话页被认作 pearnlyai 最后在用的页面（`attention.last_device` = 测试机 2 心跳的 `page_device`） | **通过**：SSW-01 提交后 9 秒由测试机 2 写成（`written_by_device`=CCD-eb6f…，route own），测试机 1 没领 | Express：HP691214-091（SSW-01，117.70，ค019，52-02-00-00），只有一张 |
| 2 发起的这台不能做 → 本人名下另一台 | 测试机 2 设置 → 连接 →「暂停」（窗口照开，服务端看作不在线），同一对话上传 SSW-02 → 写入 | **通过**：由测试机 1 写成（CCD-6f14…，route own），卡片「SSW-02 成功 HP691214-092」 | Express：HP691214-092（SSW-02，128.40），只有一张 |
| 3 公司兜底（本人名下没有在线电脑 → 同公司电脑代写） | 要由 e2ecowork 发起：测试机 2 只登过 pearnlyai；测试机 1 是后台运行的源码 CC，没有可见窗口；内置浏览器也只登着 pearnlyai | **没测到（需人登录）**：e2ecowork 发起要在 auth.pearnly.com 新登录（与正式客户共用的登录主机，不代输密码）；pearnlyai 自己在两台都登过，造不出「本人名下没有在线电脑」；只有模拟证据（`DeviceRouting` 他名下都不在线才替写、`cowork_office_writer` 流程） | — |
| 4a 让位 15 秒（发起的这台在线却不来领） | 用户 12-14 同意的临时防火墙出站规则 `PearnlySSW-BlockCC`（只拦测试机 2 的 `companion.exe`，21:59:39–22:00:08）：SSW-03 21:59:36.97 建单后测试机 2 还没来得及领就被拦住；服务端仍认它在线（3 分钟内报过到） | **通过**：测试机 1 在 21:59:55.09 领走（建单后 18 秒 ≈ 让 15 秒 + 一次领单间隔），写成 HP691214-093 | Express：HP691214-093（SSW-03，139.10），只有一张 |
| 4b 读失败换台、全部试过才停 | 测试机 2 CC「回读」70EXP 测试账套 2026-12，同时在测试机 2 上独占打开（只读不改）`70EXP\TEST\APTRN.DBF` 3 分钟（22:17:35–22:20:35），两台读这本都会失败；测试站容器里 0.3 秒一次记下请求状态 | **通过**：22:18:04 测试机 2 领 → 22:18:43 报失败，`tried_devices`=[测试机 2]、退回排队 → 22:19:09 测试机 1 领 → 22:19:48 失败（account_busy），两台都试过才收尾 | 请求状态变化记录（`~/pearnly-devtools/ss-tp2/w9b.log`）；页面「回读 失败」 |
| 4c 读领了超时换台 | — | **没测到**：回读请求领取时限 `request_contracts.LEASE_SECONDS["express_read"]` = 900 秒，用户同意的防火墙规则每次最多 3–5 分钟，等不到超时；只有单测 / 模拟证据（`DeviceRoutingTests` 领了超时换台） | — |
| 4d 读回空科目表换台 | — | **没测到**：要一台读回的科目表为空，两本可用测试账套科目表都是满的（225 / 261 条），造不出；只有单测（`test_cowork_any_set_catalog.DeviceRouting` 读回空换台） | — |
| 带电脑名的新文案（`cowork.masters.failed_on` / `update_needed_on`） | 想用从没读过资料的 70EXP\DAT 造「读不到科目表」：锁住它的 GLACC.DBF 后在 CC 里选这本、上传 SSW-05 | **没测到**：两台共用的测试账套都读过科目表（读不到时照用旧表、不出失败卡）；唯一没读过的 70EXP\DAT 会计期间在 2013 年，票据卡在「单据日期不在所选账套的会计期间内」，走不到读科目表；SSW-05 没写入 | 只有单测证据 |
| 5 钉回原电脑防重写（回执丢失） | 同一条规则（22:02:10–22:05:22）：监视脚本看到 SSW-04 22:02:09 被测试机 2 领走后 1.4 秒加规则；测试机 2 在本机写成 HP691214-094（日志 `purchase HP691214-094 ok`），回执发不出去 | **通过**：22:04:11 租约到期转「结果不明、待人核对」（`ERP_CONFIRMED_PUSH_RESULT_UNKNOWN`），仍记在测试机 2；到删规则（22:05:22）测试机 1 一直没领；测试机 2 回来后 22:05:53 重发给它自己，日志 `already written → HP691214-094`，记录变成功 | Express：SSW-04 只有 HP691214-094 一张 |

说明：
- 观察（不属于本分支）：回读失败卡上直接显示原因码「account_busy」，没有翻成文字。
- 防火墙规则每次用完立即删除并回读「No rules match」。另两次短用（21:56:06–21:57:05、21:58:26–21:58:41）发现 CC 1.12.27 的对话页本身也经 `companion.exe` 转发（上传、写入都报「出了点问题，请重试」、页头「正在重新连接…」），所以「页面能用、后台不来领」只能在提交成功后、领单之前这一瞬间造出；4a 正是这样碰上的。这两次没有建单、没有写账。
- 场景 2 用的是设置里的「暂停」（服务端立刻看作不在线），不是退出 CC。

### 合入决定（12-15）

用户 12-15：「现在合进主线，4 项列为上线前必须补」。以下 4 项**没测到——上线前必须补（要测试机 2）**：场景 3 公司兜底（本人名下没有在线电脑 → 同公司电脑代写）、4c 读领了超时换台、4d 读回空科目表换台、带电脑名的新文案（`cowork.masters.failed_on` / `update_needed_on`）。随第二车（pearnly/car2-finish-1215）合入 main；产品地图 `cowork.cc.operator.computer-state`、`erp.cc.operator.computer-state` 两行 note 同样登记。
