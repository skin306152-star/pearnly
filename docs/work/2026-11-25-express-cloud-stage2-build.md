# 云端 Express 第二阶段施工记录（2026-11-25 起）

- 评估：`docs/work/2026-11-24-express-cloud-stage2-assessment.md`（主会话 11-24 审定；施工顺序按其第 12、13 节）。
- 分支 `pearnly/express-cloud-stage2-build`，基线 `origin/main` **4eb0b2499**；先带上 D1/D2 修复（`pearnly/express-cloud-fixes` 的两个提交，cherry-pick），列车进 main 后变基去重。
- CC 改动随 **1.12.26**；1.12.25 发出前不合进 main。发版顺序：先部署服务端，再发 CC。
- 我们登录云端主机只在 20:00–07:00（泰国时间），由主会话约；不是产品功能。

## 证据层级的写法

每段都分四层写：**离线**（Mac 上单元 / 集成测试，Windows 专属调用都是假的）· **假环境**（本机或测试机上用真文件系统 / 真 Windows 行为但没有远程桌面）· **测试机1**（真 Windows + 测试版 CC，未连云端）· **真机**（测试机1 连云端主机）。
11-24 的教训：`\\tsclient` 只在假目录测过、真机直接挂。所以凡是在云端会话里才有的行为（隧道盘、重定向盘上的目录通知、云端凭据管理器、启动文件夹）一律标「真机没测到」，直到夜间真机最小闭环做过。

## 段 ①：D3 云端成员（阻塞项）

做法（评估 4.1）：
- 桥：`CloudHost.publish_members()` 把这台云端电脑登记了的站点（站点、通道、令牌里的端点号；**不含令牌**）用当前隧道会话密钥加密写 `ctl\members.json`。时点：每次换会话（`_rotate`，含 start）后；对话页交回新站点令牌（`tomo_bridge._cloud_token`）后。停宿主时连同其它状态文件一起删。
- 加密：新模块 `cloud_link/ctl_files.py`（AES-256-GCM，密钥由会话密钥经 HKDF 按种类派生，附加数据含种类 / 会话号 / 编号）。同一模块预留 `status.json`、`rescan.json`、`add-place.json` 三种（段 ② 用）。
- 云端：`cloud_side.check_ctl` 先换会话、再读成员文件（`take_members`）→ `cloud_link/cloud_members.sync` 按下发建 / 改 / 删 `cloud-<站点>` 成员：地址 `https://<站点>`，令牌只放占位 `<前缀><端点号>_cloud-relay`（前缀定通道，请求经隧道时桥丢掉云端的 `Authorization` 换真令牌）；账套先用本机已有成员的数据根，没有就照「第一次连接」自动找（云端模式只找本机盘），找不到先不建、结果码 `no_books`。只动 `cloud-` 开头的成员。
- 云端没有成员时不退出：`main._run_dbf` 云端模式直接进 `step_cloud_loop`，等隧道 → 等成员（`CloudLink.wait_change`）→ 跑直写；成员变了（`generation` 变）停下直写循环、重读成员再起。原守护测试「云端无成员以 2 退出」改为「等待、不退出」；`--headless` 无成员仍以 2 退出。
- 认电脑：云端模式下 `device_link.device_key()` 取配对存下的设备密钥（`cloud_side.paired_device_key`，同桥 `LinkStore.device_key`、对话页登记用的那把），不在云端另生成一把（否则 Cowork 的认电脑会报另一把密钥）。
- 云端精简包 `hiddenimports` 补 `cloud_members`、`ctl_files`。

证据：
| 项 | 离线 | 假环境 | 测试机1 | 真机 |
| --- | --- | --- | --- | --- |
| ctl 文件加解密、换会话 / 改密文 / 改种类拒绝、内容无令牌 | ✅ `tests/test_cloud_members.py` | — | — | — |
| 桥起会话 / 交回令牌即下发、停时删 | ✅（假窗口、假盘符） | — | 没测到 | 没测到 |
| 云端建 / 改 / 删成员、找不到账套不建、别的成员不碰 | ✅（真 `ProfileStore` + 假保护器、假探测） | — | — | 没测到（云端 DPAPI、真账套探测） |
| 云端无成员等待不退出（整包、拦 Qt） | ✅ `tests/test_cloud_package.py`（Mac 上跑整个启动入口，`\\tsclient` 不存在，进「等待隧道」） | — | — | 没测到 |
| 成员变了直写循环重载 | ✅ `tests/test_cloud_mode.py` | — | — | 没测到 |
| 云端读到成员文件的时延（`ctl` 目录通知是秒级还是 60 秒兜底，清单 d） | — | — | — | 没测到（夜间真机看云端日志「云端成员 · 结果=」与桥日志「云端成员已下发」的时间差） |
| 心跳经隧道到 testerp、报账套 | — | — | — | 没测到（真机最小闭环 V2） |

审查（code-review medium，D3 提交）：发现 6 条，真问题 3 条已修（重新下发清掉云端 401 标记；桥连换两次会话时成员文件不丢；端点号形状不认识时照样下发站点），3 条小问题记下不改（部分站点建不了时报 `no_books`；成员重载时直写循环发一次离线；测试补断言已修）。

## 段 ②：D4 找账套、状态文件、真「重新查找」、手填添加

做法（评估 4.2）：
- 云端找账套（`cloud_link/cloud_books.py`）：在本地「第一次连接」的找法上，另加直接探 `<本机盘>:\<云端用户名>` 与其下一层（不列盘根；11-24 首测受限账号列 `D:\` 只看得到「Help Express」，数据目录在 `D:\<用户名样的目录>\ExpressI-Cloud`）。D3 建成员默认也用这一套。评估里的「读运行中 Express 进程的工作目录」本段没做（取不到的机会大、受限账号下要真机看），真机若用户名目录也找不到再补。
- 状态文件 `ctl\status.json`（云端写、桥读后删，会话加密）：云端 CC 版本、成员结果码、各数据根与账套数、最近查找结果码与时间、最近「添加文件夹」结果（带编号）。云端在换会话后、成员处理后、命令做完后立刻写；平时随 ctl 监视每分钟兜底那一次，5 分钟才看一次、内容变了才写（空闲不多写）。
- 桥：中转每看一遍顺带读状态文件，存成宿主 `cloud_state`（只在内存，停宿主清空）并通知设置页；`cloud_status` 的 `places` 从它取（原来写死空列表），另回 `cloud {version, members, scan, scanned_at, add}`。
- 「重新查找」`cloud_rescan`、「添加文件夹」`cloud_add_place {path}`：桥写 `rescan.json` / `add-place.json`（会话加密、带编号），回编号；云端在后台线程一件一件做（不挡监视线程换会话），见过的编号不再做；手填路径要是绝对路径、在、不在 `\\tsclient` 下、下面找得到登记表（`not_allowed` / `bad_path` / `not_found` / `ok`）。已有成员就把数据根写进成员（`apply_roots`），没有成员就按最近一次下发的站点再建。结果随下一份 `cloud_status` 回来，页面按编号对上（页面在段 ⑤ 做）。

证据：
| 项 | 离线 | 假环境 | 测试机1 | 真机 |
| --- | --- | --- | --- | --- |
| 用户名目录探测（只列自己那层、怪用户名拒绝、列不了跳过） | ✅ `tests/test_cloud_books.py` | — | 没测到 | 没测到（**受限账号下列 `D:\<用户名>` 是否被允许是关键未知**，V3 夜间在云端 PowerShell 先 `Get-ChildItem D:\$env:USERNAME` 只读看） |
| 手填路径校验、不许 `\\tsclient` | ✅ | — | — | 没测到 |
| 状态文件加密、内容变了才写、5 分钟节奏、换会话立刻写 | ✅ | — | — | 没测到 |
| 桥读状态、设置页 places / cloud、停宿主清空、旧会话不认 | ✅（假窗口） | — | 没测到 | 没测到 |
| 命令一次一做、编号去重、旧会话丢弃 | ✅ | — | — | 没测到 |
| 实际在云端主机上找到 ExpressI-Cloud、账套数对得上 | — | — | — | 没测到（真机最小闭环 V3） |

## 段 ④（先于 ③）：D5 输一次记住、启动自动连、弹窗收密码、代录登录

段 ③ 自动安装要先过 V1（云端会话里控件能不能发 Unicode 字，夜间验），所以先做不依赖它的段 ④。

做法（评估 4.7）：
- 桥能力 `connect_dialog`（共用连接弹窗收密码；名字不带 cloud，没连云端的电脑 state 里不出现 cloud 字样的守护照旧）。
- `cloud_connect`：带 `inline: true` 时用弹窗里填的 `password`；没填就用本机已存的（同一主机、同一账号；端口等改动照存），没存回 `password_required`，页面在弹窗里显示密码框。不带 `inline` 的旧页面照旧弹原生小窗、页面交的密码不看。
- `cloud_status` 多回 `remembered`（本机存着密码）与登录失败时的 `reason`（`password` 账号或密码不对 / `password_change` 密码过期要改 / `account` 账号停用锁定受限 / 空）。
- 启动自动连：托盘起来 5 秒后，存有云端连接且本机存着密码就起宿主（开机、重启、升级同一条路）；没连过云端的电脑不导入 cloud_link。
- 被挤下线：会话停在「被别处登录挤下」时记进 `cloud_link.json`（`halted: replaced`），CC 重启不自动连（否则开机就把正在用的人挤掉）；人点「连接 / 重新登录」连上后清掉。普通断线照旧退避重连。
- 「代录登录」：`cloud_operator_authorize` 带 `inline: true` 收页面弹窗里的用户名、密码，只存桥本机（同原来的原生小窗那条），不回密码。

证据：
| 项 | 离线 | 假环境 | 测试机1 | 真机 |
| --- | --- | --- | --- | --- |
| 弹窗收密码 / 用已存的 / password_required / 旧页面照旧 | ✅ `tests/test_cloud_remember.py`（假凭据管理器） | — | 没测到（Windows 凭据管理器真读写） | 没测到 |
| 登录失败原因归类 | ✅（按原因名） | — | — | 没测到（真机要故意输错一次看原因码） |
| 启动自动连、已在连不重复、没存密码 / 被挤不连 | ✅（假宿主） | — | 没测到（测试机1 装测试版后重启 CC 看任务栏出现连接窗口） | 没测到（V6） |
| 被挤标记记下与清掉 | ✅ | — | — | 没测到（真机要另一处登录同账号，只在夜间、主会话批） |
| 代录登录只存桥本机 | ✅ | — | 没测到 | 没测到 |
| 页面（弹窗、「···」、原因文案） | — | — | — | 段 ⑤ 前端做 |

## 段 ⑤：服务端（账本来源、电脑组规则）与连接页前端

服务端（评估 4.8、4.10）：
- ERP 账本目录（`express.companies.catalog`）每组带 `source`：报这组的电脑全是云端那份（`link_kind = cloud`）才算 `cloud`，有本地的就算 `local`。`cc_service._catalog` 把 `cloud` 那组放进 `express_cloud` 标签；已建的、账套只由云端报的公司在 CC 选公司里也归「云端 Express」。「从连接添加」与待建清单的标签加 `express_cloud`。原来两处的云端标签是占位（不取数），现在取数。
- Cowork：账本目录目前没有按电脑区分的字段（可达行在池里），本段只做 ERP；Cowork 的「云端 Express」标签仍要等它的目录带上报告电脑——**未做，记为剩余项**。
- 电脑组：死记录规则放在共用契约 `cc_desktop.contracts.dead`（从没报过账本、不在线满 7 天）。ERP 电脑列表不列死记录、带 `last_seen` 与云端 `link`、不在线的能管公司的人可移除（`masters.cc_companies.remove_computer`，在线的拒，产品声明 `connect.remove_computer`）；共用机器通道登记新电脑时顺带退役死记录（`cc_desktop.devices.retire_dead`，`retired_by = Administrator`（`devices.AUTO_RETIRER`；写 auto 会报 LinkValidationError），回来走现有 rejoin）。Cowork 电脑列表不列 Express 上的死记录、同一台挂 Express 与 MR.ERP 两条连接的合成一行（`adapters`）。**Cowork 登记时顺带退役死记录未做**：Cowork 的移除要按「连接 → 密钥 → 电脑」顺序加锁吊销各把密钥（`credentials.remove_device`），放进登记事务里有锁序风险，单列剩余项。

前端（按用户 11-24 审定的草图）：
- 设置 → 连接：三组「站点 → 账本 → 电脑」；站点行去掉下面的「Express」小字。账本组：MR.ERP（授权过：名下授权人、「● 已连接 + ···」重新登录 / 授权详情；没授权：「连接」）→ 本地 Express（名下「N 个文件夹」，文件夹默认收起、点行展开；没找到 Express 时直接展开）→ 云端 Express（名下云端主机名，「● 状态 + ···」；展开：云端报的数据文件夹与账套数、「重新查找」「添加文件夹…」手填路径弹窗；「···」：重新登录、代录登录、云端安装命令兜底、主机 · 账号与云端 CC 版本、断开）。
- 连接弹窗：新桌面版（`connect_dialog`）地址、用户名、密码一个弹窗，点一次「连接」，弹窗里显示「正在连接…」、连上即关、登录失败写原因、被挤写「账号已在别处登录」；记住了的密码框显示圆点占位、留空即用存的。旧桌面版照旧弹原生小窗。
- 电脑组：名下写连着哪几种（本地 Express · MR.ERP），云端那台写「云端 Express · 经 <桥电脑名>」，同名两条补版本；移除接口按产品声明。
- 「Express」改名「本地 Express」：CC 设置、CC 选公司标签、ERP「从连接添加」标签（用户 11-24 当面同意）。原来这三处是写死的产品名、不是词条，改成新词条后 check-copy 记为新增（不触发 R-CHG），所以 `copy-approved.tsv` 不需要登记；同意依据记在这里。
- 草图没覆盖、这次也没加的：自动安装的「正在安装」（段 ③，等 V1）。

文案（`check-copy --report` 新增 18 条，拦截 0）：站点 / 账本 / 本地 Express / N 个文件夹 / N 个账套 / 重新登录 / 代录登录 / 路径 / 未找到 Express / 路径不可用 / 用户名或密码不正确 / 密码已过期 / 账号不可用 / 经 <电脑名>，四语齐。

证据：
| 项 | 离线 | 假环境 | 测试机1 | 真机 |
| --- | --- | --- | --- | --- |
| ERP 账本来源与云端标签、电脑列表规则、移除、登记退役死记录 | ✅ `tests/test_erp_cc_companies.py`、`tests/test_cc_desktop_channel.py`（仿 frappe） | 候选离线（生产镜像）见提交说明 | 没测到 | 没测到 |
| Cowork 电脑合一行、死记录 | 要真 frappe：`tests/test_cowork_folder_computers.py` 在候选离线里跑 | 同左 | 没测到 | 没测到 |
| 连接页三组、改名、收起、弹窗、电脑行小字 | ✅ `tests/test_cc_cloud_express.py`、`tests/test_assistant_ui.py`（node 渲染）、`tests/test_mrerp_login_pages.py`、前端闸门、构建 | 受影响流程 cc.settings / cc.companies / erp.company.connect 等**没跑**（本机实验栈） | 没测到 | 没测到 |

审查（段 ⑤ 自审，medium 做法）：真问题 2 条已修——「报过账本」改为按电脑分组查询（账套多时不被行数上限截断而误判死记录）；连接弹窗重新登录时不被提交前的旧「已连接」状态立刻关掉。

## 剩余（本窗口没做，原因见交接）
- 段 ③ 自动安装与自升级（V1 前置，夜间）；断开时连带删云端安装目录与启动项（与段 ③ 一起）。
- Cowork 登记时顺带退役死记录：**不做，只做显示侧**（死记录不列、离线的「···」可移除，主会话 11-25 定）。锁顺序风险：Cowork 移除一台电脑（`credentials.remove_device`）要按「连接 → 密钥 → 电脑」逐条加锁后吊销它每把密钥、删可达行、冻结的推送转人工；登记新电脑（`credentials` 的登记路径）此时已锁着新电脑所在连接与密钥行，若在同一事务里再去锁死记录所在的别的连接，加锁顺序就与并发的「移除电脑」「心跳改可达行」相反，可能死锁，而且登记失败会让真人连不上。要做得单独起一个不在登记事务里的清理（例如管理员在「电脑」列表手动移除，或登记提交后另排一次只读找、逐台按 remove_device 的锁序做），先不做。
- 受影响流程没跑；真机全部没测到。

## 段 ⑤ 补：Cowork「云端 Express」标签取数（11-25 主会话要求）
- 共用约定 `cc_desktop.wire.link_contracts.source_of / adapter_of`：报一本账（或同身份一组）的电脑全是云端那份（电脑行 `link_kind = cloud`）才算 `cloud` → 标签 `express_cloud`；有一台本地的或不知道都算本地。ERP 目录与 Cowork 都走它，`tests/test_companion_contract.py` 钉住「CC 心跳 link → 电脑行 link_kind → source_of → 页面标签」这一条线。
- Cowork：`connections.pool.sources(连接)` 一次查询可达行 join 电脑行得每份账套的来源（`connections.service.account_sources` 对外）；`companies.service._catalog` 按身份组判，全云端的组标签 `express_cloud`；选公司里已建、账套只由云端报的公司也归云端标签。离线测 `tests/test_cowork_companies.py`。

## 连接页用户审定（11-25）
- 截图（`~/pearnly-devtools/handoff-1125/cloud-connect-shots/`，cc-visual 假服务端 + 桌面版桥桩拍的真构建页面）经主会话转用户：**「可以」**（云端行展开、「···」菜单、一体化弹窗与各状态、电脑组定稿）。用户追问「云端前面加个图标干啥」→ 去掉云端行前的图标（没经审的装饰图标一律不加）。
- 同批按主会话意见改：「代录登录」→ 界面术语「实操登录」（zh 实操登录 / en Hands-on sign-in / ja 代行入力のサインイン / th 沿用 บันทึกแทน 一系）；账本组三行左侧对齐（MR.ERP 留与展开箭头同宽的空位）；云端行登录失败时右侧状态写桥给的同一个原因（与弹窗同源 `reason`），不再只写泛泛的「Express 登录失败」。
- 在线的电脑行没有「···」是有意的：服务端只对不在线的记录给移除（评估 4.10，在线的先在那台电脑上断开）。
- **待办（段 ③）**：「云端安装命令」是自动安装做好前的兜底；自动安装完成后从「···」去掉，或只在自动安装失败时出现，不留常驻入口。

## 段 ③ 设计（11-25 express-cloud-stage2-b 窗口；V1 没验，只定设计、不写依赖 V1 的代码）
三件事，按是否依赖 V1（云端会话里控件能否发 Unicode 字）分开：

| 件 | 依赖 V1 | 通道 | 做法 | 离线可测 |
| --- | --- | --- | --- | --- |
| a 首次安装 | **是** | 桥 → 远程桌面键盘 | 隧道盘 `cc\` 照旧由 `cloud_package.prepare` 备好；连接成功、桥已写 `ctl\session.json`，却 60 秒内既没有云端 `ctl\status.json`（已装的云端 CC 会报）也没有配对请求 `ctl\pair-req.json`（`device_pairing`）时，桥对控件发「Ctrl+Esc → 打 powershell → 回车 → 打 `install_command(盘符, 令牌)` → 回车」；按 V1 结果二选一：V1 过 → 用 Unicode 逐字发（键盘布局无关）；V1 不过 → 不自动，保留现兜底（「···」→「云端安装命令」+ 弹窗写原因）。令牌一次性、只在内存里拼进按键序列。 | 状态机（等 status / 配对请求 → 发键 → 等配对确认 `pair-ack.json` → 超时转兜底）和按键序列生成可离线测；发键本身只能真机 |
| b 自升级 | 否 | 隧道盘 `cc\`（已有） | 桥每次起宿主已跑 `cloud_package.refresh`（版本变了才重放 `cc\`）。云端那份 CC 每次看 `ctl`（`cloud_side.check_ctl`）顺带读 `cc\cloud.json`：比自己新、且自己装在 `%LOCALAPPDATA%\Pearnly\CC-Cloud\<版本>\companion.exe`，就拷包到本机、核大小与 sha256、解压到 `CC-Cloud\<新版本>`（与在跑的不同目录，不怕占用）；再起一个隐藏的 `powershell -Command`（内联命令，不跑脚本文件、执行策略不管）：等本进程退出 → 启动文件夹里**指向我们目录的** `CC.lnk` 改指新版本 → 起新版本 `--cloud`；本进程退出。旧版本目录留着；失败的版本不反复试。`cloud_link/cloud_self.py` | 全部离线测（`tests/test_cloud_self.py`）；小进程真改快捷方式、真重启只能真机 |
| c 断开连带删 | 否 | `ctl\`（同 members.json 的会话密钥信封） | 主会话 11-24 定「删」、11-25 定「只删我们自己装的那个目录（路径写死校验 + 目录内有我们的标记文件才删），别的一概不碰，删前后各回读一次」。桥「断开」还连着时先在后台写 `ctl\uninstall.json`、等同一编号回执 `ctl\uninstalled.json` 最多 20 秒（`CloudHost.uninstall_cloud`），再回界面线程停宿主、后台删连接（页面仍等同一个 job）。云端收到后校验三条：路径 = `%LOCALAPPDATA%\Pearnly\CC-Cloud`、本进程在它下面一层的版本目录、标记文件 `.pearnly-cc-cloud` 内容对（安装脚本写、11-25 前装的由云端 CC 启动时补）；对了才起小进程：等本进程退出 → 删指向我们目录的 `CC.lnk` → 再核一次标记 → 删该目录 → 回读写一行到目录外 `%LOCALAPPDATA%\Pearnly\cc-cloud-uninstall.txt`。回执带删前回读（目录在不在）；本进程退出。超时照常断开，只记日志（不加新文案）。配置、凭据、别的目录不动。 | 信封、校验、回执、桥等待与超时、断开顺序离线测；小进程真删只能真机 |

界面：a 做好后「云端安装命令」从「···」去掉、只在自动安装失败时随原因出现（上面已记）；a 进行中行上状态只用现有的「正在连接」，不新增文案；c 没有新增文案（超时只记日志）。
已知限制：桥没连着时点「断开」（连接窗口已关、没连上）没有通道请云端删，云端安装留着，下次连上也不补发；等回执的 20 秒里人又点「连接」，以后点的为准，这次断开不停新连接、不删连接。
code-review（medium，段 ③ b / c）：发现 6 / 真 6 / 修 5（第 6 条是上面的已知限制，记下不改）——小进程工作目录在要删的目录里、等旧进程 120 秒超时就接着做、等回执时重连被停掉、zip 别的异常反复重试、中间一步出错变 KeyError。
主会话 11-25 定：b、c 在 1.12.26 内先做（已做，证据层级「只离线」，夜间步骤单各加一步真机验）；a 等 V1 夜间结果。

## 测试机1 真 Windows A 组（11-25 16:20–16:50，express-cloud-stage2-b 窗口）
做法：线上站点对云端行是收起的（`cc_desktop/cloud_entry.py`），CC 窗口点不到「连接」，所以 A1 / A2 / A6 / A7 用分支源码（3dff988af）在 skin3 下以一次性计划任务跑 `settings_link.connect` 与 `CloudHost`（真凭据管理器、真 subst、真远程桌面控件，地址 192.0.2.10 不通）；A4 / A5 用装上的测试包（run 45576788253，ref 28e0524ee）真启动。用户 11-24 的真云端两条凭据（`TERMSRV/192.0.2.20`、`Pearnly CC/cloud/192.0.2.20`）全程原样在：目标名按主机分，且上机前 `cloud_link.json` 不存在（`connect` 只删已存的别的连接）。

| # | 结果 | 证据 |
| --- | --- | --- |
| A1 凭据管理器存取 | ✅ 真 Windows 验过 | `cmdkey` 多 `TERMSRV/192.0.2.10`、`Pearnly CC/cloud/192.0.2.10`；`cloud_link.json` 只有 `links`、`schema_version`，不含密码 |
| A2 记住密码 | ✅ | 同主机同账号密码留空 → `ok`；换账号留空 → `password_required` |
| A3 登录失败原因 | 没测到 | 测试机1 是家庭版、没有远程桌面主机；并进夜间 |
| A4 启动 5 秒自动连 | ✅ | 测试包 16:40:34 起，16:40:41 日志「启动时自动连云端」→ 换新会话、成员已下发（站点数 0）→ 隧道盘 Z:；不弹密码；连不通走 `disc_516 → dropped` 60 秒后重连。连接窗口最小化在任务栏**没截图**（没测到） |
| A5 被挤标记不自动连 | ✅ | 改 `halted: replaced` 重启 → 「云端上次被别处登录挤下线，启动时不自动连」，没起宿主 |
| A6 隧道盘与撤盘 | ✅ | 起宿主 Z: → `%LOCALAPPDATA%\Pearnly\cloud-tunnel\192.0.2.10`；停后撤掉、`ctl` 清空 |
| A7 members.json 加密 | ✅ | `ctl` 有 `session.json`、`members.json`；`members.json` 只有 v / kind / epoch / id / nonce / ct，没有站点明文 |
| A8 连接页 | 以本机截图代替 | 主会话定不 lab-start；用 `cloud-connect-shots/` 18 张定稿；真机新页面并进夜间 |

缺陷（真机发现、已修）：CC 被强行结束（任务管理器 / 崩溃 / 安装覆盖）后隧道盘 Z: 不撤、留到注销；下次启动不自动连（没存密码 / 被挤）或没连着就断开时也不撤。修：`cloud_link.host.release_stale_drive`（只撤指向本连接隧道根的那个盘符），启动不连与没连着断开两处调用；要连时照旧由宿主接着用。离线测 `tests/test_cloud_remember.py`。真机复验并进夜间。

## 11-28 夜间真机后的修复（express-cloud-stage2 窗口）

真机结果与证据见 `~/pearnly-devtools/handoff-1128/express-cloud-stage2.md` 第四节。以下按提交：

| 提交 | 问题（11-28 真机） | 改法 | 证据层级 |
| --- | --- | --- | --- |
| 8e3dffa0d ① | 安装脚本 / 启动项 / 会话文件都不带桥名，心跳不带 link，云端电脑显示「本地 Express」、ERP 云端标签空 | 缺 `--cloud-via` 时取远程桌面会话客户端名（`HKCU\Volatile Environment\<会话号>\CLIENTNAME`，再环境变量；`Console` 不算） | 离线；真机确认 CLIENTNAME=DESKTOP-BRIDGE1 |
| 4805628cf ② | 桥重启后隧道盘重新映射，`CtlWatch` 的 `watcher.wait` 抛错、线程静默退出 → 自升级 / 卸载 / 成员再也收不到；云端 CC 等会话退避最长 15 分钟 | 监视出错重开、线程不死；等会话时有隧道盘就盯 `ctl`，没有最多 30 秒探一次 | 离线 |
| b56132684 ③ | 线上清单带云端包后，测试构建的桥配对 / 重连 / 重启都把隧道盘 `cc\` 放成线上包 | 测试构建随包带云端包（`release.ps1 -BundleCloud` → `cloud-bundle\`），`cloud_package` 有随包就只用它；正式发布不带 | 离线 |
| e3beb64de / 8574fb33a ⑨a | 「断开连接」删了用户存的远程桌面密码与连接（实操登录那条反而留着） | 用户定：断开只断开（留连接与两条密码，记 `halted=user`，启动不自动连，「重新登录」免输）；删凭据是单独的「移除」（见下） | 离线 |
| 2a3a1b0b5 ⑨b | 自升级 / 卸载小进程在本进程退出后什么都没做（同一脚本手动跑成功） | 小进程改用 CREATE_NO_WINDOW + NEW_PROCESS_GROUP + BREAKAWAY_FROM_JOB（不许脱出就去掉），去掉 `-WindowStyle Hidden`；起止写 trace（`cc-cloud-upgrade.txt` / `cc-cloud-uninstall.txt`） | 离线；真机待验 |
| 77e2597b2 ⑨d | 登记时退役死记录 `retired_by="auto"` 过不了 User 链接校验，一台都没退役 | 记在 `Administrator` | 离线 |
| 8bd5dfc10 ⑨c | 云端 Z1(TEST) 与 Express 空白模板 DAT 同税号、同分店、同年度 → 选公司后账套默认落 DAT；在选择器里改成 Z1 下次又回 DAT | 两本按账套键（book_key，按目录区分）各是一个选项，默认绝不落在空白模板（数据文件夹 `DAT`）上；人在选择器里选过的那一本按公司记住（同月多本覆盖记在该年度下，都不覆盖记在 `uncovered` 下），之后作默认；拿不准（同月多本覆盖且没记过）照旧不给默认、要人选 | 离线 |

### ⑨c 判据（主会话 11-28 审过）
- 空白模板只按 Express 的通用事实判：账套数据目录是 Express 自带的空白数据目录 `DAT`（路径最后一段，不分大小写），不看显示名称（名称客户可改、语言不同）。判据只在一处：`pearnly_erp_portal/masters/cc_projects.py::_blank_template`，测试 `tests/test_cc_conversation_ledger_erp.py::test_the_express_blank_template_is_never_the_default`。
- 本地与云端同一套：`ledgers()` 按税号 + 分店取全部报上来的账套，不分本地 / 云端。本地同样会出现——11-28 选择器里同一身份下还列着 `\\fileserver\d$\ACCOUNT\70EXP\DAT`、`…\69EXP\DAT`（都是「Z.ข้อมูลเปล่า…」），所以本地 Express 也受益。

### 新入口「移除」（云端 Express 行「···」）
- 用途：删掉这台电脑上的云端连接（连接记录、远程桌面密码 `TERMSRV/<主机>` 与 `Pearnly CC/cloud/<主机>`、实操登录 `Pearnly CC/cloud-express/<主机>/default`）；连着时先同「断开」一样请云端删安装、等回执。
- 实现入口：页面 `frontend/assistant/src/components/cloud-express.tsx`（`forget` → `api.call("cloud_forget")`）；桥 `tomo_bridge._cloud_settings`（`cloud_forget` 与 `cloud_disconnect` 同一流程，多删凭据）；`settings_link.disconnect(forget_operator=…)` → `LinkStore.remove`。
- 出不出：桥 `cloud_status` 回 `forget: true` 才出（同其它云端能力不进 FEATURES）；旧桌面版不出。
- 点击去向：留在连接页，行回到未连接（没有连接记录时是「连接」按钮）。
- 所需配置 / 角色：无（本机）。文案复用已有 `st.remove`（四语已有：移除 / Remove / นำออก / 削除），没有新增文案。
- 验证：`tests/test_cc_cloud_express.py`、`tests/test_companion_contract.py`、companion `test_cloud_host.py` / `test_cloud_settings_link.py`；真机待第二次夜间（断开后重新登录免输、重启不自动连、移除后三条凭据都没了）。产品地图 erp / cowork 两行已补说明。

## 11-30 白天：审查修复与路径 A（主会话 11-30 定）
- code-review medium（相对 origin/main 全部改动）：6 条，修 3 条（a5019d936：自动安装在重启 / 重连时对已装云端再装一遍 → 连上后先等 45 秒看云端报不报状态、发键前再核；连接弹窗要密码时光标进密码框、回到未连接结束等待；本记录 retired_by 写法）。
- **自动安装改走路径 A**（发现 1、3）：不再发键（删 `cloud_link/auto_install.py`）。桥连上、45 秒内云端没报状态 → 备 cc\ → 令牌 → `CloudHost.run_install_program`：连接窗口断开当前连接，3 秒后再连一次，这一次在控件 `SecuredSettings*.StartProgram` 里放安装命令（只用一次，起连接时取走；下一次连接把控件上的清成空串），远端登录后直接跑安装脚本，不经桌面外壳、不抢前台；等配对回执最多 240 秒，成了或超时都 `resume_connection` 回到平常连接；没配上记 `install_blocked`，页面在云端行下显示「需服务商处理」（文案待主会话批），「云端安装命令」只在「···」里、不再自动弹（旧桌面版照旧）。
- 要夜里真机验：服务商是否放行客户端指定启动程序；TSplus 按用户分配应用是否覆盖它；同账号有遗留已断开会话时安装连接是否回到旧会话而不跑程序；程序跑完会话是否注销；令牌 2 分钟有效是否够（登录 + 隧道拷包 + 配对）；没有桌面外壳时启动文件夹 CC.lnk 不会被执行（explorer 不跑），装好后下次登录云端 CC 是否起来。
- **「断开」只断开**：不再请云端删已装的 CC，只有「移除」（cloud_forget）才请云端删（11-28 口径为准，11-24「断开连带删」作废）。

## 11-30 夜：真机后的改动批（主会话定，顺序 ③ ④ ⑤ ⑦ ① ② ⑥）
### ③ 断开原因保守判法
- 真机：TSplus 登录软件顶号给的是 disc 3 + 扩展 5（被另一连接取代），原判定就对，不加新原因码。
- 改：服务器断开（disc 3）里，扩展原因是 0、认不出、服务器内存或授权类的，一律判「远端断开」（`Outcome.REMOTE_ENDED`），停住、不自动重连，`cloud_link.json` 记 `halted: remote`，重启也不自动连，人点连上后清掉；页面照「未连接」显示。只有空闲超时（3）、登录超时（4）照旧退避重连；本机网络类断线、控件出错照旧重连。
- 取舍（主会话 11-30）：宁停不挤。服务商重启服务器或管理员断开时 CC 不会自己连回去，代录无人值守时随之停住，等人点「重新连接」。
### ④ 停住后自动关连接窗口
- 真机：被挤后连接窗口留着一块白屏（控件断开后的画面），下面一行还留着上一轮的「需服务商处理」。
- 改：会话停住（被挤 / 登录失败 / 远端断开）时，桥回到事件循环后停宿主（关窗、停中转、撤隧道盘），把那次停住的快照留在 `_cloud_halted`，`cloud_status` 照样回 replaced / login_failed（带原因）/ idle；这期间又连上或人点了连接就不关。CC 重启后没自动连、上次是被挤的，按 `halted: replaced` 显示「账号已在别处登录」。人点连接、断开、移除时清掉。
- 自动安装中途停住：随之结束，结果记停住原因（replaced 等），不记 install_blocked；「需服务商处理」那行只在已连接 / 未连接时显示。
- 测试：`companion/tests/test_cloud_remember.py`（三种停住各关窗并回状态、关之前恢复的不关、装到一半被挤、重启后仍显示被挤）。
### ⑤ 「重新连接」+ 确认框 + 弹窗两个小标题
- 行上：被挤（账号已在别处登录，沿用现有词条）或未连接时出「重新连接」（新词条 reconnect 四语）；直接用存的连接与密码调 `cloud_connect`（inline、不带密码），没存密码回 `password_required` 时弹连接弹窗。被挤时先弹官方 `AlertDialog`：一句「别处的登录将断开」（新词条 reconnectConfirm 四语）+ 取消 / 重新连接，不加标题；「···」菜单不变。
- 连接弹窗：下半段小标题由「实操登录」改为现有词条 `op.expressLogin`（Express 登录 / Express sign-in / เข้าสู่ระบบ Express / Express ログイン），删掉 `SETTINGS.operatorLogin` 键；上半段加「远程连接」（新词条 remoteLink 四语）。用户 11-30 当面要求，主会话转达认可。这不是同一键改文案（旧键删除、复用已有词条），check-copy 的 R-CHG 不涉及，`copy-approved.tsv` 里 11-25 那行 operatorLogin 登记随键作废。
- 测试：`tests/test_cc_cloud_express.py::CloudReconnect` 与改过的 CloudExpressRow；产品地图 erp / cowork 云端行已补。
### ① 握手快判 + ② 「需先注销云端登录」与人点重试
- 真机 11-30：服务商放行「连接时启动程序」，第三轮（用户注销旧会话后）配对成功，登录到云端第一次动作 16.6 秒；前两轮失败是因为同账号留着 1b 手工 mstsc 的已断开会话，安装连接重连回它，启动程序不跑，等满 320 秒令牌过期。
- ① `cloud_install.ps1` 一开始就写隧道 `ctl\install-hello`（写不进去不影响安装）；桥起安装连接前清掉旧的，安装连接登录后 60 秒（实测 16.6 秒的约 3.5 倍）既没握手也没配对应答 → 结果 `no_handshake`，立刻回平常连接，不再等 320 秒。握过手照旧等配对。
- ② `no_handshake` 不记 install_blocked，记 `install_logoff`：页面行下显示「需先注销云端登录」（新词条 cloudStep.logoff 四语）；同一进程里自动连、退避重连不再试，人点「连接 / 重新连接」（`cloud_connect`）再试一次，提示随之清掉。握过手没配上照旧「需服务商处理」、本进程不再试。
- 测试：`companion/tests/test_cloud_host.py`（60 秒没握手判 no_handshake、自动不重试、人点再试；握过手不截断）、`tests/test_cc_cloud_express.py::CloudInstallLogoff`、契约测试。
### 装后云端 CC 不报到（真机 11-30 20:09 只读核查）
- 事实：服务器允许同账号多会话；安装连接拿到新会话 630、脚本跑完配对、建 CC.lnk，并在 630 里起了 companion --cloud；桥收到 paired 立刻 user_close，630 只断开不注销，云端 CC 留在里面够不到隧道（孤儿）；回平常连接重连回装之前就登录的 629，启动文件夹不会再执行。
- 修 ①：安装脚本加 `-Logoff`（只有桥的安装连接带，人手动粘贴的不带）：配对成功只建 CC.lnk、不在安装会话里起 CC，结束时（成功、失败、出错）`logoff.exe` 注销本会话；桥收到 paired 后等安装会话自己断开（最多 30 秒）再回平常连接。
- 修 ②A：`cloud_link.json` 加 `cloud_seen`（云端 CC 第一次报来状态时写上）。没报过的连接、这一轮会自动装时，第一次连接直接就是安装连接（`CloudHost.start(connect=False)` 建好不连，备包、令牌后起安装连接），不先建平常会话；装完安装会话自己注销，平常连接新登录一次，explorer 执行 CC.lnk 拉起云端 CC。备包失败等没起安装连接时照常连。报过的连接只建平常连接、不再自动装。
- 修 ②B（兜底）：回平常连接 2 分钟云端 CC 还没报到（多半重连回了装之前就登录着的会话，用户自己的或旧版留下的）→ 行下显示「需先注销云端登录」（沿用今晚新词条），注销后点「重新连接」新登录一次。
- ③ 垃圾会话：安装会话由脚本注销；平常连接断开后的会话保留（云端 CC 与代录在里面，分不清是不是用户的工作会话，不注销）。④ 云端 CC 够不到隧道时不退出（只等会话，不碰账套）。
- 为什么前两轮重连回 1b 的会话、第三轮拿到新会话：没查清（需要前两轮云端会话号），设计不依赖这一点：重连回旧会话由握手快判判出。
### ⑤ 补：云端状态放回云端那一行（用户 11-30）
- 原来「账本」区三行之后另起一行显示转圈 +「查找账套」等，分不清是哪一行的状态。改为放在「云端 Express」这一行的副标题处（主机名下面，与这一行同一缩进）：进行中用原生 Spinner + 步骤词，「需先注销云端登录」「需服务商处理」用提示色小字；「账号已在别处登录」本来就在这一行右侧状态处。不新增文案。
- 本地 Express、MR.ERP 行没有同类的单独状态行（核过 settings.tsx、mrerp-connect.tsx），不用改。
- 截图（cc-visual 假桥）：`~/pearnly-devtools/handoff-1130/express-cloud-row-shots/`。
- 护栏（主会话 11-30：-Logoff 绝不能注销用户的工作会话；同晚按真机证据改）：脚本注销前自证这是安装连接刚新建的会话，两条都满足才注销——本会话读得到开始时刻的进程里最早的不早于脚本开始前 2 分钟（真机 630 登录到脚本第一次动作 16.6 秒；重连回的 628 最早进程是 19:32 的 explorer；只比云端主机自己的时钟）；没有 ExpressI / Express / EXCEL / WINWORD。有没有 explorer 不作判据（真机这台 TSplus 主机带启动程序的新会话 630 里也起了外壳，原先「没有 explorer」的判据会让它每次都不注销）。任一条不满足：不注销、也不在本会话里起 CC（重连回的会话未必是之后平常连接拿到的那个，起了会多一份够不到隧道的 CC），写 `ctl\install-done`=kept；桥读到 kept 立刻回平常连接并提示需先注销云端登录（CC.lnk 已建好，注销后新登录即拉起）；注销时写 logoff。等满 30 秒会话仍没结束也照常回平常连接、记日志。判据的 Windows 测试用 630 / 628 / 开着 Express / 读不到时刻四种会话形态（CI 的 Windows 跑道执行），另有脚本语法解析测试。
- cloud_seen 为真的连接不再自动装（服务商清掉安装 / 换了云端账号时用「···」→ 云端安装命令手动装）；连上后约 3.5 分钟云端 CC 仍没报到，页面显示需先注销云端登录。「移除」连接时 cloud_seen 随连接记录一起删。
- 「查找账套」不再无限转：装好回平常连接 2 分钟云端仍没报到，换成需先注销云端登录。

## 11-30 夜（接手窗口 cloud-window-eval）：改动与已知风险

改动（任务分支，按提交）：云端没会话时放空标记 `ctl\session-wanted` 请桥换会话（桥 30 秒内最多一次）；写账线或按需请求忙时自升级推迟；ctl 检查遇 OSError 只在状态变化时记一行；「云端安装命令」只在已连接、云端此刻没报状态、不在自动安装时显示；换会话清掉旧的云端状态；读主档缺商品 / 客户 / 供应商表报 `account_tables_missing`（meta 带 `folder` / `rows`），ERP 公司页显示词条 `express.reason.tablesMissing`；1.12.30 之前的连接（没有 `cloud_seen`）隧道 `cc\` 已放过包时不当首装。

已知风险（记录，未处理）：
- **首装误判时第二个会话重新配对**（推断）：若桥把已装好的连接误判为首装、而服务商给同一账号新建了第二个会话，安装脚本会在那个会话里重新配对，重写同一 Windows 用户凭据里的云端设备密钥，可能让另一会话里正在跑的那份云端 CC 失效。11-30 真机那次重连回了旧会话，脚本没跑，未发生。误判本身已修（上一条）；脚本侧护栏已做（自动安装时本用户已有在跑的云端 CC 就不重新配对、写 `install-done=running`，桥按已装处理；人手动粘贴的命令不拦）。
- **21:01 之后连接窗口画面全黑**（证实：测试机合盖所致，非缺陷）：测试机1 当时被合上盖子（合盖设为不执行任何操作），没有活动显示器，桌面不合成，本机看连接窗口与截屏都是黑的；连接、隧道、云端代录不受影响（代录在云端会话里截屏、发消息）。排查中已排除：桥各版本与模式、色深 16 / 32、位图缓存。22:54 开盖后只把最小化的连接窗口还原，画面即恢复（没断开、没重连），不需要补法。结论：测试机合盖所致，非缺陷。
- **已知限制：客户电脑「合盖 = 睡眠」会断开云端连接**（连接与隧道随系统睡眠断开，醒来后重连）。用户 11-30 定：连接页不提示、不加文案，只记在这里。

## 12-01 凌晨：云端代录找不到 Express 程序（接手窗口 cloud-stage2 express-exe）

- 现象（真机 12-01 00:40）：云端第一次代录，云端 CC 5 秒失败 `[OPERATOR_LOGIN_MISSING] Express program not found`，卡片显示「Express 登录未设置」并给设置登录入口；Express 登录凭据其实已交到云端（桥日志云端凭据交接 answer ok）。
- 定因（读代码证实）：`session._start_express` 程序文件不存在时也报 `login_missing`；云端建成员（`cloud_members.sync`）与代录取程序（`host.express_program`）都只认推断的「数据根\ExpressI.exe」，服务商发布的 Express 程序不在数据目录里。同链还有两处把「程序所在文件夹」当数据根：公司列表行号读登记表（`_registry_target`）、启动时的起始位置（`_launch` 的 cwd）。
- 改法（本地、云端同一套）：新模块 `express_operator/program.py` 的 `find_program` 依次看：这张单的数据根里的 ExpressI.exe（本地原取法，排第一，本地行为不变）→ 成员配置里还在的 `express_exe` → 本 Windows 会话里在跑的 ExpressI 进程的程序路径 → 系统登记（App Paths、卸载信息、Windows 远程应用发布表 TSAppAllowList）。TSplus 自己的发布配置存在哪里未查到官方说明，未证实不读。`host.express_program` 用它，成员配置里的程序不在了而找到了新的就写回该成员（`ProfileStore.set_express_exe`）；开 Express 前程序文件不在就重找一次（`Session.relocate`），找不到报新原因码 `program_missing`。云端建成员同样用 `find_program`，找不到仍记推断路径（成员照建、直写不受影响），代录时再找。
- 登记表：先看程序所在文件夹，那里没登记这本账套再看这张单的数据根。起始位置：程序文件夹里没有 `secure\SCCOMP.DBF`、数据根里有时用数据根（未真机证实 Express 是否靠起始位置找数据；两种情况下这样取都不会更错）。
- 原因码 `program_missing`：级别 human、**整批停**（同批后面的单开的是同一台电脑上同一个程序，必然同样失败）；两份契约（CC 桌面版 `contract.py`、共用层 `contracts.py`）、前端 `operator-shared.ts`、停下出口 `stop_exits`（act express_program，p2）同步。四语新文案「未找到 Express 程序 / Express program not found / ไม่พบโปรแกรม Express / Express のプログラムが見つかりません」（对话卡片 `op.reason.program_missing`、Cowork / ERP 代录报告 `operator.report.reason.program_missing`）；不在 `LOGIN_REASONS` 里，不出「设置」登录入口。
- 程序名不固定（真机 12-01 00:49–01:03 实取）：云端程序就在数据根里，但叫 `ExpressI-Cloud.exe`；手改成员路径后仍报 Express did not start，因为代录只认进程名 `expressi.exe` 的窗口（CC 起的两个实例都有可见窗口，被滤掉）。改为认 ExpressI 这一族（`ExpressI.exe`，或 ExpressI 后接 - / _ / . / 空格的 .exe，`ExpressInstall.exe` 不算），`program.is_express_name` 一处判断：查程序（数据根里 ExpressI.exe 在前，其余同族按名字排）、认窗口与前台守卫（`win32_desk`）、是否在前台（`presence`）、孤儿进程判活（`host.express_alive`）。
- 不借别的年度的程序：在跑进程 / 系统登记找到的程序若在另一个有自己登记表的年度文件夹里（又不是这张单的数据根），不用。公司登记表：程序文件夹里有登记表就只读它（没登记这本账套照旧请人选），没有才读数据根（code-review 修）。共用件登记：`cc-places-heartbeat` 的入口加 `cc.desktop.operator`（代录写回成员程序路径经 `profile_store`）；两个打包清单加 `program` 模块。
- 不留残留进程（真机 12-01 云端启动失败留下两个 ExpressI-Cloud.exe）：CC 自己起的 Express 60 秒没出认得出的窗口 → 结束这个进程（`program.terminate_express`，先核进程号仍是 Express）、删本机记录、松绑，再报 login_failed；收尾时自己起的那个没有窗口但进程还在 → 等 5 秒还在就结束。人或登录时自启的 Express 不绑定、不操作、不结束（`_bind_existing` 只认本机记录里 CC 起过的进程号）。
- 云端成员不写没带账套的写账件（主会话 12-01 定）：`worker._task_settings` 原来对没带 `account_set` 的件一律用成员默认账套（云端成员的默认是 CC 自动挑的第一个数据根下的那本，不是人选的）。改为云端成员（`cloud-` 开头）收到既没 `account_set` 也没 `account_uid` 的件回 None → 照现有 `NO_ACCOUNT_SELECTION` 回执（Cowork 已有四语文案，不新增）；只带 `account_uid` 的照旧由文件号核对（不符退回队列）；`task_account_dir` 同口径（不探默认账套）。本地成员兜底不变（是否也改成拒写，主会话早上问用户）。测试 `companion/tests/test_cloud_task_account.py`。
- 服务端可能发出不带账套的写账件的路径（读代码；证实 / 推断分开）：
  - ERP（`pearnly_core.cc_desktop.jobs._job`）：只把件交给「够得到这份账套」的电脑（`reach[doc.book_key]`），交前 `express_rules.push.wire_location.localize` 把 `account_root / account_dir / account_set / account_set_row` 换成这台电脑的写法并带登记的 `account_uid`（证实：代码路径）。
  - Cowork（`pearnly_cowork.companion.transport._deliver`）：Express 件同样经 `reach[key]` + `localize` + `uid`（证实）；MR.ERP 代录件 `spelling=None`、载荷原样交，但 CC 在 `_task_settings` 之前就按目标分走（`target != express`），不走这条（证实）。
  - ERP 收款 RE（`pearnly_erp_portal.collection.contracts`）：载荷带账套位置几栏、领单时同样换写法（证实：注释与字段；未逐行追领单）。
  - 唯一缺口：`localize` 在可达行 `path` 为空时原样返回副本（注释「不该发生」）——若冻结载荷本身没有 `account_set`，就会是一张不带账套的件（推断：现有预检总往载荷写四个位置字段，未见能产生空写法的登记）。
- 测试：`companion/tests/test_express_program.py`（各查找顺序、探测出错不挡下一种、本地不写回、云端找到写回、程序不在后重找、program_missing 与 login_missing 分开、起始位置与登记表回退数据根）；`test_operator_parts` 年度程序用例补「成员程序也不在 → 回空」；`tests/test_cc_operator.py` 原因数与整批停清单。Windows 专用的进程枚举、注册表读取只在 Windows 跑，已用 pyflakes 扫过未定义名字；待真机（云端）验：在跑进程的路径能读到、写回成员配置后再开不再找。

## 12-01 凌晨：代录卡在「工作日期」（1.12.34 真机定因，下一步）

- 现象：1.12.34 找到并写回 `ExpressI-Cloud.exe`、认得 CC 自己起的实例、过了登录与选公司（行号取自数据根登记表，对），停在工作日期一步约 90 秒后 `unknown_screen work_date: Express Accounting`；失败后 CC 起的实例已收掉。
- 定因（真机只读窗口清单 02:13–02:14，证实）：工作日期框（#32770，Static「วันที่ทำการ」、Edit 控件 ID 500 值 `20261201`、按钮 ID 1「ตกลง」、ID 500「...」）默认填本机今天；Z1/TEST 期间 2021-01-01–2023-12-31（佛历 2564–2566），Express 弹「Message#. 71」（开程序时取本机日期、要输入在期间内的工作日期）与「Message#. 70」（วันที่ไม่อยู่ในงวด，带期间起止），按钮 ID 28416「&ตกลง」。CC 只按「ตกลง」：按到的是提示框的确定（工作日期框被压着、不可用），70 / 71 交替循环到超时。
- 口径（主会话 12-01 定，与本地同一套）：工作日期填本批单据的日期（同一本账套，取本批第一张）；单据日期不在账套期间内本来由开始前预检按 `period_outside` 停下问人，CC 不自己改日期。
- 适用范围（主会话 12-01）：不只旧测试账套。跨年后补录上一年的单（例如明年 1–3 月往 2026 年度账套录 12 月的票，本机「今天」不在期间）本地、云端都会碰到，属年底前必须上线的缺陷。
- 已做（12-01 凌晨，`cfab62460` + `919170e89`）：工作日期框照旧先按确定（今天在期间内时行为不变）；Express 弹 Message#.70 / #.71（配方 `session.work_date_refused`）时按掉提示，在工作日期框（Static「วันที่ทำการ」所在、可用的 #32770 里唯一的 Edit）按现值的格式与历法填本批第一张未录完单据的日期（`desk.work_date_text`：`YYYYMMDD` 或 `DD/MM/YYYY`，年份 >2400 按佛历；认不出格式不填、停下带原文），WM_SETTEXT 后按「ตกลง」；填不进（框还没恢复可用）下一轮再试；填过仍弹 → `period_outside` 停下，说明带填的日期与 Express 提示原文。批次开 Express 前把工作日期交给会话（`Runner._open`）。测试含跨年补录一例。待真机：日期格 WM_SETTEXT 是否生效、现值格式是否随区域设置变。
- 原计划（已按上条实现，留作对照）：工作日期框按控件 ID 500 填本批单据日期（格式按框里现值 `YYYYMMDD`，真机核是否随 Windows 区域设置变）再按控件 ID 1；认出 Message#. 70 / 71（标题）时不再按确定循环，改日期一次，仍弹就把提示原文带回、整批停。真实客户账套都是当年度，碰不到这一步，不挡云端其它验证。
- 1.12.35（31d793146 + VERSION）：开公司这一段停下时说明里带当时弹窗的标题、文字与按钮（登录窗不记），以及工作日期按钮为什么没按下去；工作日期本身未改。

## 12-16：重放到最新 main（窗口 express-cloud-stage2-main，用户 12-16「云端可以全开……打开后可以一步步的做」）

- 做法：不逐个重放 81 个提交（同一批文件来回改），对 main 6ffa02b4d 三方合并一次、逐个解冲突，再按层分 4 个提交（服务端 / 代录 / 云端 CC / 连接页），每个提交说明列出原提交号。原分支 `pearnly/express-cloud-stage2-v136`（87820eeb1）不动。`87820eeb1` 只是测试包版本号（写明不合），丢弃；版本号用 main 的。
- 冲突 17 个文件，按「main 新结构 + 第二阶段功能」解：四语翻译包、ERP 词条、copy-approved、shared-parts 取并集（`SETTINGS.operatorLogin` 那行 11-30 随键作废，删掉，否则文案闸门拦）；`cred_handoff.take` 留 main 的 busy 日志（4aace42af）+ 第二阶段的 `limit`；`express_masters` 留 main 的读时（`express_read.times()`）+ 第二阶段的 folder / rows；`main.step_poll_loop` 用 main 的 `handle(cfg, qc, task)` 签名包上第二阶段的 `_handling()`；`desk` / `win32_desk` 的导入合并（`Hung` 与 `work_date_text`、`is_express_name` 都要）；`cc_projects.connect` 三项都给（computers、remove_computer、管理员的 logs）；代录原因数 37 + 37 → 38（record_locked、program_missing 都在）。
- 跟进：`pearnly/cc-connections-page`（连接页每类一行）、`pearnly/express-local-cloud-copy-a39fbb`（拿掉 `cloud_entry` 开关、`source_of` 进 main）排在本线前面；它们进 main 后本分支变基，连接页以前者的新排版为准、云端行内容接进去，`source_of` 用 main 那份。
- code-review（medium，相对 origin/main 全部改动，重放后）：3 条，真问题 1 条已修——ERP「电脑」组移除离线电脑只退役不删它报的账套，对话账套选择器（`cc_projects._covering` → `books.for_company` 不按电脑筛）仍列出、可能默认到已退役电脑的账套；改为退役后 `books.drop_device`（同电脑自己断开）。2 条小问题记下不改：读主档必需表收紧到 STMAS / ARMAS / APMAS 三张（本地也受影响；Express 空账套这三张都在）；`set_express_exe` 以新读的快照整份写回成员（与托盘进程同时改成员时窗口极窄）。

### 12-16 夜真机复验清单（20:00–07:00，连之前发主会话申请，批了再连）

前提：测试机1 当桥（装本分支测试包，版本号用不合入的探针提交抬到 1.12.37，云端那份随包）；testerp 测试栈 `lab-start erp` 挂本分支源码（服务端的来源判据、电脑组、移除都要新代码）；云端主机「-01」账号。12-01 收尾已「移除」，云端应无我们的安装（先只读核）。不代输任何真实密码：远程桌面密码、Express 登录要输时停下报主会话、请用户到场。

| # | 项 | 操作 | 读回 / 通过标准 | 需用户到场 |
| --- | --- | --- | --- | --- |
| 0 | 准备 | 占用表登记测试机1；lab-start erp（本分支源码 + 本地前端）；测试机1 装测试包、清 DNS、重启 CC | 安装包 / exe 哈希回读；副本收到 1.12.37 心跳 | — |
| 1 | 云端残留只读核 | 连上后只读查 `%LOCALAPPDATA%\Pearnly`、启动项 CC.lnk、凭据管理器 `Pearnly CC` 两条、账号现有会话 | 都没有；记会话号 | — |
| 2 | 连接（密码输一次记住） | CC 设置 → 连接 → 云端 Express →「连接」弹窗填地址、账号、密码 | 连上；`cloud_link.json` 不含密码；凭据管理器多 `TERMSRV/<主机>`、`Pearnly CC/cloud/<主机>` | **是**：密码由用户输 |
| 3 | 自动安装（路径 A） | 连上后不碰屏幕 | 桥日志「云端安装连接已起 → 结果=paired」；云端出现 CC-Cloud、CC.lnk；安装会话自行注销；连接窗口不跳前台 | — |
| 4 | 装后自启 + 成员下发（D3） | 平常连接新登录 | 云端 CC 进程在；云端日志「云端成员 · 结果=」；心跳经隧道 200 | — |
| 5 | 找到账套（D4） | 等云端报状态；连接页云端行展开 | 行下列出云端数据文件夹与账套数（对上 ExpressI-Cloud 下的数）；「重新查找」可用 | — |
| 6 | 电脑组 + 公司添加里出现云端账套 | ERP「从连接添加」看「云端 Express」标签；CC 选公司看云端标签；电脑组看云端那台 | 标签有行（Z1 等）；电脑行「云端 Express · 经 <桥电脑名>」 | — |
| 7 | 直写一张 | CC 对话选 Z1(TEST) 直写采购一张（测试票） | 写进云端 Z1/TEST；DBF 读回一致；默认账套不落 DAT | — |
| 8 | 代录一张（含工作日期） | 代录采购一张；Express 登录由用户在弹窗输一次 | 过登录 → 选公司 → 工作日期（旧年度 TEST：弹 Message#.70/71 后自动填单据日期）→ 进公司 → 录入 → 保存；读回一致 | **是**：Express 登录密码由用户输 |
| 8a | 核公司（云端状态栏读不到，按进程占用） | 同 8；「故意进错公司」：CC 开着 TEST 的那一刻，在云端跑只读探针 `express-company-open-probe.ps1 -Book <DAT 目录>`（同一套重启管理器查询）看这个进程号是否只占 TEST、不占 DAT；代录侧把目标换成 DAT 的判法由单测覆盖（真机造不出「登记表行号选错」） | 进对时代录日志记占用结论 ok、往下录；探针显示 CC 起的进程只占 TEST | — |
| 9 | 桥重启不重装 | 重启测试机1 CC | 自动连；自动安装 结果=skipped；云端几秒内接上 | — |
| 10 | 断开只断开 | 「···」→「断开连接」→「重新连接」 | 三条凭据仍在；免输重连；云端 CC 接上 | — |
| 11 | 电脑「取日志」（产品地图要真机记录） | ERP CC 设置 → 连接 → 测试机1「···」→「取日志 › 最近 6 小时」 | 约半分钟变「下载日志」、zip 能下 | — |
| 12 | 移除（最后做，先报主会话） | 「···」→「移除」 | 云端 `cc-cloud-uninstall.txt` 删前在 / 删后不在；三条凭据都删；`cloud_link.json` 无此连接；副本里云端那台电脑行离线（12-01 的缺陷：移除后仍显示已连接，要读回 `last_seen_at` 为空、账套名单已删） | — |
| 13 | 收尾 | 注销云端会话（用户或我们按授权）；lab-stop；测试机1 装回正式版；释放占用 | 三域名回线上、正式 CC 在跑、云端无残留 | 可能：注销 |

结论按「通过 / 不通过 / 没测到（原因）」逐项回填本节，真机记录行按产品地图格式另写。

### 12-16 主会话定：引导卡上选账套不记成公司现用账套
- 起因：⑨c（11-28）把人在对话里选的账套（`ledger.choose(by="page")`）按公司 + 年度记进 `choices.ACCOUNT_SET`——与网页「这家这一年用哪套」同一个键，也就是公司现用账套（网页采购 / 销售写哪本、主档同步读哪本）。main 之后把单据、收款、Cowork 文件夹任务、回读四张引导卡的账套题都接成 `by="page"`，卡上选一次就会悄悄改掉公司现用账套。重放后补跑流程 `erp.cc.operator.intake.other-book` 红 2 格就是它。
- 改：`ledger.choose` 分 `PICKER="page"`（右栏选择器，交产品记住）/ `GUIDE="guide"`（引导卡，只设本对话）/ `cc`；四张引导卡改 `by="guide"`。右栏选择器照旧：同期两本都覆盖时记在该年度下（改公司现用，同网页选一次）；这个月一本都不覆盖时记在 `uncovered` 下（只给对话默认用，`target.current` 不读它，不改公司现用）。
- 同类核对：`by="page"` 的调用方全仓只有这四张卡与右栏选择器接口；LINE 收款按「公司 × 年度」记账套（ERP Express Choice，`collection.service.choose_menu`）是另一条路，不动；验收脚本 `scripts/acceptance/site/cowork_*_post.py` 用 `by="page"` 模拟右栏选择器，Cowork 没声明 `remember_ledger`，不受影响。
- 流程 `erp.cc.operator.intake.other-book`：只改造数据方式——对话账套改由引导卡设（`by="guide"`），公司现用仍是 T.8；断言不变。

### 12-16 主会话定：云端核公司改用进程占用（替代依据）
- 起因：云端 Express 主窗状态栏是 BCGPStatusBar，WM_GETTEXT、UI Automation、MSAA 都读不到字（12-01 03:1x 证实），代录停在「进公司后核对」。本地状态栏是通用控件 msctls_statusbar32，照旧逐字核对，不受影响。
- 做法（`express_operator/book_holders.py`，`Session.company_ok`）：只在主窗状态栏是 BCGPStatusBar、读不到字时用。Windows 重启管理器只读查「目标账套目录、同一数据根下其余带 *.DBF 的文件夹（程序所在文件夹、系统表文件夹 `secure` 不算，最多 64 个）里的表文件被哪些进程开着」，整次 8 秒超时。两条都满足才算进对：目标目录被 CC 自己起的那个 Express（按进程号）开着，且它没开着别的账套目录。开着别的账套目录 → `company_mismatch` 立刻停、不写；目标目录没被它开着、查询出错或超时 → 当作不满足，照现有口径等到时限报 `unknown_screen`，说明里带「book holders: <结论> <出错原因>」。
- 局限（替代依据，不是原口径）：读不出公司名，只能证明这个进程开着这个目录（一个目录只登记一家公司）；只比同一数据根下的兄弟目录，别的年度根下的目录不查（Express 一次只开一家）；人在同一会话里另开的 Express 不是 CC 起的进程号，不算。
- 单测 `companion/tests/test_book_holders.py`：占对 / 占了别的目录 / 两个目录都占 / 没占 / 别的进程占着 / 查询失败 / 超时 / 本地读得到字的状态栏不改用占用。重启管理器本身的调用只能真机验（今晚清单第 8a 项，另加「故意进错公司」一次看它停下）。

### 12-16 夜真机：准备段结果（测试机 2 当桥，testerp 实验栈 live 本分支 a2400a138 + 本地前端）
- 0 准备：测试机 2 CC 1.12.27（exe 0E16CD91）→ 1.12.37 测试包（run 49760776127，探针 10d0afadd，exe 6C3323F5）；电源不睡眠、合盖不动作。testerp 实验栈 live 本分支，外部读回对话页前端 index.ChRqSbtp.js（本机构建）、服务端带 `cc_service.remove_computer`。测试号 e2eerp 按共享笔记「测试环境-测试号免密登录CC.md」一次性登录键登录 CC，没输密码。对话页打开即登记这台电脑：设置 → 连接里站点、MR.ERP、本地 Express 已连接，电脑组「<测试机2电脑名> · 本地 Express · 已连接」。**通过**
- 2 前半段：云端 Express 一行显示「连接」按钮；弹窗标题「云端 Express」，上半「远程连接」地址 / 用户名 / 密码，下半「Express 登录」用户名 / 密码，取消 / 连接（未填时连接置灰）。**通过**（输密码以后的部分等用户）

真机记录 | erp.cc.action.computer-logs | 2026-12-16 | a2400a138 | 测试机2（CC 1.12.37 测试包，run 49760776127）+ testerp 实验栈（本分支 live） | 通过 | e2eerp 在 CC 设置 → 连接 → 电脑 <测试机2电脑名>「···」→「取日志 ›」→「最近 6 小时」，约 40 秒内行内变「下载日志」，点下载得 cc-logs-<测试机2电脑名>-20261216-1657.zip（4035 B）；子菜单三项都点得到
真机记录 | cowork.cc.action.computer-logs | 2026-12-16 | a2400a138 | — | 没测到：今晚 testcowork 实验栈已收（15:15 lab-stop），只有 testerp 实验栈；改动是电脑行共用组件（ComputerRow 加 twin / 小字），ERP 一侧已真机通过 |
真机记录 | cowork.cc.action.computer-logs | 2026-12-22 | 16b11fcf5 | 测试机2（CC 1.12.52 测试包）+ testcowork 实验栈 | 通过 | 19:06–19:09：员工账号看不到「取日志」、直接调也被拒；管理员取「最近 24 小时」不到一分钟出「下载日志」，zip 里 activity / companion / window 三份，时间都在 24 小时内；电脑活动日志与服务端下载记录都有。密码抹成 *** 没测到：这段日志里本来没有这类内容

### 12-16 夜真机：云端段结果（19:41–20:17，测试机 2 当桥，用户到场输两次密码）
| # | 项 | 结论 | 要点 |
| --- | --- | --- | --- |
| 2 | 连接（密码输一次记住） | 通过 | 第一次 disc_516：测试机 2 没有服务商登录软件留下的 `RDP6\Session.rdp`，端口用了默认 3389、域空。补一份同样的 Session.rdp（地址 / 端口 <服务商端口> / 域三行）、「移除」旧连接后用户重填一次即连上；`cloud_link.json` 记 port <服务商端口>、domain 读自 Session.rdp，不含密码 |
| 3 | 自动安装 | 通过（有一处缺陷） | 同一进程里第一次连接已记「试过」，「移除」没清 → 重填后不首装（缺陷 A）；重启 CC 绕过。首装连接回到 19:47 留下的会话 → no_handshake → 页面「需先注销云端登录」+「重新连接」（照设计）；注销该会话后点「重新连接」，24 秒 paired，安装会话自行注销 |
| 4 | 装后自启 + 成员下发 | 通过 | 平常连接新登录后云端 CC 由 CC.lnk 拉起，经隧道 heartbeat / lease / next_request 200；成员站点数=1 |
| 5 | 找到账套 | 通过 | 云端行展开：`D:\<云端账号目录>\ExpressI-Cloud` 16 个账套，自动找到（不用手填）；「重新查找」「添加文件夹…」在 |
| 6 | 电脑组 + 选公司云端标签 | 通过 | 电脑组「<主机> · 云端 Express · 经 <桥电脑名> · 已连接」；选公司「云端 Express」标签 2 家（含 Z1 测试公司）；Z1 对话默认账套 TEST（不落 DAT） |
| 7 | 直写一张 | 没测到 | 额度留给代录；11-30 在云端直写成功过（HP640624-001） |
| 8 | 代录一张（含工作日期） | **不通过** | 识别、日期题（照票面日期）、付款题都过；复核卡「写入」后「失败 1 张：需要处理」，单张账套题 PE2564-000001 选项 1 空白模板 DAT 标「推荐」、2 是 TEST；对话账套读回已是 TEST 却仍出题；选 TEST 提交回「没有记下：<公司>」。没走到开 Express，工作日期 / 核公司（进程占用）都没测到（缺陷 B） |
| 9 | 桥重启不重装 | 部分 | 重启 CC 后自动连、走首装是因为 cloud_seen 还是 false（预期）；装好后的重启没单独做 |
| 10 | 断开只断开 | 通过 | 20:17 「断开连接」：连接与密码留着、`halted=user`、`cloud_seen=true` |
| 11 | 取日志 | 通过（ERP）/ 没测到（Cowork） | 见上节真机记录 |
| 12 | 移除 | 通过（提前做，19:44） | 连接记录与两组密码删掉、行回「连接」；云端当时没装 CC，卸载无回执（预期） |
| 13 | 收尾 | 通过 | 20:16 注销云端会话（LogoffByUser）；实验栈识别变量还原（env md5 d6bb90f4，容器里识别变量全空）；源码换回 ledger-watch 工作树 0facdc03e 并读回（index.0ZHQ1-tU.js、无 remove_computer） |

云端主机上留下的（用户 12-16 定留着，明晚直接用）：`%LOCALAPPDATA%\Pearnly\CC-Cloud\1.12.37`（含标记文件）、启动文件夹 `CC.lnk`（**这个账号每次登录都会拉起云端 CC**：白天公司用这个账号登录时它会起来，找不到隧道盘就只等着、不碰账套、不弹窗）、凭据管理器 `Pearnly CC/cloud-device/<主机>`、`%APPDATA%\Pearnly`（日志与成员配置）。没有登录着的会话。

识别花费：实验栈识别 1 张测试票（Claude，约 1 次调用）。

缺陷（明天在代码里定因修，不在真机上来回试）：
- A：「移除」不清 `_auto_install_tried` / `_retry_by_person` 等按主机的标记，同一进程里重连同一主机不再首装。
- B：对话账套已定（TEST）时写入前预检仍出单张账套题；题里把空白模板 DAT 标「推荐」；答题回「没有记下」。
- C：云端 CC 还没装好时点「重新查找」没有任何反馈（命令发出没人接）；应显示「查找账套」转圈或不给点。

待改项（主会话 / 用户 12-16 记，今晚不做）：① 连接弹窗「地址」改成「选择登录程序」：CC 启动服务商登录程序一次、读它留下的 Session.rdp 取地址 / 端口 / 域（先实测 Session.rdp 是打开即写还是登录后写），远程用户名 / 密码与 Express 用户名 / 密码保留；② 没有 Session.rdp 时不让填端口，提示先用服务商程序登录一次；③ 云端「添加文件夹」改成从云端主机上点选（云端 CC 列出含 SCCOMP.DBF 的数据根 + 逐级浏览），手填只兜底。

## 12-17：昨晚三条缺陷的修复（白天，代码里）
- A（tomo_bridge `_forget_install_marks`）：「移除」时清掉这台主机本进程的自动安装标记（试过 / 待人点重试 / 需服务商处理 / 需先注销）。测试 `test_remove_forgets_the_install_marks_so_the_next_connect_installs_again`。
- B 定因：代录交单不经 `push.queue`，单上不记 ``ledger_book``（只记 ``ledger_task``）；没有对话上下文的地方（出卡片）准备这张单时 `conversation.wanted_for` 取不到对话账套 → 按日期选 → DAT 与 TEST 同期 → 出「这家这一年用哪套」的题，预选落在名单第一的 DAT；答题保存时有对话上下文 → 判出 TEST、不再问 → `precheck.save` 整批回「没记下」。修（按类）：`conversation.recorded_for(row, company_row)`：单上没记、但归一个代录任务时用那个任务那段对话的账套；`push.document`（所有写账准备的单据体）与 `precheck._book_of` 都用它。`target.current` 同期几本没选过时不默认空白模板。空白模板判据收成共用一处 `express_rules.targets.account_match.blank_template`（原来 ERP `cc_projects._blank_template` 与 Cowork `assistant.tools._blank_template` 各写一份）。同类核对：`conversation.recorded(` 其余调用（`pending` 的 recorded 标记、`api` 的未连接说明、`pos_day`、`push.queue` 的修改单沿用）只用于显示或不涉代录任务，不改。测试 `test_a_document_of_an_operator_task_uses_that_tasks_conversation_without_a_recorded_book`、`test_the_current_book_by_date_is_never_the_blank_template_when_two_cover_the_day`。
- C：云端 CC 还没报状态时点「重新查找」，行上显示现有「查找账套」（`_set_cloud_step("finding")`，报来状态时清）；人点「连接 / 重新连接」不论上一轮怎么结束都重试首装（原来只有 no_handshake 才许人点重试）。测试 `test_bridge_command_actions`、`test_a_person_connecting_retries_the_install_whatever_ended_the_earlier_round`。不新增文案。

### 12-17 夜真机复验清单（20:00 后，测试机 2 当桥，testerp 实验栈 live 本分支 + 本地前端；用完换回 ledger-watch 源码）
| # | 项 | 操作 | 读回 / 通过标准 | 要用户 |
| --- | --- | --- | --- | --- |
| 0 | 准备 | 测试机 2 装新测试包；实验栈 live 本分支；识别变量按需临时加、用完还原 | 版本 / 前端 js 名读回 | — |
| 1 | 云端 CC 白天日志 | 连上后只读看云端 `%APPDATA%\Pearnly\logs`（白天有人用这个账号登录时云端 CC 是否只在等隧道） | 只有等待 / 没碰账套 | — |
| 2 | 重新连接 + 自升级 | CC 里「重新连接」（存了密码，免输）；云端 1.12.37 → 新包 | 免输连上；云端 CC 升级到新版本并报到 | — |
| 3 | Session.rdp 写入时机 | 测试机 2 把手写的 `RDP6\Session.rdp` 改名，把服务商便携客户端（测试机 1 `RDP6` 文件夹）复制过来只打开、不登录：看是否立刻写出 Session.rdp；再登录一次看 | 记下哪一步写 | **是**：登录那次要用户输远程密码（可与第 6 项合并） |
| 4 | 代录一张（含工作日期、核公司） | Z1 测试公司、对话账套 TEST，代录 2021 年的测试票 | 不再出账套题；工作日期改成票面日期；核公司按进程占用判 ok；写进 TEST 并读回 | 若 Express 登录没存：输一次 |
| 5 | 故意进错公司 | CC 开着 TEST 时在云端跑只读探针看那个进程只占 TEST 不占 DAT | 只占 TEST | — |
| 6 | 直写一张 | Z1 直写采购一张 | 写进 TEST、读回一致 | — |
| 7 | 断开 / 重新连接 | 「断开」→「重新连接」 | 免输、云端 CC 接上 | — |
| 8 | 移除（最后，先报主会话） | 「移除」 | 云端安装目录与启动项删掉（回执）、三条凭据删、行回「连接」 | 之后再连要重输 |
| 9 | 收尾 | 注销云端会话；实验栈换回 ledger-watch 源码并读回；释放占用 | — | — |

## 12-17：三处界面改动（接手窗口 express-cloud-2，用户 12-17「就按效果图做」）

效果图（共享笔记「云端二阶段-界面改动效果图-1217」）用户审定后施工；改后截图（本分支前端源码 + 假桥数据）在共享笔记「云端二阶段-界面改后截图-1217/」。B 定因 12-17 白天在 testerp 实验栈只读核过：PE2564-000001（PUR-2026-238522）`ledger_book` / `ledger_book_from` 空、只有 `ledger_task`，与上节定因一致。

- ① 连接弹窗「地址」→「登录程序」：新桌面版 `cloud_prefill` 带 `program` / `rdp` / `domain`（页面据此出新样子；不进 FEATURES，没连云端的电脑 `state()` 照旧逐字节相同）；「选择… / 更换…」→ 桥 `cloud_pick_program` 弹原生选文件框（只收 .exe，页面不传路径）、以参数列表不经 shell 启动一次、每 2 秒看 `%USERPROFILE%\RDP6\Session.rdp` 最多 15 分钟，出现或变了发 `changed`，页面重取预填。地址 / 端口 / 域只来自 Session.rdp 或已存连接，显示为程序下一行小字；程序完整路径随连接存进 `cloud_link.json`（`program`）。旧桌面版照旧手填地址。
- ② 没有 Session.rdp（也没有已存连接）：程序下一行「需先用登录程序登录一次」（attention 圆点），「连接」置灰；不出端口 / 域可填的格。
- ③「添加文件夹…」从云端主机上点选：新增 ctl 命令 `browse.json {path}`（空 = 本机盘符，不列 `\\tsclient`；系统文件夹不列；一层最多 300 个，超出标 `more` 不悄悄截断）与 `remove-place.json {path}`（同本地移除，最后一个不移除）。浏览结果随 `status.json` 的 `browse` 回（带编号）；桥等 20 秒没回在 `cloud_status` 里换成 `timeout`（页面不自己计时）。弹窗每次打开现取（先到第一个数据文件夹所在那层，面包屑可回盘符），数据文件夹带账套数；已添加的按云端此刻报的数据文件夹判、勾选禁用，移除后回到可选；云端数据文件夹 / 账套数 / 查找时刻变了就重列这一层；只显示这一层此刻的结果，不拿旧的冒充。云端没报状态时显示「查找账套」转圈、未连接显示「未连接」，添加置灰；路径框仍可手填兜底。
- 同类核对：本地 Express 文件夹行本来就能「×」移除（只剩一个时不能）、添加走 Windows 选文件夹窗口——云端文件夹行补上同样的「×」移除，口径一致；本地不改。
- 新增词条 3 个（四语）：登录程序 / 需先用登录程序登录一次 / 选择…；文案闸门拦截 0。产品地图 `erp.cc.action.cloud-express` 已改。
- 注意：云端主机上现有 1.12.37 云端 CC 不认 `browse` / `remove-place`，要随新测试包自升级后才能实测③（今晚清单第 2 项之后）。

今晚清单补充（接在上节清单后做）：
| # | 项 | 操作 | 读回 / 通过标准 | 要用户 |
| --- | --- | --- | --- | --- |
| 3a | 选登录程序 | 与第 3 项合并：连接弹窗「更换…」选服务商便携客户端 → CC 启动它 | 程序启动；Session.rdp 出现后弹窗小字自动填地址 · 域、「连接」可点；没有时显示「需先用登录程序登录一次」 | 登录那次要用户输远程密码 |
| 10 | 添加文件夹点选 | 云端 CC 升级后：展开云端行 →「添加文件夹…」 | 现取到 `D:\<云端账号目录>` 一层，ExpressI-Cloud 勾选禁用带 16 个账套；可点进别的文件夹、回盘符；20 秒内有结果 | — |
| 11 | 移除 / 再添加一个数据文件夹 | 若云端有第二个数据文件夹：行上「×」移除 → 再开弹窗 → 选它添加 | 移除后行上消失、弹窗里回到可选；添加后行上出现、账套数对 | — |

## 12-18：首次连接撞上残留会话（工作清单-1215 第 6 条）

评估（共享笔记「评估-云端残留会话-1218.md」，主会话 12-18 审定「两处都做」）：残留会话有三种来源——客户自己用服务商登录程序登录后没注销的工作会话（首次连接时最常见）、桥之前云端 CC 还没装好时的平常会话、人手动或旧版留下的。RDP 客户端这一侧列不出也问不了服务器上的会话，那个会话里也没有我们的程序，证明不了是我们的；安装脚本的护栏正据此写 `kept` 不注销。**不自动注销、不发键**（客户可能开着 Express、单据没存）。

- ① 注销后自动接着连：挂着「需先注销云端登录」时，CC 自己的连接窗口被远端注销（只认 `exDiscReasonLogoffByUser`）→ 桥替人再连一次（同人点「重新连接」：未报到的连接走安装连接）。每台主机只替一次，再不成就停在需先注销等人点；人点连接 / 移除时重置；排着时宿主换了（人断开 / 移除）不替。`tomo_bridge._connect_after_logoff`，测试 `test_after_the_blocking_session_is_signed_out_the_bridge_connects_again_only_once`。
- ② 被挤时话说对：人按提示用服务商登录程序进去注销会先挤下 CC 的连接——挂着需先注销时被挤，`cloud_status` 仍带 `install_logoff`，行上状态写「需先注销云端登录」（现成词条）而不是「账号已在别处登录」；「重新连接」照旧先弹挤掉确认。测试 `test_replaced_while_waiting_for_the_sign_out_still_says_sign_out_first`、`tests/test_cc_cloud_express.py` 两条。
- 不新增、不改文案。

## 12-22：第四批（单独上线）——变基与遗留缺陷

分支 `pearnly/cloud-stage2-1222-451067`，变基到 main f0ca030b1（冲突 3 处：`cc_desktop/contracts.py` 两边都加函数、ERP 词条表两边都加行、代录原因数 38 → 39，都两边保留）。只在本机的 `express-cloud-stage2-fix` 三个提交不再拣：缺陷 A 已由「removing a cloud Express link forgets …」、缺陷 C 已由「a rescan sent before …」实现（后者改为未报到时显示查找账套转圈，不是置灰）。

- **代录卡在账套题**：12-16 的缺陷 B，定因与修复见 12-17 一节（`conversation.recorded_for`），差夜间真机。
- **「断开连接 = 删除」**：12-19 在测试机 2 看到的不是 Cowork 与 ERP 两个视图不同，是那台装着 main 的 1.12.43——正式版桥的 `cloud_disconnect` 一直是删连接（`settings_link.disconnect` → `store.remove`），本分支 11-28 起已改成只断开。两产品用的是同一个组件、同一个桥动作。补一处：新页面遇到旧桌面版（回包没有 `forget`）时这一项如实写「移除」（现成词条）。
- **旧键被不认识它的版本丢掉**：两头修。① `CloudLink` / `Member` / 文件最外层把不认识的键留在 `extra`，改写时原样写回（以后的版本加键、装回这一版不再丢）；清掉的已知键不会回来（`_LINK_KEYS` 与 `to_dict` 有测试对齐）。② 1.12.49 及以前的正式版仍会丢：这样的文件没有 `cloud_seen`（读成 None），启动时不替人连，等人点一次连接、云端 CC 报到后恢复自动连。
- **云端残留会话**：「移除」后云端小进程删干净我们的目录，再看本会话开着什么——没有 Express / Excel / Word 进程、也没有任何程序窗口（资源管理器只算开着的文件夹）才注销本会话，否则留着；结论与开着的程序名写 `cc-cloud-uninstall.txt`。没连着时移除没有通道，会话照旧留着（同云端安装的已知限制）。首次连接撞上别人留下的会话仍不注销（12-18 口径不变）。
- **账套跟着单走（A5）：12-22 晚真机否定，已撤**。原做法是程序文件夹没登记这本而数据根登记了时，Express 从数据根起、行号取数据根那份。本机实测（1.12.52）：起始位置读回确是数据根，Express 列的仍是程序所在文件夹的登记表；两份差一行，按数据根的行号点开了另一家，被核公司拦下，一个字段没写。现在 `Session._list_home`：程序文件夹有登记表就只认它，没登记这本在动列表之前停下请人选，起始位置回到程序文件夹；程序文件夹没有登记表（云端程序装在别处）时照旧用数据根，这条没测到。载荷不变。

### 12-22 代码审查（medium）修的三处
- 云端添加 / 移除 / 重新查找数据文件夹后，直写循环重读成员（`cloud_books._apply` → `link.bump`）；原来只写了成员文件，要等云端 CC 重启才生效。
- 断开、被挤、停住时清掉行上的「查找账套」步骤（`_stop_cloud_host`）；原来云端 CC 没报到就断开会一直转圈，也不出「重新连接」。
- （已随 A5 撤掉）按数据根行号选错后改停 `company_pick` 的分支已删，进错公司一律 `company_mismatch`。
- 「连接」里加只有数据、没有程序的文件夹成为主根时，成员的程序路径不再换成那里不存在的 `ExpressI.exe`（`express_machine.apply_roots`：新位置真有程序、或原来的已不在才换）。
- 另删 `pool_peers` 里变基后与主线重复的一段（取最近报到时刻），行为不变。

## 12-22 晚真机：密码被拒时一直「正在连接」

现象（1.12.53，带安装命令的那次连接）：远程密码被拒，系统弹出要密码的「Windows 安全」框，被连接窗口挡在后面；控件不发断开、不发登录失败，页面一直「正在连接」，不报错也不超时。

改了三处：

- 控件第 5 版非脚本接口的 `AllowPromptingForCredentials` 设为假并读回（`cloud_link/nonscriptable.py`，下标 63 / 64 按 MIDL 生成的头文件各级接口声明顺序数，同一数法得已有的 23 / 24 / 25 / 30）。微软文档只写「为假时不能向用户要凭据」，没写随后发哪个事件；旧控件没有这个接口或设不进去时照常连。
- 「正在连接」加 120 秒总超时（`session.CONNECT_SECONDS`）：到点没有登录完成也没有断开，按登录失败停住、关掉这次连接、不自动重连。网络不通时控件自己会报断开（照旧退避重连），不走这条。
- 「登录程序」不收 CC 自己安装目录里的程序（这次被选成了账套索引工具）。

待真机：设了不弹框以后密码不对时控件报的断开原因是多少、是否落在已登记的登录失败原因里（不在的话会按普通断线退避重连，要补进 `reasons.LOGIN_DISC_REASONS`）；系统密码框是否确实不再出现。

## 12-22 晚真机：云端代录停在核公司

现象（1.12.53，云端 Z1 / TEST，两张采购）：登录、选公司、工作日期都过，进公司主窗后停成认不出的画面（`book holders: none`），什么都没写。

定因：云端这版 Express 停在主窗时一个表文件都不开（本机那版进公司后开着 23 个）；打开单据窗口（只打开、不点新增）1 秒内目标账套的表就被它占着。主窗上按占用核公司在云端永远核不出来。

改法：

- `Session.ensure_open`：状态栏读不到字、停在主窗、占用查不到（查询没出错）满 12 秒，记「核公司推迟」放行；查到开着别的账套照旧立刻按开错公司停；占用还没出现时不再落到「开错公司」的判断。
- 引擎开了单据窗口、还在浏览态时调 `Session.confirm_company`（探路与录单同一个开窗入口）：只占目标账套才继续；占着别的 → `company_mismatch`；20 秒内一直查不到 → `unknown_screen`。核不上先关掉刚开的窗口再停，一个字不写。
- 引擎每一步的事件同时记进这台电脑的日志（`operator step · …`）。
- 状态栏读得到字的 Express（本机那版）路径不变。

待真机：云端开窗后核上、往下的新增 / 填格 / 保存各步。

## 12-22 晚真机：明细第 1 行的两处

- **未冲定金提问（Message#. 4652）**：供应商有没冲完的定金时 Express 问要不要拿来冲这张单。配方加 `deposit_offset`，固定按 ยกเลิก（不冲，与直写一致）；销售一侧按同一句式一并认，没有实机样本。待真机：按了之后是否照常接着录。
- **带格式的物料编码敲错位**：账套 `ISINFO.STPICT = 99-!!!!-!!!!!!` 时光标到分隔位 Express 自己补「-」并跳过，照原样敲成 `15--GEN-I-PS2`。现在品码格按账套格式不敲固定位上的分隔符（`book.keys_for_picture`，`Engine._item_keys`），编码里的空格照敲，读回仍按完整编码核；编码不合格式或账套没有格式照原样敲。采购、销售的明细都走这一处。不是云端特有：本机能找到的 167 份账套设置副本里 17 份带分隔符（14 份物料编码、3 份只有科目编码）。科目编码格式（`GLPICT`）代录不敲科目，不涉及。


## 12-22 晚：上线前必补（云端只做直写；代录已由用户定不做）

- **同一件可能写两张**：同一个 Windows 账号的两个会话各跑一份 CC（云端主机每次登录都起一份，单实例锁只管本会话）会领到同一件；「写过没有」原来在拿账套锁之前查、放锁之后记。现在持着账套锁再查一次，写成当场记下（单号），完整回执放锁后补记；登记文件改写前加跨进程锁，两份各写各的账套时不互相盖掉。没有改成「全机只许一份 CC」：旧会话里那份占着名额时，新会话那份（桥连着的）反而起不来。第三批 b202ed19d 在写入提交那一刻登记，与此不冲突，变基时两处都留。
- **云端 CC 停了页面仍写已连接**：桥记下云端最近一次来领单 / 报心跳 / 报状态的时刻，登记了站点而超过 180 秒没动静（与服务端判电脑在线同一时限），云端行照离线电脑写「连接中断」、给「重新连接」；重连后仍不报到，走原有的「需先注销云端登录」。没加新词条、没加新的通信。
- **排着的单没有超时**：核过不用补。排队的单每分钟记一次在等什么（`push._queued_note`：电脑离线 / 等待电脑 · 名称 / 没有电脑能写），云端电脑与本地电脑同一段、同一时限；22:24 断开只等了 2 分 43 秒，没到 3 分钟，所以当时没看到。本地也没有「等多久作废」，另加是新规则，要用户定。

三处都只跑了单测，没上真机。

## 12-23 夜：移除后云端旧会话注销不掉（D-62）

- 现象（1.12.57 真机）：没开 Express 时点「移除」，云端记录写了 `logoff=True`，12 分钟后旧会话 270 还在；重新连接接回它，启动项不跑，云端 CC 起不来。
- 定因（真机对照各一次）：移除时桥先断开，注销命令 2 秒多以后才执行，会话已是断开状态。断开状态下 `logoff.exe` 不带会话号返回 0 却不生效；写明会话号的那次生效，重连得到新会话 273。
- 修：移除小进程与安装脚本的注销都写明本会话号；安装脚本注销返回失败时走原有的备用退出，移除小进程把退出码写进云端卸载记录。单测扫一遍全部注销，不带会话号就红。
- 同类：全仓只有这两处注销。「断开连接」与人手动粘贴的安装命令不注销，是原定口径。云端 CC 停了、会话还在时重连救不回来是另一件：那个会话本来就该留着。
- 注意：以前移除小进程的注销在断开状态下从没真正生效过，现在会生效。所以「开着别的程序窗口就不注销」这道判断也要在真机看到一次，复验时第二轮多开一个记事本核记录里有它的名字。

- 同批（主会话 12-23 定）：「移除」连带删云端本用户凭据管理器里我们存的两种——Express 登录（`Pearnly CC/Express/…`）与设备密钥（`Pearnly CC/cloud-device/…`）。原来只删办公室电脑那份，云端留着客户的 Express 用户名和密码；「取消授权」那条路本来就请云端删，两处统一。直写循环停下之后才删（正在写的那张要读录入人）。已写登记、没做完的修复、日志、缓存留着。
- 已知限制：点「移除」时云端没连着，就没有通道请它删，程序、启动项、凭据都留在云端。

单测过，没上真机。

## 12-26：搬到第三批之上与补审

- 没带账套的写账件：第三批定为任何成员都不写（用户 12-01），本批原来「云端成员带了文件号就由文件号核对」那一段去掉，连同它的单测；同一件事由 `companion/tests/test_task_account_required.py` 守住。
- 「写过没有」的登记：第三批在写成那一刻由写入层记下（`shared_write.for_task`），本批在持账套锁后再查一次。合起来：第一份 CC 写成后当场被杀，第二份持锁再查时看得到，不写第二张（新加用例，去掉持锁再查就红）。写入层不记的（作废）仍在放锁前补一条。
- 定金框、物料编码格式：第三批已有定稿，照它的。

### 补审查出、已修
- **云端 CC 找不到上次写到一半留下的撤销日志**。远程桌面主机给每个会话单独的临时文件夹（12-23 真机：267、268、270、273 各一个），云端 CC 又只在新会话里起来，按临时文件夹找撤销日志就永远找不到：半张单撤不掉，重派又写一张。修：云端启动入口在导入主程序之前把临时文件夹固定到 `%LOCALAPPDATA%\Pearnly\cloud-temp`（`runtime_mode.steady_temp`）。本地不变。
- **云端不跑启动清理**。第三批的启动清理（`tidy`）放在 `_run_dbf` 后段，本批的云端分支在那之前就返回。临时文件夹固定后注销不再替我们清，读账副本会越积越多。修：云端分支也起一次。

单测过，没上真机。真机要看：两次不同会话里云端 CC 用的是同一个临时文件夹。

### 云端 CC 停了、会话还在时（D-64）
- 现象（12-23 真机，人为结束云端 CC）：点「重新连接」先显示「已连接」约 3 分半，之后才提示需先注销云端登录。单据停着，不写错。
- 定因（读代码）：① 桥一换会话就把「最近一次有动静」当成现在，再等满 180 秒；② 云端 CC 只在新登录时由启动文件夹拉起，重连接回旧会话不会再起；③ 云端主循环里没接住的错误会让整个进程退出。
- 修：
  - 如实显示：报到过的云端连接，登录上以后还没收到云端第一声时，桥回「正在连接」；90 秒没回就按「没有动静」显示「连接中断」，回了立刻换成「已连接」。90 秒的依据：在跑的那份最慢等到它自己 60 秒一次的兜底，新登录拉起约 40 秒。首装、已提示需先注销的，显示不变。没有新文案，网页不用改。
  - 不轻易停：云端等隧道与主循环出错就记日志，隔 5 / 15 / 60 秒在本进程里重来；升级、移除、停止照常退出。
- 还剩：进程被外力结束（被人或主机结束）时，重连仍救不回，要在云端注销一次。用计划任务在重连时拉起的做法见评估，要用户先同意，没做。

单测过（逐处去掉修法都会红），没上真机。

### 重连时拉起云端 CC 的计划任务（D-64，用户 12-26 同意）
- 只建一条：`Pearnly CC (<域>-<用户>)`，建在连接所用的那个 Windows 账号下。本账号「远程连接到会话」时打开启动文件夹里现有的 `CC.lnk`，不做别的；普通权限、本人登录着才跑、不存密码。任务名整台主机共用，所以带账号名。
- 什么时候建：装在我们目录里的云端 CC 每次起来后在后台看一次，没有才建。已有的不改，主机管理员停用了也不改回来。
- 建不成：只写日志，页面不提示，其余照旧，等于没有这条任务。
- 什么时候删：「移除」连接时，先于快捷方式删；删不掉就停用，结果写进云端移除记录（`task=False` 是没了）。配对失败、删掉快捷方式时也删。同名但不带我们标记的不碰。
- CC 已在这个会话里跑时不会多一份（单实例锁）。同一账号有两个会话时，另一个会话里可能多起一份：它够不到隧道就只等着，不领单；原来新登录也会这样。
- 已知限制：点「移除」时云端没连着，任务和快捷方式一起留着，与原来一致。
- 离线验过：四份脚本语法；用假的任务服务走过新建、已有、同名别人的、建不成、删、删不掉改停用。常量逐个对过微软文档。真建真删的用例只在 Windows 上跑。
- **没验、要在云端主机看**：普通账号建不建得成；接回旧会话触不触发（微软文档没写）；两个会话时落在哪一个。

### 第一次点「连接」也先说一句（用户 12-26；**当晚作废**，见末节：CC 有了自己的会话）
连接弹窗里点「连接」，先出现有的那句「别处的登录将断开」，确认了才连；这次打开里答应过、或 CC 自己此刻连着（重新登录）就不再问。文案复用，没有新增。假桌面桥上看过：确认框盖在弹窗上面，取消不连，确认后照常「正在连接」。没上真机。

### 会计在同一台电脑上用服务商的登录程序：让开（用户 12-26：CC 与会计共用一个云端账号）
- 事实（11-30 22:00 真机日志）：用户在测试机 1 用登录程序登进云端，接管了 CC 连着的那个会话；云端 CC 没停，之后仍每 4 秒领单，都成功——登录程序把本机的盘连同隧道盘一起带了上去。后来「停住就关窗、停中转」的改法把这条路断了。
- 改：
  - 被挤时看本机有没有别的程序正连着这台云端主机（`cloud_link/local_use.py`，只读 TCP 连接表，按进程号排除自己）。有：只关连接窗口，中转、隧道盘、会话都留着；每 10 秒看一次，连着约 30 秒没有了就自己连回去，不用人点。没有：是别的电脑上的人，照旧停住等人点。
  - CC 启动时、断线到了重连时刻，会计正在本机用着就不去连。
  - 行上状态：让开时云端还在领单写「已连接」，听不到云端写「账号已在别处登录」。没有新文案。
- 改了一条老规矩：「被挤之后人点才重连」，本机登录程序挤的除外（用户 12-26）。
- 已知限制：她登录时没带上本机的盘，那段时间单据排队，关了再写；她在本机用着时又被第三处挤掉，CC 会以为她用完了，连回去可能挤到那个人一次。
- 单测过，没上真机。

## 2026-12-26 晚 · CC 自己的云端会话（用户：会计登没登小程序，CC 都照常用）

云端主机实测（探针包 1.12.70，用系统远程桌面代替会计，最后用户本人用小程序登了 2 次；没写任何账套）：

| 做什么 | 结果 |
|---|---|
| 会计登着，CC 带固定的启动程序连 | 3/3 另开新会话，会计没断 |
| 会计断开 5 秒 / 约 1 分钟 / 3 分钟后 CC 连 | 3/3 另开新会话 |
| CC 与会计各自断开再连，先后任意 | 全部回到自己的会话 |
| 会计注销后再登（CC 连着、CC 断着各一次） | 2/2 会计自己新开，没接走 CC 的 |
| 用户的小程序登进、关掉、再登 | 自己的会话；CC 的隧道盘心跳最大间隔 3 秒（每 2 秒一次） |
| 启动程序换一串字 | 又另开一个；换回来就回到原来那个 |
| 停掉云端 CC 后重连 | 计划任务 1 秒内拉起，落在 CC 自己的会话，没多起 |

- **规律**：主机按「连接时的启动程序」认会话。主机策略读到：每人一个会话（按启动程序分开算）、断开 30 分钟后结束会话。
- **做法**：平常连接一律带 `own_session.PROGRAM`（固定不改）；云端 CC 报自己在不在 CC 的会话里，桥记进连接，在的话自动连不必再等会计；
  会计会话里由启动文件夹拉起的那份 CC，看到 CC 自己的会话在就等着，不抢隧道。
- **「让开」留作兜底**：主机不认启动程序、或云端还没报过时照旧先看本机。
- **没弄清**：11-30、12-18 有几次带启动程序的连接被接回会计断开的旧会话，今晚没有重现。
- **没验**：正式代码没上真机（今晚用的是探针）；两边会话同时在时的真领单、真写账与代录。

### 第一次连接不提示；接到会计会话就还回去（主会话 12-26 晚）
- 「别处的登录将断开」只在被挤下线后再连时说（行上的「重新连接」、弹窗里的「连接」都是），第一次连接不说。文案复用，没有新增。
- 上面的结论只在这一台云端主机上成立。主机要是每人只给一个会话，CC 一连就接走会计正用着的那个。认出来的两条路：
  - 她在这台电脑上：起连接时她那条连接在，CC 连上 3 秒后没了。
  - 她在别的电脑上：那个会话里的云端 CC 每秒看一次连着的是哪台电脑；她连着 20 秒以上，5 秒内换成了桥那台，就报「被接走」。
    另一台电脑的 CC 连着的不算人。桥每次交来新会话都重新判断，还回去之后 CC 再连上不会又当成刚接走她。
- 认出来就关掉连接窗口让她登回来。她在本机：等她关了 CC 自己再连。在别的电脑上：停住，写「账号已在别处登录」，等人点重新连接。
  这台主机记为「共用会话」，之后自动连都先看她在不在用；删掉连接重新绑定才清。
- 人看过提示再点的连接，不还。
- **已知限制（认不出来的）**：她在别的电脑上，而她的会话里没有云端 CC 在跑（还没装、停了）或她刚登进来不到 20 秒；第一次装云端 CC 那一次。
  后一种接到旧会话时，原有的「需先注销云端登录」会说。两种都会先把她挤掉一次。
- 单测过，逐处去掉都会红。没上真机，也没有这种主机可试。
- 「移除」：会计会话里也有一份从同一目录起的云端 CC，占着文件目录就删不掉、再绑定又被当成已在跑。现在删目录前先结束从我们目录起的那几份。
- 代码审查（medium，两遍）：重要问题 4 处，都在这两笔新代码里，都已修并补用例。

### 隔很久以后的第一次登录会认错会话：换号另开（12-26 21:32 真机重现，当晚补）
- 重现：CC 连着自己的会话，会计隔了一个多小时登进来，主机把她接进 CC 的会话，CC 被挤。CC 让开，她退出约 30 秒后自己连回，排着的采购随即写成一张。
  两分钟后原样再试，她就另开了自己的。11-30 三对、12-18 一对也都是「第一次认错，紧接着再连就对」。主机里为什么这样没查到。
- 只让开不够：她可能一整天都登着。改成 CC 换一个编号（启动程序后面加数字）马上重连，另开自己的会话，原来那个留给她。她那边不断。
- 连上 95 秒云端 CC 一声没有（落进了她断开着的会话，那里的云端 CC 不取会话），也换号重连。
- 桥把编号写进 `ctl\session-owner`，编号对得上的那份云端 CC 才取会话、才碰 `ctl` 里的文件。
- 换号后 5 分钟内又撞上：认定主机每人只给一个会话，回到让开 / 停住等人点，记在连接里。
- 改了老规矩：被别的电脑上的人挤下线，以前停住等人点；现在先换号另开一次，不抢他的。
- 代码审查（medium，两遍）：重要问题 4 处，都已修并补用例——断线很久后自己重连也要重新看落没落错；认定共用后马上按「谁在谁取」重连一次；
  归属文件一时读不到不当成谁都能取；旧会话里那份 CC 投来被拒的请求不算云端有动静。

### 根治：CC 用 RemoteApp 类型的会话（用户 12-26：任何时候不挤别人、不被挤、一直在线，云端不多占资源）
上面「换号另开」当晚真机证明不够：桌面类型的会话之间主机随时可能互相接管，带哪一串启动程序都挡不住（两个方向，重现 8 次以上，规律没弄清）。
它只留作兜底。
- 主机把 RemoteApp 类型的会话和桌面登录分开算：7 轮、两种先后、隔 20 秒到 10 分钟，没有一次碰到会计的桌面。
- 连接放在本机一个看不见的 Windows 桌面上，由小进程 `companion.exe --cloud-screen` 拿着（`cloud_link/screen.py`）。原因：RemoteApp
  会把会话里的窗口画到本机，服务商又会在每个会话里自动开 Express。
- 每次登录上由桥调 `ServerStartProgram` 在会话里打开启动文件夹的 `CC.lnk`。只设连接属性 `RemoteApplicationProgram`，主机在新会话里不会起它。
- 会话里没有窗口约 30 秒就被主机注销，所以云端 CC 留一个 1×1 的屏幕外窗口。会话里别的程序一律不结束：原先「关掉服务商自动开的 Express」那一步按会话号加名字认，分不出是不是有人在用，12-27 去掉（真机 9 轮每次都是关了 0 个）。
- 云端 CC 按会话里有没有 `rdpshell.exe` 认自己的会话：重连时计划任务拉起的那份没有环境变量，会占着单实例锁却以为自己在别人的会话里。
- 会计的会话里由启动文件夹拉起的那份看到 `.own-session` 就退出。CC 换到新会话后，旧会话里的那份看到 `.session-now` 换了、手上没有单、
  没人连着，就注销自己。计划任务在 RemoteApp 会话里删掉。
- 兜底：连上 95 秒没回音，先原样再连一次；还没有才退到带编号的桌面会话。CC 重启或人点连接时重新从 RemoteApp 试起。
- 代码审查（medium，一遍）：6 处，都已修并补用例。

#### 12-27 白天真机（试验包 1.12.76，来源是本分支头加「桥对本机实验栈走 http」的试验口子，不合入；云端只写测试账套，做完整本还原）
- 隔 9 小时 20 分的第一次登录：RemoteApp 类型连上，主机新建会话，不接进别人的。
- CC 的会话连着 3 分多钟后，会计类型（普通桌面）隔 10 小时以上第一次登录：她拿到新会话，CC 的会话没有断开事件。12-26 带启动程序的做法在同样条件下 4 次都被接进同一个会话。
- 用户本人用服务商的登录程序登录：接回会计那个会话，CC 的会话不动。
- 会计开着同一本账、停在赊购录入：空白新增时 CC 照写（采购、销售各一张，约 8 秒）；她录到一半没保存时 CC 的单排队（`ACCOUNT_BUSY_LOCKED`，约 45 秒重试一次），她保存后自己写成；她保存的单与 CC 的单各自完整，她的窗口没有弹框。新会话写的单与 12-26 旧会话类型写的同号单逐栏比（6 张表），除发票号标签与写入时刻外没有不同。
- 断网 3 分钟：按 5、15、30、60、60 秒重试，网络恢复后 53 秒连回原会话，断网时交的单写成一张。
- 注销 CC 的会话：按断线处理，60 秒后重连（上次连上不满 2 分钟，间隔没归零），拿到新会话，云端 CC 3 秒后自己起来并写成一张。
- 云端请桥换会话后 3 秒就绪；CC 的会话约 400 MB、里面没有 Express；会计会话里被启动项拉起的那份看到标记即退出；计划任务 0。
- 主机重启：用户 12-27 定不验（主机归服务商，无法重启；已用上面断网 3 分钟与注销会话两种代替验过）。
- 没测到：测试机重启；密码被拒；主机不许 RemoteApp 时的兜底。

### 整批审查云端 14 条（12-27 夜；第三批窗口对合并头做的审查里属云端线的 C1–C10、S4、S5、O1、O3）
逐条读代码核过，对照白天与当晚真机的会话诊断。这一版改 6 处，都先红后绿：
- **注销换下来的旧会话之前先认清（C1）**：原先只看「位子换了、没人连着、没单」就注销，不看会话里有没有别人的程序；读不到会话状态与「没人连着」
  同值。当晚真机 CC 的会话里就有 1 个服务商自动开的 Express。现在三样都成立才注销：这份自己在这个会话里接过桥（只凭会话里有 RemoteApp
  外壳不算，C2）；会话读得到确实是断开状态；读得到进程与窗口，且没有 Express / Excel / Word、没有别的程序开着窗口（判据同「移除」后注销前的
  那一套）。有一样认不清就留着，每 10 秒再看，她关掉以后才收；同一种情况日志只记一行，带程序名。
- **「移除」没删成不报成功（C3 / O1）**：云端没回执、回了失败时，不删本机连接、不断开，页面行下写「云端上的 CC 未移除，重新连接后再移除」，
  再点一次再请云端删。此刻没连着而云端装过的连接同样照实写。说过一次后再点仍没删成，才只删本机这边（主机永久失联时连接不能永远删不掉）。
  云端那边：不是装在我们目录里的那份收到「移除」，目录不删，它存的 Express 登录与设备密钥照删并退出。
- **CC 自己的后台画面子进程不算「会计在本机连着」（C5）**：从 RemoteApp 会话换到兜底那一下，旧子进程的连接还没断干净，原先会被当成会计的
  登录程序，接着走到「接走了会计」、认定共用。
- **换版本的小进程不做事时不再反复「升级」（C6）**：同一版本起过 2 次小进程、起来的还是旧版，这一版不再试、照常领单；发了更新的版本重新数。
- **只因为云端没回音认定的「共用」不再是一辈子的（C4）**：换了号 300 秒内又「没回音」「登录上就断」仍认定共用（每人只给一个会话的主机靠它
  收敛），但记成软的：CC 重启或人点连接时清掉、重新从 RemoteApp 会话试。真碰到过会计（被挤、接走了她）认定的照旧留着，删连接重绑才清。
  真是只给一个会话的主机，每次 CC 重启会重新认定一遍。
- **旧版本目录不再只增不减（C10）**：云端 CC 起来时只留在跑的、它前一版和比它新的；更旧的先改名再删，里面还有程序在跑的改不动就留着下次再看。

没改的：C2（会计也用 RemoteApp 登录的主机上会把她的会话认成 CC 的；这台主机会计的会话没有 RemoteApp 外壳，不触发；注销她这一步已被 C1 堵住，
其余要另一种会话特征、得真机取证）、C7（安装脚本的注销护栏没有 `ExpressI*` 那一条：刚登录 2 分钟内的会话才会注销，加了反而可能让服务商自动开 Express 的主机首装停在「需先注销」，
要先在真机上读到进程名）、C8、C9、S4、S5、O3（小毛病或窗口极窄，已列给主会话）。
代码审查（medium，一遍）：3 处，都已修并补用例（只有确实断开的状态才算没人连着；退了的后台画面子进程当场忘掉；CC 自己重连上后「未移除」那行收掉）。
没上真机：上面 6 处都只有本机用例；Windows 上读会话里的进程与窗口那两个函数只在打包机的 Windows 用例里跑到，云端真机要验的写给云端窗口。
合并头上再审一遍（12-28，medium，范围是整批审查之后加的 10 笔）：2 处，都先红后绿：
- 换号前那次是真碰到会计（被挤、接走了她）的，刚换过又「没回音」时记实的认定，不记软的：每人只给一个会话的主机正是这个次序（换了号
  落进她的会话、那里的云端 CC 不应答），原先只看后一次，CC 每次启动都会从 RemoteApp 会话再试、再挤她一回。两次都是没动静的照旧记软的。
- 旧版（1.12.49 及以前）写的连接没有「云端报到过没有」这一项，说不清装没装过；升级后 CC 不自动连它，人直接点「移除」时原先当成没装过、
  直接删本机连接。现在同「云端装过而没连着」：照实写未移除、先重新连接。只用在「移除」这一条路上，换会话、等回音仍只认报到过的。


### 12-28：D-161、D-162

- **D-161**：通道目录里的云端包清单没了，CC 就不再给云端送新版。现在云端那份 CC 报到过的连接，清单或包缺一样、大小对不上，起连接时照样备一次；没报到过的不联网。
- **D-162**：移除后 CC 自己的会话没注销，被服务商自动开的 Express 和系统的 `rdpinit` 挡住。现在移除与旧会话注销自己用同一份判据（`own_session`）；Express 只有在 CC 的隐藏会话里、会话起来 60 秒内开的、没开着账套表文件，三样都成立才不算有人在用，查不出按有人算。桥等移除回执由 20 秒放宽到 30 秒。
- 安装脚本：晚于 60 秒开的 `ExpressI*`、读不到开始时刻的，都算有人在用；「会话是刚登录的」那条没动。
- 证据：用例先红后绿；判据、脚本语法、进程时刻、谁开着表文件在 Windows 上单独跑过（测试机 2，临时目录）。云端真机没测到，随下一个试验包验。
