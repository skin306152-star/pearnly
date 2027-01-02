# CC 桌面版（Windows，Express）

装在客户做账的 Windows 电脑上：从 Pearnly 领取待录入的单据，直接写进 Express 账套（DBF），再回报结果。
2026-09-27 起源码在本仓（原 `pearnly-companion` 仓库 v1.1.77 搬入，停用旧仓库）。服务端那一侧在
`apps/pearnly_cowork/pearnly_cowork/companion/`，两边的约定由 `tests/test_companion_contract.py` 守住。

桌面通知走 Windows 应用通知（`src/companion/toast.py`，windows-toasts，锁屏时弹的也留在通知中心），发不出来时退回托盘气泡。

## 连接方式

- 网页「连接 Express」弹窗给出**配对码** `exp_<连接>_<密钥>@<租户域名>`，点「复制」整段粘进小助手。
  小助手把 `@` 后面当作服务器（`https://<租户域名>`），前半段当密钥（`pairing.split_pairing_code`）；不写死任何域名。
- 机器接口是新平台原生地址（`queue_client.py`）：`/api/method/pearnly_cowork.companion.heartbeat.report`、
  `…queue_api.lease`、`…queue_api.acknowledge`，`Authorization: Bearer exp_…`，回应取 `message` 那一层。
  站点 ERP 推送总闸 `pearnly_cowork_erp_push_enabled` 没开时服务端拒绝（403）。
- 按需请求（1.5.0 起，`request_worker.py`）：另一条守护线程每 15 秒问一次 `…request_api.next_request`，领到就做、
  分块交回 `…request_api.complete_request`。现有种类：列 / 取已授权文件夹里的文件（`folder_fetch.py`，只认本机加过的
  根目录，挡 `..`、绝对路径与链接跳出，类型同对话附件、一份最多 30 MB）；只读读账套的一个月（`express_read.py`，只认
  推送同一组授权的账套，要读的表先复制到本机临时目录再读，不碰「等账套」，读完即删副本）。与推送线、看门狗无关。加一种请求的做法见 `request_worker.py` 文件头与服务端 `request_contracts.py`。
- 按账套读主档（心跳里的 `master_refresh`，`projection_refresh.collect_account`）：云端请读哪份就读哪份，可以不是本机
  当前选的账套（一台电脑管着很多家客户；1.3.0 起读完整目录，云端按需自动请读的门槛见服务端
  `connections/refresh.py` 的 `ANY_ACCOUNT_SET_MIN_VERSION`）。只读、不改所选账套，能读哪些与推送写入同一条规则；
  1.5.1 起读完的结果只在内存里留最近几份，也不推迟所选账套每 30 分钟的例行上报。
- 1.6.0（2026-10-15）：
  - 按需请求新增只读 `account_history`（`account_history.py`）：读一份账套近 12 个月进项单据的「供应商 → 常用科目」，
    不拿写者锁，结果属于「连接 + 账套」（服务端 `SHARED_KINDS`）；
  - 公司主档的单据文件夹（ADR-020）：对话页经桥 `pick_folder` 弹 Windows 原生选择框（不接收网页给的路径、核对已配对站点、
    拒绝整盘 / 系统目录），根目录记来源 `origin=company`，一小时没人用（服务端 `roots_in_use`）才自动收回，旧授权不收；
    新加根目录后 `roots_only` 快速同步；根目录上限跟服务端 `max_roots`（200，旧服务端按 20）；
  - 自动更新被 Windows 应用控制 / 智能应用控制拦下时识别（`update_block.py`），托盘与设置里给「下载新版」，心跳上报，
    同一版本不反复重试。
- 1.7.0（多台电脑，ADR-021 第 5 批；**服务端第 1–4、6 批上线后才发**，旧服务端上照旧能用）：
  - 设备密钥（`device_link.py`）：第一次运行生成 32 字节随机数，和配对密钥一起用当前 Windows 用户的 DPAPI 加密存在
    `companion.json` 的 `device` 里，同一份密文另存 `HKCU\Software\Pearnly\CC Desktop`（`device_key_backup.py`：降级再升级时恢复；
    解不开或系统标识 `MachineGuid` 不是这台的才换新的）；对话页经桥（`state().device`）拿到它，每次打开带它登记（对话页一侧在第 6 批）；
  - 认电脑：每个成员（Express 与 MR.ERP 只读成员）启动后各发一次 `device_api.hello`（设备密钥、电脑名、`host_names`），
    之后变了再发、没变也每 12 小时再发；回 `superseded` / `claimed_elsewhere` 的密钥本机停用、等对话页重新登记（沿用原密钥重配不解除）；「断开连接」先 `device_api.leave`
    吊销本机这把再删成员。两条方法回 401 / 403 / 404 一律当旧服务端，**从不当成配对失效**；
  - 去掉 1.4.2 起的「常驻模式」（ADR-021 第 56 条，用户 10-16）：CC 桌面版默认就在后台运行（关窗口进托盘、开机自启），
    不再开机锁屏、不再替别人接活；询问框只看服务端的 `attended`。防睡眠那一半照 Claude 桌面版改成设置「此电脑 → 系统」里的两个开关
    （第 58 条，`keep_awake.py`）：「CC 开着时保持电脑唤醒」（默认开）——至少一个成员连着（没暂停、密钥有效）就不让系统空闲睡眠，
    没有成员、退出 CC、关掉开关马上放开；「用电池时也保持」（10-18 起默认关，D8）——关着时一换成电池就放开、插上电按插电的设置再拿起
    （订阅系统的插电 / 电池切换通知，另每 15 秒查一次电源兜底）；1.7.0 测试包留下的、没有「用户改过」标记的旧值按没设过取默认。
    用的是验证过的 `SetThreadExecutionState`（专用线程）：一般电脑只保持系统、屏幕照常关；现代待机的电脑另保持屏幕（只保持系统一关屏就待机，
    10-12 测试机实测）。不改电源计划，合盖、按电源键照样睡。旧配置里的 `always_on` 读时迁成 `keep_awake`、写回时丢掉；
  - 心跳与配对上报的每行账套加 `uid`（目录的卷序列号 + 64 位文件号，`GetFileInformationByHandle`，只用 `FILE_READ_ATTRIBUTES`
    打开，不用 `FileIdInfo`）与 `share`（映射盘经 `WNetGetConnectionW`，本机共享经 `LanmanServer\Shares` 换成
    `\\本机名\共享名\…`），见 `device_facts.py`；`host_names` 只报有默认网关的网卡地址（不报 WSL / Hyper-V / VPN）；
    文件夹规则的网络路径用同一套换算（以前只认持久映射）；
  - 领取请求每次带 `index_pending`（主档索引还没重建的账套文件号）；任务的 `attended=false`（替别人写）不弹询问框；
    有人值守时探的是**这张单的**账套，被占用先按「等账套」放掉租约再弹框（这台写过的单不探、不放回；「终止」按单号记）；写前用本机文件号核 `account_uid`，对不上或这台
    找不到这份账套 → 按「等账套」回报 `[ERR_ACCOUNT_UID_MISMATCH]`（单子交给别的电脑），并整套重扫一次账套；
  - 没有 Express 的电脑也能加入事务所的 Express 池（当只读文件夹的成员，永远领不到写账），之后找到 Express 用原密钥按 Express
    重新配对。
  - 轻量化（10-18，用户：老办公机也要能正常用）：托盘进程**不加载网页内核**；CC 窗口在自己的进程里（`companion.exe --window`，
    `window_main.py`），打开窗口时由托盘拉起、关窗口就退出（正在回复时等回复完再退），窗口没开时没有 QtWebEngineProcess。
    两边经本用户的本地管道说话（`window_link.py`：一次性口令、一行一条 JSON），对话页的桥照旧在托盘应答（`tomo_bridge.py`）；
    日志：窗口进程写 `logs/window.log`。窗口开着却没人看得见（锁屏、屏幕关了、被别的窗口完全挡住 3 秒；最小化 Qt 自己处理）时
    对话页停画（`visibility_watch.py`），window.log 与 companion.log 各记一行「页面已暂停 / 已恢复」。
  - 只有真机能验的：真的 DPAPI、`GetFileInformationByHandle` / `WNetGetConnectionW` / 共享表 / 网卡表在 NAS 与服务器共享上的结果、
    两台电脑同一份账套的分派与写前核对，见 `docs/work/2026-10-15-multi-desktop-build.md` 第 7 批。
- 1.8.0（数字会计员第 3 期，`docs/work/2026-10-16-da-phase3-design.md`；**与服务端同批发**，服务端在它之前上线时所有自动推只出提议）：
  - 写完顺手核对（`write_verify.py`，第 6 条）：进项 / 销项写完、原有读回通过之后，拿实际要写的载荷比本次写入行的对方码、各行
    科目、日期、单别、参考号、税记录的税号与分店，另读实际挂到的对方档（APMAS / ARMAS）的税号与分店；POS 转账凭证另比日期。
    只报不回滚，回执 `meta.verify {state: ok|mismatch, fields, party}`，随 `task_journal` 存下，重发时照样带回；
  - `account_history` 结果版本 2：汇总排除 Pearnly 写的单（APTRN `USERID` / GLJNL `CREBY` = `PEARNLY`），CC 自己推的单
    不再攒成「已定」。
- 1.9.0（数字会计员第 3 期，用户 10-17；**先部署收 v3 的服务端再发**。服务端本分支收 v1–v3；线上服务端（main）只收 v1，
  会把 v3 的结果当不合规记失败：存着的旧汇总照用到过期，电脑每小时重读一次，入账方式没有历史）：
  - `account_history` 结果版本 3：每家供应商另交 `posting`（近 12 个月、会计亲手录的单里走库存 / 记费用各几张、最后一张的单据
    日期）：STCRD 按 DOCNUM 挂单（PEOPLE 有值须是这家供应商），有一行库存品（STMAS `STKTYP=0`）或有库存影响的记走库存。
  - `posting` 真可选：科目那几张表照旧复制读完，STMAS / STCRD 另外复制、另外读，用整件请求（租约 900 秒）减去留给交回的 120 秒
    剩下的时间（复制也算在内）。这两张表缺、被占、复制失败、读坏、有坏行、主档为空、时间不够，都只是整份不交 `posting`
    （`diagnostics.posting` 记原因，`posting_copy_seconds` / `stcrd_seconds` 记耗时），科目部分照常交回。
    服务端拿它给按公司选入账方式的商品单定档（与这家供应商的历史一致 A、相反交人、没有照旧 B）。
- 1.9.1（`docs/work/2026-10-19-cc-desktop-191.md`；**先部署服务端再发**，服务端不按版本号判这三项，旧版照旧能用）：
  - 托盘提醒按公司打开（旧交接 T3）：文件夹同步的提醒带 `view`（两端 `NOTICE_FIELDS`），属于某家公司、没挂对话的提醒点开那家
    公司的主档页 `/assistant?company=<编号>`（对话页开着时经 `window.tomo.open` 交深链接）；`pending` 开待处理；旧服务端不带照旧。
  - 401 不再当旧服务端：认电脑、文件夹、按需请求回 401 是这把密钥被吊销 / 电脑被移除 / 重新连接前的旧密钥，认电脑五分钟后再试、
    不停用成员；MR.ERP 只读成员的文件夹同步回 401 时托盘显示「连接已失效，请在设置中重新连接」（同心跳）；只有 403 / 404 当旧服务端。
  - 录入标记（第 3 期 E3）：账套目录每行另报 `entry_mark`（`GLJNL.DBF` 表头的最后更新日期 / 记录数，只读前 8 个字节），按 GLJNL 的
    大小与修改时间存在本机索引，没变就只 stat；跟着现有整套重扫走，不加常驻读取。服务端按它判两份同期账套时要不要重问。
  - 账套清单与「重新查找」（D10 第 5 步，`docs/work/2026-10-15-multi-desktop-build.md`「D10 第 5 步缺陷与修复」）：登记表里还有、
    目录已经不在的账套不再上报（ISINFO / ISPRD 都 stat 不到时才多看一眼目录）；「重新查找」之后账套清单整套重扫，之前扫的结果
    不再交出（`master_refresh.rescan_soon`）；原来授权、这次暂时访问不到的数据根（夜里关着的服务器、没连上的网络盘）保留授权，
    所在盘 / 共享访问得到、文件夹却不在才去掉，主根在其中的成员账套不换；断开最后一个成员后数据根留在内存里，下次连接照旧授权。
- 1.9.2（CC 教程录制问题清单，`docs/work/2026-10-20-cc-installer-fixes.md`、`docs/work/2026-10-20-cc-desktop-runtime-fixes.md`；
  **服务端 840b3be6 已先上线**，对话页设置里改连的状态行在服务端镜像里）：
  - 一键安装：不出向导页，只有居中 CC 图标 + 进度条 + 取消的小窗口，不显示文件路径，装完打开 CC；跟系统语言（泰 / 简中 / 英）；
    安装目录改为 `Programs\CC`（AppId 不变），从旧目录 `Pearnly Companion` 升级时开机自启、固定的快捷方式、卸载项改指新位置并删旧目录；
    卸载先关 CC，删掉指向本程序或已不存在程序的开机自启项、空的 `%LOCALAPPDATA%\Pearnly`（`%APPDATA%\Pearnly` 配置日志保留）。
  - MSIX 商店包（未签名，待商店账号）：以包身份运行时更新交给商店、自启用系统启动任务。
  - 打开窗口先铺对话页底色（不再白屏）；改连另一租户时新连接配对成功后才吊销旧密钥、删旧成员，配对健康检查超时 / 断线 / 502–504 重试 3 次，
    带整份账套名单的心跳读超时 60 秒；询问框等人回答期间照常盖存活时标（看门狗不再误判卡死）。
- 1.12.0（ERP 按 CC 所选的 Express 自动建公司与同步，`pearnly/erp-express-sync-background`，
  `docs/work/2026-10-23-erp-express-auto-companies.md`；**未发布**，要等服务端认 `express_marks` 与 `PERIOD_LOCKED` 的那一侧上线后再发）：
  - ERP 成员自己记「归这个 ERP 的 Express 数据根」（`profile_store.ProfileRecord.erp_roots`，设置页在 ERP 站点打开时每个数据根
    一个开关，默认全关）：心跳只报这些根里的账套，选了哪些报哪些（`worker.erp_scope`；10-24 用户定，不再带同税号在没选的根里的账套）。也能勾年度文件夹的
    上一级位置（`express_machine.erp_places`，如 `C:\PearnlyExpress`、`S:\`）：位置下面以后新建的年度文件夹（心跳 `discover=True`
    自动找进来）一并报；
    Cowork 成员照旧整份报。
  - 按需请求新增只读 `express_marks`：现用账套主档几张表（ARMAS、APMAS、STMAS、ISTAB、STLOC、ISINFO）的大小与修改时间算出的
    变化标记（不读内容），ERP 每 10 分钟看一次、变了才整套读；`express_masters` 结果另带 `mark`，`settings` 另带地址、电话。
  - 带 `respect_period_lock` 的载荷（只有 ERP 的单）写进 Express 已关账的会计期（ISPRD `LOCK{期}{槽}` = 'Y'）：整单不写、
    回 `PERIOD_LOCKED`（转人工，ERP 单据上显示原因）；Cowork 的推送不带这个标记，照旧。
- 1.11.0（ERP 直连 CC 桌面版，ADR-025，`pearnly/erp-cc-direct-26da5a`；**已发布**（10-23 随服务端 3205521e））：
  - 每个成员记自己的站点与通道（`profile_store.ProfileRecord.backend_url` / `channel`，旧文件读的时候站点取全局那一个）：同一台
    电脑可以同时连一个 Cowork 站点和一个 ERP 站点；同一种通道换站点仍要用户点「改连」（`desktop_settings.pair`）。
  - 通道按密钥前缀认（`channel.py`）：`exp_` 是 Cowork（原来那一套路径），`pcc_` 是共用机器通道（`pearnly_core.cc_desktop.machine.*`，
    ERP 站点的对话页登记这台电脑后交来）；请求体与回复两边相同，只换路径。文件夹自动录入、认电脑只给 Cowork 成员。
  - 写一份账套期间锁住账套目录里的 `PEARNLY.LCK`（`account_write_lock.py`）：Cowork 与 ERP 两个站点同时派单写同一份账套时，
    另一台电脑锁不到就按「等账套」回报（`ACCOUNT_WRITER_BUSY`，不算失败），过一会儿再写。
  - `express_masters` 结果版本 2：另带 `facts`（科目表、6 个默认科目、能选的存货科目组），ERP 据此准备写账载荷。
- 1.10.0（ERP 当手机前台、Express 当账本，`pearnly/erp-express-cc`；**未发布**，要等服务端认 `express_masters` 的 Select 选项、
  `ERR_LOCATION` 词条与盖载荷 4 的那一侧上线后再发）：
  - 按需请求新增只读 `express_masters`（`express_masters.py`）：一份账套的整套主档（ISINFO 设置、ARMAS、APMAS、STMAS、
    ISTAB 单位 / 仓库 / 部门）与各仓结存 STLOC，参数只有 `account_set` / `account_root`，结果属于「连接 + 账套」
    （服务端 `SHARED_KINDS`），服务端按 `KIND_MIN_COMPANION` 只交给 1.10.0 起的电脑；
  - 载荷 4（`stock_location.py`）：明细行 / 表头带 `loccod` 的单，库存行写进那个仓并照 Express 的记法维护 STLOC（LOCBAL、
    QTY / VAL 期桶、最后进货 / 销货 / 变动日），仓库码不在 ISTAB 21 里整单不写、回 `ERR_LOCATION`；不带 `loccod` 的单逐字节同 1.9.2。
- 1.12.14（2026-11-05 正式发布，记录 `docs/work/2026-11-04-release-56c1807e.md`；服务端 11-04 已先部署；
  CC 通用疑难处理 (c)，`docs/work/2026-11-03-cc-general-troubleshooting-评估.md` 第 10 节；旧服务端没有 `operator_ai`，新版照样能用，认不出的画面照旧转人工）：
  - 托盘打开回上次的对话页（上次页面与当时的入口一起记，入口相同就回）；
  - 同站点的新窗口在 CC 子窗口里开（同一份登录），别的站点、公开页与外部网址照旧交系统浏览器；
  - 代录认不出的画面交 AI 接手（Haiku 5.5 → Opus 5.5），模型调用经成员通道的 `operator_ai`（密钥只在服务端，每批费用上限 3 美元）；
  - 转人工的单在作废前留一张当时的截图（本机证据目录），路径放在任务说明最前面。
  - 已知（1.12.15 修，`docs/work/2026-11-05-cc-operator-menu-fallback-评估.md`）：开录前开单据窗口时菜单对不上（定制菜单里那一项是子菜单）
    直接退出，不进 AI 接手、不留截图，本机批次停在 running。
- 1.12.15（2026-11-06 正式发布，main 08f32a3b1；代录遇到定制菜单不退出，`docs/work/2026-11-05-cc-operator-menu-fallback-评估.md`；旧服务端上照样能用）：
  - 菜单按编号找不到再按文字找（`express_operator/menu.py`，前台 / 后台做法共用）；落到子菜单时只有一个可用命令就用它；
  - 子菜单里有几个命令：按载荷 `operator.form_choice`（站点记住的菜单文字）或 `operator.pay_route`（`cash` / `transfer`）选，
    定不下来只停这一张，原因 `menu_choice`，结果 `meta.menu_options` 带候选、`meta.doc_type` 带单种（不调 AI）；
  - 菜单文字对不上交 AI 接手，AI 用 `express_menu` 工具读菜单、按文字打开；开对了把路径记进本机 `probe.json`，同一本账套下次不再调 AI；
  - 开 Express、探路和宿主里的任何意外都收尾成「认不出的画面」：单据等人、批次停止并落盘、Express 正常退出，留截图。
  - 转人工回执的说明（detail）以 AI 接手的结论原文开头（`ai: <结论> · <步骤>: <固定流程问题>`），最多 2000 字，不再以截图路径开头；
    截图本机路径改放结果 `meta.evidence`（旧服务端对说明长度有上限的自行截断，不影响 CC）。
  - 后台做法（`bg_desk`）的电脑上，AI 接手的系统提示写明只能用键盘、`express_menu` 和看画面，电脑工具集里鼠标类成员整组关掉
    （`configs` 的 `enabled: false`，`helper.MOUSE_MEMBERS`），模型不再出鼠标调用；前台做法不变。
    站点卡片显示完整结论要服务端同批（`feed.reason_detail`、回执原因整段存）；旧服务端只显示原因。
  - 加 / 删 Express 位置、「重新查找」之后账套清单一扫完（完整快照）就马上整份上报，不等下一拍（`worker._snapshot_waiting`、
    `master_refresh.complete_after`，最少隔 5 秒）：网页「添加公司」几秒内就有新位置的账套。
  - 去掉位置后成员的所选账套不在新位置里时**不再自动换成新位置里第一本账套**（11-06 测试机被换成了 S 盘一本真实客户的账）：所选
    原样留着，主根取新位置第一个，等人在网页里选（`express_machine.apply_roots`）。
- 1.12.16（未发布；采购 / 销售同一张单里库存行与非库存行一起写，`docs/work/2026-11-07-cc-mixed-lines-native-evidence.md`；
  **先部署服务端再发**：服务端遇混行单盖载荷 19、只派给报过 19 的电脑，旧版照旧整单拒收混行单）：
  - 载荷 19：明细照载荷顺序分段写，STCRD 行号是整张单的行号，只有库存行动库存与成本；进货重分类贷库存行所在的采购科目；
    销货几段库存行的成本分录合成一对；读回只放行库存行动库存；
  - 照 Express 原生（S 盘 95 本取证）：进货库存行 XSALVAL 写 0；销货非库存行 XUNITPR / XTRNVAL 写 0（售价在 XSALVAL）。
- 1.12.17（未发布；一台电脑同时连事务所 Cowork 和客户 ERP 时的账套隔离，`docs/work/2026-11-07-cc-shared-computer-isolation-评估.md`；
  **先发 CC 再部署服务端**：服务端把 ERP 自动建公司的门槛 `SCOPED_FROM` 提到 1.12.17，先上服务端会让还没升级的电脑暂停自动建公司）：
  - 每个「Express 位置」记给哪几种成员读（全局设置 `place_channels`，`express_places.py` 文件头）：有 Cowork 成员的电脑默认只给
    Cowork（升级时已有的位置、之后新加的都一样），ERP 要在设置里勾；只连 ERP 的电脑两种都给，界面不变；
  - 心跳只扫、只报勾给这个成员的位置（`worker.member_places`），一个都没勾就什么都不报；所选账套不在范围里时不报它的名字与目录；
    找新年度只在勾给它的位置下找；年度文件夹、授权数据根照旧整台电脑一份；
  - 设置「此电脑 → 连接」：同时有两种 Express 成员时位置行尾的「×」换成「···」（Cowork / ERP 两个勾 + 移除），路径下面写给谁读；
    某种成员仅剩的那个位置勾不掉。桥加功能标记 `place_channels` 与同名动作。
  - 总结存与对方余额照 Express 原生（`docs/work/2026-11-07-cc-stock-balance-native-评估.md`；载荷不变）：动库存的单一律按增减改
    `STMAS.TOTBAL / TOTVAL`（以前盖成「批次链 MREMBAL ± 本单」，两者不等的品被写错），`UNITPR` 随之重算；判有货、均价、全仓负库存核对、
    上报结存都读总结存；赊购加 `APMAS.BALANCE` 并记 `LASRCV`、赊销加 `ARMAS.BALANCE`，现购 / 现销不动（`stock_sale.move_stmas`、
    `master_create.move_party_balance`）。
  - 直写的录入人记这台电脑授权的 Express 账户名（`docs/work/2026-11-07-cc-direct-writer-userid-评估.md`，`writer_id`）：单头 USERID 与新建主档
    建档人记它（大写、≤ 8 个字符、在账套的 SCUSER 用户表里，否则仍记 PEARNLY）；凭证头 `GLJNL.CREBY` 仍记 PEARNLY 当机器标记，认自己写的单
    改看它；回执 meta 带 `writer`，桥 `operator_state` 多回 `login_user`（代录开始卡片显示授权的账号）。
- 1.12.18（未发布）：
  - 心跳目录多报仓库表 `warehouses`（`catalog_probe.probe_warehouses`，`docs/work/2026-11-07-cowork-express-warehouse-评估.md`）：代码表
    ISTAB 21 的全部仓 + 主仓 `ISINFO.MAINLOC`，主仓与本账 STCRD 动库存的进货 / 销货行（POSOPR 0 / 9）用过的仓标 `"1"`（与记账指纹同一遍扫）；Cowork 只在在用的仓有两个
    以上时让人选仓。写入不变（载荷 4 的行 `loccod` 早就会写）；旧服务端忽略这个键。服务端先部署也无妨（没报仓库表时什么都不变）。
  - 进货单库存行的分录照 Express 原生直接记物料科目组的科目（`docs/work/2026-11-07-cc-purchase-gl-native-评估.md`；载荷不变）：永续盘存借
    `ISACC.ACCNUM01`、定期盘存借 `ACCNUM02`，同科目一条、SEQIT 0，不再追加「借存货 / 贷购货」重分类（SEQIT 7 / 8）；定期账套的购货不再全记进
    账套默认 ACCNUM18（`purchase_lines.stock_journal`）。科目组的科目在科目表里但不能记账 → 记账套默认（永续 ACCNUM04、定期 ACCNUM18；
    11-08 用 614 本真账副本核过：不能记账的那组原生 296 张里 259 张记账套默认）；**不在科目表里 → 整单不写**，回 `ITEM_GROUP_ACCOUNT_MISSING`
    （要人处理，原文写明科目组与科目；11-08 TEST 原生实录：Express 报 1155 整张拒存）。
  - 销货单的收入照 Express 原生按物料科目组记（`docs/work/2026-11-07-cc-sales-revenue-native-评估.md`；载荷不变）：每行物料科目组的收入科目
    `ISACC.ACCNUM03` 能记账、不是费用类 → 这一行记它（同科目一条、SEQIT 5），没配 / 不能记账 / 费用类照载荷（`dbf_sales.revenue_journal`）；
    回执 `meta.revenue` 带实际记的收入，服务端读回按它比分录。**先部署服务端再发**（旧服务端滤掉 `revenue`，读回会把照科目组记的收入报成改过）。
- 1.12.19（2026-11-09 正式发布，main 45701eabd；`docs/work/2026-11-08-cc-blank-window-old-pc.md`）：
  - 老电脑上 CC 窗口一整片空白、登录页不出来（11-08 办公室一台老 Acer 一体机）：网页内核用显卡画不出页面时自动改用软件绘制（`render_safety.py`）。
    自己的页面加载成功、窗口看得见、页面里已经有字，加载完成后 3 / 6 / 10 秒截图都是一整片同一种颜色，就记下「软件绘制」档
    （`%APPDATA%\Pearnly\tomo\render.json`，之后照它；CC 升了 1.x 版或记下满 30 天回到显卡重新试一次，还画不出来再换回；网页内核 `--disable-gpu --disable-gpu-compositing`，Qt 合成用 D3D11 WARP），
    请托盘等旧窗口进程退出后重开窗口（管道新消息 `restart`）；已是软件绘制还画不出来只记日志不再重开。窗口进程的 Qt / 网页内核消息
    （含 `qt.webenginecontext` 启动信息：显卡、绘制方式）写进 `logs/window.log`，页面控制台不写，同一句只写一次。没有新文案。
  - 冷启动时网页区域显示 CC 图标 + 系统原生的进度条（`gui_tomo._Loading`，不写字），第一次加载结束（成功或失败）就收起；
    老电脑（Bay Trail 奔腾 / 赛扬 + 机械硬盘）冷启动网页内核要几十秒，原来这段时间只露出页面底色、看着像整片空白。
  - 取任务回 401（这把密钥服务端不认）按连续次数退避：3 秒起每次翻倍、最多 10 分钟一次，成功一次回到正常节奏；退避期间这个成员整轮跳过
    （心跳、认电脑也不发），托盘照旧显示「连接已失效，请在设置中重新连接」；取任务的 401 也记进 `device_link.REJECTIONS`（同心跳，满 60 秒标成
    密钥不能再用、等对话页重新登记）。网络断、5xx 不按这个退避。原来 401 也每 3 秒领一次（11-08 erpcowork 日志，`docs/work/2026-11-08-cc-blank-window-old-pc.md`）。

- 1.12.20（2026-11-11 正式发布，main 6275e4999；服务端同晚先部署、再发 CC）：
  - 授权文件夹取文件上限 30MB → 40MB，同对话附件（`request_contract.MAX_BYTES["folder_fetch"]`，`docs/work/2026-11-10-upload-size-limits.md`）；
    服务端每次请求自带 `max_bytes`，旧版照旧 30MB 停、报 `too_large`。
  - 收款单 RE（载荷 20，`direction = receipt`，`dbf_receipt`；`docs/work/2026-11-11-collection-receipt-assessment.md`）：照 Express 原生写 ISRUN RE 号、
    ARTRN 单头、每张发票一行 ARRCPIT、每种非现金收款方式一行 ARRCPCQ；按需读未收发票 `express_ar_open`。旧版不认这个方向，服务端只派给报过 20 的电脑。
  - 按需核账本 `express_doc_check`：给出我们写过的单号，只读 APTRN / ARTRN 单头，回在、已作废或已删、读不到。
  - 日志统一走 `logger.get_logger`（原来 `profile_store` 等 6 个模块的日志写不进 `companion.log`，含位置改勾那一行）。
  - 盘盈用人在调整单上改的单价，不再用批次成本。
  - MR.ERP：被踢报 `account_in_use`、账套不在报 `account_set_unavailable`；MR.ERP 网页代录（ADR-026 第 2 步）随包，默认关，站点探路后再开。
- 1.12.21（2026-11-13 发布；三批合一个版本：Express 开着不动账套 `docs/work/2026-11-12-express-open-no-touch.md`、引导录入载荷 21 与写入缺陷、
  科目余额标待重算 `docs/work/2026-11-12-cc-desktop-payload-21.md`；**先部署服务端再发**，旧服务端上照样能用）：
  - Express 开着这本账套时，所有直写（采购、销售、收款、退货、库存单、调拨、作废）写前先探、占用就按「等账套」回报，账套一个字节不动：
    不备份、不写、不重建索引、不回滚。以前没人在电脑前的单（定时任务、自动推、录入人没在这台电脑登录过 CC）不探，到重建索引拿不到
    独占才发现，再用写前备份整表覆盖回去，这期间 Express 里刚存的单会被抹掉。
    探的是本次要写的每张表（DBF 与 CDX 各独占试开一次），不只 ISRUN：Express 的科目表窗口不开 ISRUN、却开着行说明表（正版 18 种窗口实测）。
    不再弹「账套正被占用」询问框：以前有人值守的单（LINE 收款也算）弹框后取任务线程一直等人点，心跳和领单全停，同账套的其他电脑接着卡
    （11-13 两台测试机实测）；现在一律按「等账套」回报、Express 关了自动写，放弃改在网页 / LINE 上撤回。
  - 服务端同批：这种等待的原因留在记录上、这本账套歇 30 秒再派（对旧版同样生效）；旧版在升级前每 30 秒仍会「备份 → 写 → 回滚」一轮，
    发版后要回读各电脑的 CC 版本，没升级的列出来。
  - 写完分录把科目余额表 GLBAL 对应格标「待重算」（照 Express 原生：每行分录的科目 + 部门那一行，CALSTA 里这一期那一位 1 → 0，别的字节不动；
    本年度第 k 期是第 k 位，下一年度第 k 期是第 12 + k 位）。以前不标，CC 写的金额进不了科目余额与试算表，要等有人跑整本重算。
    这一期还没算过（空格）照原生不碰；「科目 + 部门」那一行不存在时照原生追加一行（计算状态空格、金额 0），只有这种情形重建 GLBAL 的索引；
    两个年度都不在的日期不写，回执里列出来（`docs/work/2026-11-12-cc-desktop-payload-21.md`）。所有写分录的直写（采购、销售、退货、POS、
    库存单、作废、收款）都走这一步。
  - 引导录入载荷 21（同一份记录）：到期日、现销 / 现购收付款科目、单位码、新物料的科目组 / 分类 / 负库存选项、出库成本、新对方的类型与账期；
    引导模式下原来静默用默认值的情形整单不写、带候选回去出题；旧任务（载荷 ≤ 20）逐字节不变。
  - 对所有入口：新建库存品「允许负库存」留空跟账套、三个换算系数写 1；账套不许负库存或扣成负库存要批准时，卖随单新建的物料也按结存 0 核、
    不再写成负数；销售单带客户档上的销售员（单头与每一行明细）；没有供应商发票号的进货单照写（以前拒收）。
  - 代录：按下「保存」之后出现认不出的画面时先读账套——这张已存就回单号（不放弃、不作废）；核不出来交给人、Express 上的东西不碰，
    再交来时先读账套判断存没存，不从头重录（以前会把已存的单当成没录成，重试录出第二张）。
  - 代录单可以带建新物料的四个行键（单位码、科目组、分类、允许负库存），开工前建档照这一行的值建（以前取账套众数）；值不在账套里整单交人。
  - 服务品销项税口径：客户档读回带这家赊销单的口径（`srv`）；销货单带 `srv_vattyp = 2` 且有服务品时照原生收付实现记（税贷未到期销项税
    ISINFO.ACCNUM27、开单不写销项税记录、VATDAT 空），不带时与以前一样。
  - 收款（`docs/work/2026-11-12-collection-on-ledger.md`）：读收款方式时每种另带 `account_class`（银行存款 / 现金组 / 现金 / 其他），只按这本账套自己的科目表结构判（GLACC 上级、BKMAS、ISINFO 现金科目），服务端按它判哪些算转账；判不出结构不带这一栏，旧版 CC 不带时服务端照旧按名称判。
- 1.12.22（未发布；代录半截单与本批四项，`docs/work/2026-11-14-cc-operator-half-doc.md`、`docs/work/2026-11-15-cc-desktop-1122-server.md`；
  **先部署服务端再发**，旧服务端上照样能用）：
  - 代录半截单：保存途中出现认不出的框不再切半，Express 留给人、读账本判完整 / 半截 / 没有，半截报 `partial_saved`（单号 + 缺什么）；
    人在 Express 点完后用同一张收据补报已写；重试先读账本、不重录；框答完关掉为人留着的 Express；销货单头 YOUREF 为空也认得出半截单。
  - 位置可只选年度内的部分账套，只报勾选的；挂出屏幕的 Express 窗口挪回工作区（固定大小的登录窗按原尺寸）。
  - 代录赊购服务进项税按开始前选的口径回答（`srv_vattyp` 2 = 收付实现）。直写赊购同口径 2 时单头 `VATDAT` 照原生留空
    （以前填单据日期；70EXP\test 代录 RR0000031 与销货直写都是空）。
  - 主档上报客户 / 供应商另带 `prename`（PRENAM）：服务端显示「前缀 + 核心名」，按编码认档不变；旧服务端不看这一栏。
  - 未收发票读回（`express_ar_open`）可带 `docnums`：另报这几张的状态（未收清 / 已收清 / 作废），没有的单号不列，服务端据此分清
    「已收清」与「账套里没有」；服务端只把带它的请求派给这一版起的电脑。
  - 领单回复带 `requests_waiting` 时马上去领按需请求（以前空闲时最多等 15 秒）；领单本来 3 秒一次，不多发请求、空闲耗用不变。
- 1.12.24（未发布；`docs/work/2026-11-23-cc-desktop-1124.md`；**先部署服务端再发**）：
  - 账本变化即时同步：按心跳回复的 `watch_books` 盯账套目录（Windows 目录变更通知），每本静 3 秒后随下一拍心跳报 `ledger_changes`；
    断开 / 溢出报「*」并按 5 / 30 / 120 秒重挂；日志 `[ledger-watch]` 记盯上 / 不再盯 / 已报。
  - 存货科目组只有一份判据（上报 `fit` 与写账建档同一个 `assert_usable_group`），人选 / 记住的不合格组报 `STOCK_ACC_GROUP_UNFIT` 由服务端重问；
    本机默认部门不在部门表当没设；记住的子菜单不在候选回服务端出题。
  - 「连接 MR.ERP」弹窗直接输用户名密码一步连上（桥能力 `mrerp_login_inline`）；托盘要人输账号密码的原生小窗经 CC 窗口进程弹在前面。
  - 进货 / 销货库存减少行照 Express 原生（K1）。
  - 销货单号照财务做法（K2）：票号前两位是该单别某本两位前缀的销货簿 → 单号 = 票号、用那本簿；否则从默认簿按原生往下编号，
    票号留在 ARTRN.YOUREF / ISVAT.REFNUM，Express 重算当天不再报 Message 43。
- 1.12.25（11-26 发布；服务端 71c46b036 已于 11-26 部署，按 `git log d8510e61a..71c46b036 -- companion/` 逐条核）：
  - 空闲轮询降量第一步（`docs/work/2026-11-24-cc-desktop-poll-traffic-评估.md`）：
    - 所有出站客户端共用一份连接池设置 `http_tls.limits()`：空闲连接留 60 秒（httpx 默认 5 秒），按需请求、文件夹同步不再每次重新握手；更新下载不变。
    - 文件夹同步每条连接一直用同一个客户端，两轮之间 60 → 55 秒（比连接保留时间短，下一轮复用）。
    - 按需请求空闲时 15 → 30 秒问一次（有新请求靠领单回复的 `requests_waiting` 马上叫醒）；写账线在做单时（叫醒到不了）仍 15 秒；
      问失败了按退避时刻重问、不等满一次空闲，始终在服务端 90 秒在场窗口内（Cowork 据此判电脑在不在、续代录单租约）。
    - 连不上服务器 / 5xx 时领单从 3 秒起翻倍退避、最多 30 秒一次、上下浮动两成，连上一次就回到 3 秒（原来断网期间也每 3 秒新建连接）。
  - 无明细行的进货 / 销货单（直写与代录同一个函数）补一行按科目编码的服务行：以前只写单头，在 Express 里打开、点修改、不改就保存，
    金额、分录和税务记录会被清掉。这个编码已经是存货品的，交给人处理；已有的物料照原样用；新建的物料取账套里同科目物料的组和单位。
  - 代录在保存之前的每一种停下都走同一个出口，先在 Express 里取消这张单：暂停中点停止、AI 额度用完、工具出错、未捕获的错误，
    以前会在单据还在编辑时关掉 Express，留下金额为零的半张单。Express 只在 `Runner._close` 里关；取消不了就让 Express 开着
    （`left_open`）。保存之后才用完 AI 额度的，报 `budget` 并停掉这一批。
  - MR.ERP 代录录单时出了未捕获的错误，也和其它出口一样收尾：保存之前退回列表、什么都不写；保存之后留着这张单，再录之前先核对。
  - 删掉补期初那条路：不再在销货前往库存卡里写 OB 期初行（Express 原生把期初记在物料主档上）。
    仍带 `opening_stock` 的销货载荷（旧服务端）整单按载荷无效拒收、账套不动，不悄悄丢掉。
  - 云端 Express 第一阶段代码（生产上入口收起，没打开就什么都不变）：
    - `--cloud` 模式：CC 跑在云端主机上，只有写账线、按需请求和代录宿主；
    - 文件隧道、一次性设备配对、桥接端的云端连接窗口和连接设置行；
    - 云端安装包 `CC-Cloud.zip` 随正式版一起构建，进 `latest.json` 的 `cloud` 字段。
  - 内部改动、行为不变：所有 HTTP 客户端统一经 `net.client` 建（契约测试钉住）。
- 1.12.23（未发布；`docs/work/2026-11-16-cc-stop-exits-h5.md`；1.12.22 发出后才合 main，**先部署服务端再发**）：
  - 代录认「同一本账套」多一层：字面、网络路径都对不上时，两边目录的文件号（卷序列号 + 文件号）都取得到且相同、最后一级文件夹名也相同
    才认（11-16 验收：登记成 `\\bookserver\d$\ACCOUNT\…`、Express 公司登记表在映射 `\\bookserver\ACCOUNT` 的 P: 下，停在选公司）；
    选公司行号、核状态栏、接管开着的 Express、「被别的批次留着」同一套。克隆盘（文件夹名不同）、复制的账套、取不到文件号的都不认。
  - 存货科目组上报全部组（合格的在前，带 `fit`）。写账建档对任何组（服务端定的、人在卡片上选的、记住的、按众数取的）都过同一份判据
    `stock_template.assert_usable_group`（存货科目过建档那关，且存货、销货成本两个科目都配了），与上报的 `fit` 是同一个函数；
    不合格报 `STOCK_ACC_GROUP_UNFIT`，服务端重问。11-16「人选的照写」开关（`GUARD_CHOSEN_GROUP`）由主会话 11-23 收回、已删：
    服务端 4b36c7caf 起只给合格的组，单一判据（1.12.24）。
  - 代录回执顶层同直写带 `party_code` / `line_codes`（实际用的对方码与逐行存货码，新建的、按名字认到的都报）；以前只在
    `meta.operator.masters` 里报新建的，服务端认到的现有档挂不上码（11-16 验收；服务端另在 `pearnly/operator-masters-link` 认 masters，旧版也能用）。
  - 凭证稽核栏照原生补齐（`dbf_schema.journal_stamp`，采购 RR / HP、销售 IV / HS、收款 RE、退货、库存单与收银付款方式凭证同一处）：
    单头 GLJNL 的 CREDAT / CHGDAT = 录入当天、USERID = 单头录入人（同 APTRN / ARTRN 的 USERID）；明细 GLJNLIT 的 CHGDAT = 当天、
    CHGTIM = HHMM（C(4)）。CREBY 仍是机器标记 PEARNLY（认 CC 写的凭证靠它）。只补表里有的栏，老账套缺栏不写。
    62 套离线回放（逐字段比新旧写法、只有这几栏变化）要在测试机上跑，**跑过才合**。
- 1.12.86（1.12.84 是测试包 17、18 的号，装过测试机；1.12.85 打过测试构建、没装过；内容是 1.12.83 全部加下面几条）：
  - 代录打字途中人关了单据窗口或换了公司，CC 的键不再落进别的窗口；换了公司的整批停下、不碰那个 Express（D-291）。停下的说明不再带内部内容（D-288）。
  - CC 中断后，人在留下的 Express 里改过再存好的单，不会再录第二张，交人核对；自己的半截单重开后认得、收掉接着录（D-284）。
  - 作废时等锁等满、过后才弹出来的确认框也会收掉；放弃单据时的作废一样等确认框、等别人的锁，没作废成的不再报已作废（D-294、D-310）。锁框上的按钮字 Express 不回时从本机读，框才真点得掉。
  - 直写落盘前再核一次算成本之后有没有别人给同一件货加了库存卡，有就不写、重新算（D-278）；写得久的单一直等到写完再核对，不再先有后无（D-281）。
  - 补录在旧单前面、几件都是热门货的单，后面的行整张单一次读齐（1.12.83 是逐件读）；整件重算的读预算改成同一段只许读一遍。
  - 远程控制的提示条在换缩放、换分辨率后重新量大小、放回正中（D-302）。
  - 安装包去掉用不到的 Qt 文件：158 MB 降到约 100 MB，装好 609 MB 降到约 331 MB；网页内核的语言包只留泰、简中、英、日（`packaging/slim.py`）。
  - 安装程序删旧文件之前先确认每个文件都换得掉；有文件被占着就停下，旧版原样留着、CC 重新打开，不再把 CC 装没（D-328，`packaging/installer.iss`）。
- 1.12.83（1.12.82 是测试包 14 的号；内容是 1.12.82 全部加下面一条，发布次序也照它）：
  - 用户在代录的 Express 里手工录到一半的单不再被关掉（D-283）：关窗口、退 Express、放弃收尾之前先看有没有在编辑中的单，不是代录自己开的就不碰。
    单头已落账的，代录停下请人先处理；只填了单头的，新窗口开在它上面。以前单头已落账的会被直接关掉，录完一行的还会存成真单。
  - 留下的 Express 正开着选物料的列表时，不再当成停在选公司（D-286）：两种列表的钮一样，以前会按取消直接退出，留下半截单。
  - 已经进账、只是读回对不上的单，录下一张之前不会被作废，留给人核对；自己的半截单上弹着框时，不再当成已经收好。
- 1.12.82（1.12.81 装过测试机，源码变了要换号；内容是 1.12.81 全部加下面一条，发布次序也照它；`docs/work/2026-12-29-void-puts-everything-back.md` 末节）：
  - 一张单连带改很多旧单时，每张表只打开一次，逐张旧凭证不再各问两次盘。网络盘上快很多，旁边有人用同一张表时也不会因此写不成；写进账的内容不变。
  - 代录到一半 CC 被结束、马上重开：这一批再来时先收掉上一个 CC 留下的 Express，再接着录、作废或重试（D-282）；以前它锁着那张半截单，每点一次都等满两分钟报有人占着。
    录过别的单之后，留下的也照样会收；没收干净的先等人，不另开一个。编辑中的是人自己的单时照旧不碰。从 1.12.49 升级时已经卡在这一步的，手动关掉那个 Express 一次。
- 1.12.81（1.12.80 是兜底版的号；内容是 1.12.80 全部加下面几条，发布次序也照它；`docs/work/2026-12-29-void-puts-everything-back.md`）：
  - 写一张单、作废一张单，提交之前把它动到的每件货照 Express「重算结存」（4 → 7 → 4）从年初整件算一遍，旧单的成本、批次、凭证并进同一笔（D-262、D-263、D-264、D-266、D-269）。
    只在年初加各行对不上结存、单据不在会计年度里、旧凭证被人删了时，照原来的写、回执提示。
  - 盘盈的单价照 Express 取最近进价，手填的不认；同一天同一仓盘两次，只留后一张的库存行；盘点一律按库存单位记。
  - 退货退的是上一年度账套的原单：取价法记 1（按均价），以前记成 2，Express 重算会冻住它的成本。
  - 读一件货几千行历史快很多（共用的按行号取行）。
- 1.12.80（1.12.50–1.12.79 被测试包用掉，跳过；**先部署服务端再发**，旧服务端会拒 Opus 5.6、代录的 AI 接手整单转人工；`docs/work/2026-12-22-cc-b3-integration.md`）：
  - 账套名单：没读成的数据根、账套沿用上次报的（服务器不在、读到一半卡住、登记表或 ISINFO 被 Express 占着、读途中断网），隔 1–60 分钟自己再读；
    真删了的照样消失（`account_probe.Unread`、`projection_refresh.with_unread`）。
  - 接上站点先报到、不等账套读完：原来配对时把全部数据根逐个读一遍才第一次报到，账套多的电脑约一分钟在网页和手机上是「离线」；账套名单由随后的
    心跳报（`docs/work/2026-12-28-pair-first-report.md`，D-200）。
  - 客户表每家带现销单张数 `cash`（没作废、不是 CC 写的；没读全不带）：服务端按它推荐散客记到哪个客户档（`docs/work/2026-12-28-walk-in-one-step.md`）。
  - 目录上报读全：商品、客户、供应商、科目、仓库、部门不再有行数上限，另带 `catalog.truncated`、`accounts_truncated`；三张主档合计 24 MB 为止。
    在用的仓与记账方式改看库存卡最近 10 万行。
  - 新建供应商 / 客户：邮编写进 `ZIPCOD`，地址按真表栏宽分三栏（供应商第三栏 20）；放不下的在回执 `notes.address_cut` 说明，两产品显示在写成结果里。
  - 直写采购整单免税，账套没开「按商品记增值税」时写成价格类型 0；开了的账套，同名库存品免税、应税各有一件时用税种对得上的那件（采购、销售）。
  - 直写库存成本照 Express 取：计价方法逐件看存货科目组（`ISACC.METHOD`），先进先出从 Express 指着的那一批起出，出超按标准成本；退货自成一批
    （`docs/work/2026-12-23-cc-direct-fifo-cost.md`）；同一张单一件存货的库存卡只读一次。盘点同一套：盘亏从当前批起出、盘盈成为新的一批，
    对方科目按每件存货的科目组取、不同就分笔（`docs/work/2026-12-23-cc-direct-count-lots.md`）。
  - 直写单头照 Express：没付清的赊销、赊购不再标「已完成」（以前标了，Express 未清报表和收付款窗里看不到）；现购记已付额；
    用自己的号（票面号、日期号）的单不推 Express 的下一个号。
  - 代录：票面号以销售簿号开头时按票面号录，紧接在锁住的前缀后面打；
    单号格留不住原样的（簿号后面纯数字不满 7 位、中间带空格）与超过 12 位的，由 Express 编号，票面号进参考号栏（30 位，放不下的照采购的缩法缩短）；
    单号格、对方单号格按原样比，占号前、保存前各核一次，不是原样就停下交人；按商品记税的账套能填税率；未冲定金的提问答不冲；录到一半被打断的单先查账套再决定录不录。
    系统画在 Express 上的气泡提示、输入法窗、窗口阴影不当成弹框。
  - 写账件不带账套一律拒写；写成的那一刻就记任务，被杀后重派回同一个单号；够不着的补齐下次再试；活动日志写明哪种单、为什么没写进去。
  - 代录：开工前先核对方、物料、仓库与库存；品名格可编辑的账套不再错位；没存的半张单不关、不接着录；型号换 Opus 5.6，只在 `stop_reason=tool_use` 时执行动作。
  - 直写照原生补齐：最近价与日期、税表与单头标记、单价按账套小数位、退货的部门 / 地区 / 销售员与服务行、现购账期、新物料外文名留空、
    先进先出首批；票面单位主档没有的照票面记并带换算，单价、入库成本跟着按库存单位折（D-45、D-49）；数量小数位多于账套设置的停下（D-50）；
    倒填日期不把主档最后变动日拨回（D-63）；目录带每件存货自己的单位与换算（D-44）。报载荷 28。
  - 部门：调拨写部门（载荷 29，叠在 28 上），出入库、调整、盘点没给部门的取单据簿默认，写后核对；主档上报带单据簿默认部门、部门用法、仓库绑的部门。
  - 现购、现销不是付现金的，照账套自己的付款 / 收款方式写单头、方式行、凭证与银行流水（载荷 30，D-56）；账套现金科目不能记账时一律不写。
  - 当天已有单时照 Express 的当天次序记写前结存、批次与成本（D-55）；分仓计价的调拨，主档批次留调出仓（D-90）；撤回时最近价整组还原或整组不动（D-89）。
  - 票面单价三、四位小数照账套设置写（D-53）；票号超出栏位的说明写成了什么（M22）；库存单照票面单位记；热门存货出库只读当前批之后的几行，**随包索引程序换了**。
  - 账套被 Express 独占时一直等，不再约 10 分钟转人工（M24）；读大账套先看本机空间、边读边续租（M25）；上传与取文件放宽到 44 MB（M45）；列文件夹先看最近改过的（M46）。
  - 代录留下的空单，人在对话里点【作废】后由 CC 作废再接着录（D-19，要服务端同批）；放弃一张单前再核一次单号（D-95）。
  - 代录选「不记部门」，清空后读到空算成功，不再为这一格看图（D-37）。
  - 托盘正忙或刚启动时再开一次 CC 不再弹「已在运行」；更新在等遗留写入撤回时随心跳报原因（`update_hold`）。
  - 本机 Express 停在重算结存、重排索引、年结、恢复备份画面时，CC 一张账套文件都不开，单子等着，画面关了自己写（D-145）。别的电脑读账套时有人按
    重算，Express 仍可能关闭，账不坏。
  - 刚写完的单被 Express 占住：等它放开再读回，不撤一半；一直占着的先不报成功，放开后由原电脑补核，核不了的按结果不明交人；占过之后行号变了、
    单被人改过或作废的不自动撤（D-192、D-193，回执 `meta.maybe_written.why = not_read_back`）。
  - 代录按每张单自己的账套录：同一个任务中途改写另一本，先退出原来那本再按新的开；已经写进原来那本的不再录、不报成功；成功回执带上在哪本读回来的
    （D-252，1.12.49 起就有的缺陷；`docs/work/2026-12-29-operator-writes-the-chosen-book.md`）。
  - 先进先出的货先卖超、后来用调增 / 盘盈 / 调拨补上，再作废补的那张：旧领用的成本与凭证一起退回，总货值不再变成负的
    （`docs/work/2026-12-30-void-fifo-cover.md`）。
  - 进货单只有赠品行补上负结存时照写；半截现购在 Express 作废后重试，户头上残留的那笔流水一起收掉。
  - 远程控制（ADR-030）与 Express 云端主机：被控组件 1.0.17 另放下载处，不随安装包。
- 1.12.49（集成车 car6，`docs/work/2026-12-19-car6-integration.md`；服务端同批，**先部署服务端再发**；含未发布的 1.12.28 全部（下一条）；
  按 `git log 197814a22..<发版提交> -- companion/` 逐条核（197814a22 = 线上 1.12.27 的发版提交），38 个提交；1.12.42–1.12.48 是这一车的真机测试包，未发布）：
  - 主档读取：存货科目表等读不了时不让整次主档读取失败，非库存品这次不带科目；产品 / 客户 / 供应商 / 科目表读不了的按原因报失败（读不到、缺文件、被锁）。
  - 账套盯守：按数据根目录盯、不设账套数上限，GLACC / ISACC 也盯；Cowork 并进同一套盯守（心跳回本机路径、按 Cowork 用到的表报变动）；
    ISINFO 变了重扫账套列表，默认科目几分钟内到两个产品。被服务端拒过的成员按 5 分钟起翻倍到 1 小时自己重试，接受后清掉 401 退避。
  - 写入：写锁内核载荷给的供应商 / 客户编码还在账套里，不在就不写；新建 Express 存货带「允许负库存」值（答案或可切换的默认）；
    销售服务行带物料怎么选的，不再替人建没选的服务品；明细行在物料码定下后写主档名（只限库存品，非库存行照票面）；
    同名唯一的销售服务品带上编码；代录现金采购 / 销售含税照直写与原生按含税价写。
  - 代录：表头「แผนก」照部门答案填 / 清空（见 1.12.28）；销售 IV / HS 表头「อ้างอิง」填票号并读回 ARTRN.YOUREF（同直写）；
    记住的 / 按付款方式选的子菜单开出别的单种（两种窗口标题都认）时，只关本批刚开的那个窗口、这张按 menu_choice 停下重问、
    这一批不再选它，不交 AI；关时弹 1312 什么都不点、原样交人。开新单前关旧窗口照 1.12.27（只关最大化的；没最大化不关，批次前用户开着的半张单不动）。
  - 后台按键：一串按键里任意位置的全选（含 ctrl+a）都按选中整格处理，清空格子不再残留。
  - 窗口：站点子窗口开在打开它的那个窗口所在的屏幕；普通大小见 1.12.28。退出留痕：原生崩溃把各线程写进 logs/crash.log，未接住的异常记原因。
  - 改名（rekey）途中成员被删的回保存失败；切站点后删掉的 Express 位置不再回写。
- 1.12.28（未发布；同一行直写与代录同一个判定，`docs/work/2026-12-14-line-decision-shared.md`；服务端同批，先部署服务端再发）：
  - 已定科目的行（`direct_account` 带科目）直写、代录都用「编码 = 科目码」的物料（`product_master.uses_account_item`，两条路同一个函数）；
    代录以前按品名另找同名服务品（12-05 69EXP\TEST：代录 PN00030、直写 51-03-01-00）。科目码同时是库存品的编码，代录也照直写整单交人。
  - 开了「按商品记增值税」的账套，直写找 / 建物料也看这一行的税码（`product_master.line_exempt`，代录 10-29 起就这样取）：免税行落免税物料、
    应税行落应税物料，科目码品的税码对不上时两边都按品名找 / 按这一行的科目建；没开这个设置的账套直写不变。ISINFO 仍只读一次（`account_rules.detail_settings`）。
  - 对方信息以主档为准（`docs/work/2026-12-15-party-from-master.md`）：直写销售 / 采购 / 退货的税表称谓、名称、税号、单头地区与凭证摘要
    里的对方名一律取这一档主档当下的值（`master_create.party_face`，本单刚建的档也读），不再用票面识别出的；主档税号空写票面的（有意与原生不同）；
    现金客户、收银日汇总照旧写票面。读回按同一个判定核税号。旧版照旧写票面，新旧并存不冲突。
  - 配档收紧：票面税号有效、那一档税号不同时不按名称配；完全同名的由服务端在现有「对方档」题里让人定（那一档 / 新建，票面税号可能读错一位），不自动新建；按名称配时两边都去掉称谓再比。称谓表按真账分布补齐
    （บจก. / บมจ. / ห.จ.ก. / 个人称谓等，只在桌面版 `_MORE_PRENAMES` / `_PERSONAL_PRENAMES`，新建档时载荷没给称谓就由桌面版填）；服务端载荷那份
    `_PRENAMES` 不动，新旧版本并存不重复不丢字；服务端查重判法 `choices.py` 同步，`tests/test_companion_contract.py` 核一致。
  - 代录填表头「แผนก」（部门，`docs/work/2026-12-18-operator-department.md`，原生实录 12-18）：载荷 `depcod` → 清掉单据簿预填后键入并读回；
    `depcod_none`（选了「不记部门」）→ 主动清空这一格、读回为空；都没带 → 不碰（单据簿默认生效，同直写）。码不在部门主档弹查找框 →
    停下、原因 `department_missing`（新原因码，服务端同批登记）。四种单配方 `header.values` 加「แผนก」。旧版代录不读这两个键（照旧带单据簿默认）。
  - 直写不再读本机旧配置 `default_depcod`（12-18 主会话定）：这一批没选部门 = 交给单据簿默认，与代录一致。影响面：极少数手工改过本机配置的电脑。
  - 窗口普通大小（`window_size.py`，12-18 真机：还原后约 380 宽、默认 1180×800 比老办公机屏幕可用区高，设置弹窗下半截落在屏幕外）：
    最小 480×520（屏幕可用区更小时让到可用区）；第一次打开按想要的大小、最多占可用区 90%、居中；读回上次的大小时夹到最小值以上、
    可用区以内并挪进屏幕，上次最大化的仍最大化打开、改的是「还原」后的大小。站点子窗口同一份定义。纯桌面版，与服务端无关。
- 1.12.27（服务端 release-20261205-1637 已先上线；按 `git log 9b2e37ae0..cacad2667 -- companion/` 逐条核，143 个提交）：
  - 照写与读写提速：库存余额加锁内累加不比对、单号锁内最后核对并读回再核、撞号当场重排；崩溃恢复按撤销日志核行再撤、已提交不再撤；Express 一次锁失败丢掉的凭证头 / 税行 / 分录由补齐写回。
  - 代录：Express 无响应时只读不发消息、记录锁框按字认、等锁放弃与保留原因分开；大写锁定打字不翻大小写。
  - 建档：确认新建先查已建（同税号同分店，或无税号同名唯一）并排除人否掉的档；写成回执带新建主档（`meta.new_masters`）。
- 1.12.26（未发布；**先部署服务端再发**，服务端只把带 `offsets` 的读取派给这一版起的电脑；按 `git log 4de01d88b..9f70f4ecc -- companion/` 逐条核）：
  - 收款带减项与定金（`docs/work/2026-11-28-credit-note-assessment.md`，只做收款）：
    - 未收发票读回（`express_ar_open`）可带 `offsets`：另列这位客户的减项（RECTYP 5）与定金（RECTYP 0）；旧服务端不带，照旧只列发票。
    - 收款载荷 23（带抵减单）照原生写进收款 RE：减项、定金从合计里扣；定金从定金科目转到应收（同原生）。
    - 抵减单多于发票时照原生退差额：现金（RE0000034）或转账（RE0000035）；支票在 Express 不能为负，不提供。
      应收净额为零而退回定金时，凭证照样借贷平衡。
    - 载荷 20（不带抵减单）不变。
  - 作废库存单照原生把批号链放回（`docs/work/2026-11-18-stock-express-parity.md`）：
    - 单据是链上最后一张、写前记的状态接得上现状时，链（结存、金额、批号）回到第一行记的样子；按仓计价的账套在那个仓（STLOC、LOCVAL），
      主档再照抄。否则只扣这张单的那一份、指回本单的批号退回去。
    - 盘盈行写前记主档原批号（链接的进货批号仍在 RDOCNUM），作废照行放回；旧版写的盘盈行按写入顺序找前一个批号，另记一行日志。
    - 调入行、盘点行、按仓计价、清过库存卡的账套等情况逐类照原生（101 测试账套回放、70EXP\test 与 69EXP NLTTEST 原生实录）。
    - 主档链已为负时，调增行与减少行照原生记带「负」标记的批号，作废原样放回。
  - 云端 Express 第二阶段不在这一版（没合入），顺延下一版。
- 下一版（版本号由集成窗口升；`docs/work/2026-12-22-cc-b3-misc.md`；**服务端先部署**：旧服务端不认 Opus 5.6，AI 接手会转人工，其余照常）：
  - 代录 AI 接手第二段换 Claude Opus 5.6；只在模型说完整一轮动作（`stop_reason=tool_use`）时执行，截断的整轮丢弃重问；
  - 写账任务必须带账套（用户 12-01，`docs/work/2026-12-02-write-needs-ledger-评估.md`）：没带 `account_set` 的 Express 写账件（含只带 `account_uid` 的）
    任何成员都不写，回 `NO_ACCOUNT_SELECTION` 转人工，不再落到成员默认账套；服务端各派发路径都带账套，现网不会出现这种件；
  - 写成的那一刻就记「这件任务写过了」：写成后、回执前被关掉或断电，重派回同一个单号，不写第二张；
  - 再双击图标：正在跑的那个还在启动或正忙时等它（最多 20 秒），刚退出的由这一次重新打开，不留「已在运行」框；
  - 一张单建几件新物料，已用码只读一遍；后台补齐够不着账套时下次再补；更新暂缓的原因随心跳报 `update_hold`；
  - 本机不再只增不减（`docs/work/2026-12-24-desktop-leftovers.md`）：更新安装包只留待装的一份、装上后删，以前攒在临时文件夹的升级后自动清（`tidy.py`）；
    断电留下的读账副本满一天清；写账撤销日志、写账前备份与代录批次记录不动；
  - 活动日志没录成的那行写哪种单、为什么（同网页的说法，`write_reasons.py` 由 `scripts/build-companion-reasons.py` 生成）。

## 本机测试

```bash
cd companion
python -m pip install --no-deps -r packaging/requirements-build.txt   # 与 CI 同一份精确依赖（Windows 3.11）
QT_QPA_PLATFORM=offscreen python -m pytest -q -p no:cacheprovider tests
```

在 macOS / Linux 上也能跑，Windows 专属的路径与文件锁测试会自动跳过；CI（`Companion checks`）在 Windows 上跑全量。

## 发布（`.github/workflows/companion-release.yml`）

1. 改 `src/companion/version.py` 的 `VERSION`，照主线规则合入 `main`。
2. 先手动运行一次测试发布：
   `gh workflow run companion-release.yml --ref main -f target=staging`（只写 `staging/`，用户看不到）。
3. 正式发布：推标签 `companion-v<VERSION>`（或手动运行选 `prod`）。

没进 main 的分支要先装到真机上验（ADR-021），用只构建、不发布的 `.github/workflows/companion-build.yml`：
`gh workflow run companion-build.yml --ref <分支>`，跑完 `gh run download <运行编号>` 取 `CC-Setup.exe`。它和发布同一套测试与打包，
不连服务器、不改 `latest.json`，产物只留 1 天；装上去的版本号就是那个分支 `version.py` 里的。

云端精简包（云端 Express 主机上那份 CC，`companion.exe --cloud`）：`packaging/companion-cloud.spec`（入口 `launcher_cloud.py`，不管带不带
`--cloud` 都按云端跑）不带 PySide6 / 网页内核 / Windows 通知 / winrt、只有界面用的模块与 MR.ERP 代录包，只留代录 Express 的配方；
`release.ps1 -BuildOnly -Cloud` 只打这一份 → `dist\companion-cloud\`（旁边放 `cdx_reindex_runner.exe`）→ `dist\CC-Cloud.zip` 与 `dist\cloud.json`
（sha256、大小），不打安装包、不发布。`companion-build.yml` 勾 `cloud` 才打、才上传（同样留 1 天），冒烟 `smoke_launch.py --cloud-only`。
云端路径不依赖排除的包由 `tests/test_cloud_package.py` 守住。
正式发布（`companion-release.yml`）同一个提交也打云端精简包，放在安装包旁边（`releases/<版本>/<提交>/CC-Cloud.zip`，不走 R2），`latest.json` 多一项 `cloud`（地址、sha256、大小、版本）；
桥配对前按它下载、核 sha256、放进隧道盘 `cc\`（`cloud_link/cloud_package.py`）。

流水线：Windows 上跑全量测试 → PyInstaller + Inno Setup 打包（`packaging/release.ps1 -BuildOnly`）→
（正式版）Ubuntu 先把安装包传到 R2（桶 `pearnly-media`，公网 `media.pearnly.com`），版本路径与固定名各一份、从公网读回比对，只留最近 5 个版本 →
经受限 SSH 交给服务器上的 `infrastructure/production/receive-companion.py`（本机照旧存一份、改 `latest.json`）→ 从公网下载回来比对 sha256。

安装包走 R2（2026-11-14，`docs/work/2026-11-14-companion-download-r2.md`）：pearnly.com 上的安装包地址由 nginx 302 到 R2 同路径
（`infrastructure/production/landing.conf`），`latest.json` 仍由服务器给。从泰国办公室下 154MB 由约 45 分钟降到 1–3 分钟，也不再占服务器出口。
已发布的各版更新器都跟随跳转（`updater.download_installer` 一直是 `follow_redirects=True`，旧仓库起就是），不用等新客户端。
正式发布要三个仓库密钥 `R2_ACCOUNT_ID`、`R2_ACCESS_KEY_ID`、`R2_SECRET_ACCESS_KEY`（R2 令牌只授 `pearnly-media` 读写）；缺了正式版停在上传 R2 那一步、
不改 `latest.json`。回退：删掉 `landing.conf` 里那两段 302 再 reload，下载回到服务器本机那份。费用：R2 免费额度内（存储 10GB / 月、读 1000 万次 / 月、出流量免费），零月费。

安装包地址（全平台一个）：

| 用途 | 地址 |
| --- | --- |
| 网页「下载 CC 桌面版」 | `https://pearnly.com/downloads/companion/CC-Setup.exe`（始终是最新正式版；改名前的 `PearnlyCompanion-Setup.exe` 同时保留同一份；两个都 302 到 `media.pearnly.com/downloads/companion/CC-Setup.exe`） |
| 各版本（不可覆盖） | `https://pearnly.com/downloads/companion/releases/<版本>/<提交>/CC-Setup.exe`（302 到 `media.pearnly.com` 同路径；R2 只留最近 5 版，服务器本机全留） |
| 自动更新 | `https://pearnly.com/downloads/companion/latest.json`：服务器读本机这份、随心跳回复带给小助手（`pearnly_cowork/companion/release.py`；不定时查，用户 2026-10-09），只读文件夹的成员没有心跳、随文件夹同步回复拿到（1.4.4 起）；托盘「检查更新」时小助手自己查一次。旧版查的 `/static/companion/latest.json` 指向同一份 |

## 文件夹自动录入：已知限制（1.4.4）

- **只读文件夹的成员要手动更新一次。** MR.ERP 的小助手成员（`kind=folder`）在 1.4.3 及更早没有心跳，也不读文件夹同步
  回复里的新版信息，收不到自动更新；1.4.4 起才从文件夹同步拿新版。上线 1.4.4 时这类电脑要手动装一次，之后自动更新。
  在这之前，它读的新任务（云端 `existing=1`）仍按旧版给已有文件拍底、不报文件夹计数（网页不显示「现有 N 份」）；
  升到 1.4.4 后旧底丢掉，下一个时刻会处理建任务前就在的文件——升级后的第一次同步就把待处理数报给任务列表与提醒。
- **一轮只在开头同步一次。** 一轮里逐份上传很久（新任务首轮、开机补跑几千份）时，这期间的对话提醒、新版提示、
  只读成员的在线状态与待处理数，要等这一轮跑完后的下一次同步；一轮超过 2 小时，网页会显示这台电脑好久没同步。
  开着 CC 窗口的人照常实时收到提醒。运行中途被叫停（自动更新、退出）不算处理过，下次启动同一时刻接着跑。
- **台账清理要云端带全部任务名。** 已删除、换到别的电脑读的任务，台账行在云端同步回复带 `rule_names`
  （这台电脑读的全部任务名，含停用的）且超过 120 天没再出现时才删；回复没带时不删（停用很久再启用的任务靠这些行
  认出处理过的文件）。

## 服务器一次性准备（已做则跳过）

- nginx：`infrastructure/production/landing.conf` 装为 `/etc/nginx/conf.d/pearnly-landing.conf`，`sh reload-nginx.sh`。
- 发布密钥：生成一把专用 ed25519 密钥，公钥以
  `restrict,command="/opt/pearnly/deploy/infrastructure/production/receive-companion.py" ssh-ed25519 … pearnly-companion-publisher`
  加进 root 的 `authorized_keys`；私钥存为仓库 Actions 密钥 `COMPANION_PUBLISH_SSH_KEY`（`PRODUCTION_KNOWN_HOSTS` 与镜像发布共用）。
  接收脚本随生产镜像的部署目录同步（`check-deploy-image` 要求同源）。

## 安装包（`packaging/installer.iss`）

- 按用户安装到 `%LOCALAPPDATA%\Programs\CC`（2026-10-20 起；以前叫 `Pearnly Companion`）。AppId 不变：从旧目录升级（手动装或
  自动更新的 `/VERYSILENT`，都不带 `/DIR`）时装进新目录，再把开机自启项、任务栏固定的快捷方式改指新位置，删掉旧目录；卸载项随
  AppId 指向新目录里的卸载程序。更早装在 `C:\Program Files\Pearnly Companion` 的全机安装当前用户删不了，只改开机自启。
- 一键安装（2026-10-20 用户定，照主流桌面产品）：双击即装，不出任何向导页；安装时只有一个小白窗（CC 图标居中、进度条、取消），
  不显示文件路径；装完直接打开 CC。从「设置 → 应用」卸载：系统确认 + 同样的小窗口进度（卸载项带 `/SILENT`）；开始菜单的卸载快捷方式多卸载程序自己的确认与「已删除」框。自动更新的 `/VERYSILENT` 不变。做法在 `installer.iss` 的
  `[Code]`（`CompactLayout`）：官方向导的进度条与取消按钮留下、其余藏起来，图标是 `assets/cc.png`（256）高质量缩到 64 逻辑像素；所有页都跳过时
  Inno 仍停在一页「安装」上，由计时器在窗口出来后替人点下去。
- 看得到的字（窗口标题「CC」、取消、确认、出错提示）跟 Windows 显示语言：泰文（Inno Setup 6.7.1 官方译文）、简体中文（官方仓库的非官方译文），
  其余英文；两份译文原样拷在 `packaging/languages/`（来源标签 is-6_7_1，sha256 由 `tests/test_installer_contract.py` 守住）。编译要 Inno Setup 6.7.1 起。
- 卸载：先关掉在跑的 CC，卸完删开机自启项（`HKCU\…\Run\PearnlyCompanion`，指向本次卸掉的目录、旧目录或已不存在的程序时）与
  `%LOCALAPPDATA%\Pearnly` 空目录。`%APPDATA%\Pearnly`（配置、配对、日志）与 `HKCU\Software\Pearnly`（设备密钥备份、窗口位置）照旧保留。

## Microsoft Store 版（MSIX，未上架）

开着「智能应用控制」的 Windows 11 不让没签名的安装包和程序运行，没有「仍要运行」。不买证书的出路是上架 Microsoft Store：交 MSIX、
审核通过后由微软重新签名。核实结论、需要用户做的步骤见 `docs/work/2026-10-20-cc-installer-fixes.md` 第 1 条。

- 打包：`python packaging/msix/build_msix.py`（在 `release.ps1 -BuildOnly` 之后，Windows SDK 的 MakeAppx）→ `dist\CC.msix`，不签名。
  清单 `packaging/msix/AppxManifest.xml`；包标识三项取环境变量 `MSIX_IDENTITY_NAME` / `MSIX_PUBLISHER` /
  `MSIX_PUBLISHER_DISPLAY_NAME`（照抄 Partner Center，CI 里是仓库变量），没设时是占位值、只能做构建检查。
  `companion-build.yml` 每次都打一遍，勾 `msix` 才上传 `CC.msix`。
- 以包身份运行时（`package_identity.py`）：不走自己的安装包更新（交给商店）；开机自启用清单的 StartupTask（`autostart.py` 经 WinRT，
  包内写 HKCU 的 Run 会被虚拟化）；通知用包的 AppUserModelID。配置、日志照旧在 `%APPDATA%\Pearnly`（包内新建的文件系统会存到包的
  私有目录、卸载包时一并删，已有的文件直接读写原位置），设备密钥的 HKCU 备份写进包的私有注册表（卸载包时一并删）。
- 现有 Inno 安装包（`CC-Setup.exe`）仍是主发布方式，流程不变。

安装包没有代码签名，Windows 下载时可能提示「未知发布者」；要去掉需另购代码签名证书（用户 2026-10-08 定不买）。
开着「智能应用控制」等应用控制的电脑会拦下后台静默安装（2026-10-13 录制笔记本）。CC 桌面版不绕开这种拦截，只让人看得见、
有出路（`update_block.py`）：启动安装包时系统按策略拒绝（4551 / 577 / 1260 等错误码）记成「被拦」，托盘菜单与设置页「版本」
一行显示一句 +「下载新版」（系统浏览器打开上表的固定安装包地址，手动安装），同一版本只弹一次通知；同一版本隔 1、2、4 天
再试，之后每 7 天，重开 CC 也照这个节奏（记在 `%APPDATA%\Pearnly\update_state.json`）；心跳与文件夹同步带
`update_blocked`（版本 + UTC 时刻），网页设置「连接」那台电脑下面多一句。
