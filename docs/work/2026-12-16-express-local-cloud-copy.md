# 「Express」文案区分本地 / 云端：盘点与建议（只读，未施工）

- 日期：2026-12-16；基线 `main` 6ffa02b4d；本记录只读盘点，产品代码未改。
- 起因（用户 12-16 原话）：「涉及到exp的地方，文案都要区分本地还是云端，cc的公司添加，还有网页端的公司添加，还有一些地方的显示」。
- 范围：Cowork / ERP / 共用层 `pearnly_core` 的 `messages.tsv`，CC 前端 `frontend/assistant/src/i18n.ts` 与组件里写死的标签，CC 桌面版 `companion/src/companion/i18n.py`，网页 desk JS 里拼出来的显示。
- 现有译法（沿用，不另起）：云端 = `云端 Express` / `Cloud Express` / `Express บนคลาวด์` / `クラウド Express`（`company.connect.expressCloud`、CC `co.cloudExpress`、桌面版 `cloud_login_title` 已在用）；本地 = `本地 Express` / `Local Express` / `Express ในเครื่อง` / `ローカル Express`（第二阶段草稿 `pearnly/express-cloud-stage2-build` 0fc853faa 的 `company.connect.expressLocal`、`localExpress`，四语都有）。

## 0. 前提事实（决定改法）

1. **生产里云端入口目前全隐藏**：`pearnly_core/cc_desktop/cloud_entry.py` 在 `PEARNLY_DEPLOYMENT=production` 时不显示「云端 Express」（CC 设置连接行、CC 公司选择器标签、ERP「从连接添加」标签）。第二阶段真机走通后才拿掉。所以现在生产用户看到的「Express」**实际全是本地**；改成「本地 Express」只在云端入口放开后才有区分意义，但先改不冲突。
2. **数据上能分辨本地 / 云端**（B 类的依据）：
   - 单据：`ledger_target` = `express` / `express_cloud`（`ledger_sync/contracts.py`）。
   - 选择器候选行：`adapter` = `express` / `express_cloud`（CC `company-picker.tsx`、ERP `company-connect.js` 已按它分标签）。
   - 电脑：`Pearnly CC Device` / `Cowork CC Desktop Device` 的 `link_kind`（空 = 本地，`cloud` = 云端，另有 `link_via` / `link_host`，`cc_desktop/wire/link_contracts.py`）。
   - 账套：`Pearnly CC Book.device`、`Cowork Express Account Set.scope_device / last_writer_device` → 电脑行 `link_kind`。账套表本身**没有**本地 / 云端字段，要经电脑行推出。
   - 连接：`Pearnly ERP Endpoint.adapter`、`Cowork ERP Connection` 只有 `express`，**没有云端区分**（云端第一阶段不建单独连接）。
   - ERP 公司：`express_enabled` / `express_connected` / 账套键，**没有**本地 / 云端字段，要经账套 → 电脑推出。
   - CC 引导声明：`assistant/guide/declaration.py` 已有 `express_local` / `express_cloud` 两种账本。
3. **写入引擎两边同一套**：云端 Express 是在云主机上的 CC 桌面版按同一写法写 DBF，报错 / 状态原因码同一套。所以绝大多数报错和状态文案说的是「Express 这个软件 / 账套」，两者皆可。

## 1. 清单（按产品 × 入口，同类按词条键归并）

图例 —— 指：L = 本地，C = 云端，B = 两者皆可（泛指 Express 软件 / 账套格式）；建议：L→「本地 Express」，动态 = 按连接类型显示，保持 = 不改。

### 1.1 CC 里的公司添加（用户点名）

| 位置 | 现中文 | 场景 | 指 | 建议 |
|---|---|---|---|---|
| `frontend/assistant/src/components/company-picker.tsx:55` ERPS `{adapter:"express", label:"Express"}`（写死，不走词条） | Express | 「选择公司」弹窗的标签（MR.ERP / Express / ERP / 云端 Express） | L | **A**：改用 `co.localExpress`（新键，四语照草稿）→「本地 Express」 |
| 同上 `co.cloudExpress`（i18n.ts:809） | 云端 Express | 同弹窗最后一个标签 | C | 保持 |
| `scheduled-tasks.tsx:143` 目标卡片 `label:"Express"`；`:1306` 弹窗标题 `` `${tr("Connect")} Express` `` | Express / 连接 Express | 定时任务选目标、连接助手弹窗 | L（定时任务只接本地） | **A**：「本地 Express」/「连接本地 Express」 |
| CC 引导「从连接添加」建公司（`pearnly_cowork/assistant/guided/company.py`、ERP `cc_guide*`）| 卡片里的标签复用上面选择器 | 同上 | L/C | 随选择器 |

### 1.2 网页端的公司添加（用户点名）

| 位置 | 现中文 | 场景 | 指 | 建议 |
|---|---|---|---|---|
| ERP `public/desk/company-connect.js:28` `tab_label` `{express:"Express"}`（写死） | Express | ERP「从连接添加」标签 | L | **A**：走词条 `company.connect.expressLocal`（新键，四语照草稿） |
| 同文件 `company.connect.expressCloud` | 云端 Express | 同弹窗云端标签 | C | 保持 |
| ERP `public/desk/company.js:288` 段标题 `__("Express")` | Express | ERP 公司页「Express」一节（状态、账套、同步时间、断开） | 视该公司接的账套 | **B 动态**：公司 → 账套 → 电脑 `link_kind`；云端入口未放开前恒为本地 |
| ERP 词条 `company.field.expressEnabled` | 接 Express | ERP 公司页勾选 | B（接哪种都算） | 保持 |
| ERP `company.syncExpress`「同步 Express」及 `.syncing/.failed/.ready/.queued/.reading/.offline/.outdated` | 同步 Express / 未连接电脑 / CC 桌面版需更新… | 公司页按钮与状态 | B | 保持（按钮作用于这家公司接的那份，类型已由段标题表达） |
| ERP `Express Synced At`「Express 同步时间」、`company.express.disconnect`「断开」、`company.express.stockDifferences`「Express 库存不一致」、「请先断开 Express」「此公司没有已连接的 Express 账套」「此公司未使用 Express」 | — | 公司页 | B | 保持 |
| Cowork 公司主档：Cowork 没有独立的「从连接添加」网页；公司来自 CC 引导与连接页。录入页目标选择 `pearnly_cowork/public/desk/targets.js:26` `{adapter:"express", label:"Express"}`、`:115` 弹窗标题 `` `${__("Connect")} Express` `` | Express / 连接 Express | Cowork 录入选目标 ERP、连接助手 | L（Cowork 连接只有本地通道） | **A**：「本地 Express」/「连接本地 Express」 |

### 1.3 CC 设置与连接（归连接页窗口 cc-site-switch-1216，本窗口不改）

| 位置 | 现中文 | 指 | 备注 |
|---|---|---|---|
| `settings.tsx:429` 成员种类拼 `"Express"`、`:891` 电脑行 `row.adapter==="mrerp"?"MR.ERP":"Express"` | Express | 电脑行可按 `link_kind` 分 | **归连接页窗口**；电脑行有 `link_kind`，可直接动态 |
| i18n.ts `st.expressFolder`「Express 数据文件夹」、`st.expressMissing`「未找到 Express，请点击「更换…」…」、`st.cloudExpress`（641）、`expressLogin`「Express 登录」 | — | L / C | **归连接页窗口**（草稿已有 `localExpress`、分组「账本」） |

### 1.4 CC 对话与卡片（代录 / 直写 / 引导）

| 词条键（i18n.ts） | 现中文 | 指 | 建议 |
|---|---|---|---|
| `op.directHint`「直接写入 Express 账套」、`op.handsOnHint`「在 Express 窗口中逐张填写」 | 模式说明 | B | 保持 |
| `op.writeTo(target)`「写入 {target} 的 Express」 | 代录标题 | 当前代录只做本地 / 云端两种主机 | **B 动态**：任务有 `ledger_target` / 电脑 `link_kind`，可拼「写入 {target} 的云端 Express」；或保持（target 已是电脑名，云端电脑名即云主机） |
| `op.section.computer`「电脑与 Express」 | 代录分节 | B | 保持 |
| `op.column.number`「Express 单号」、`co.history/fromHistory`「Express 历史」、核对 `express_changed/deleted/voided/missing/direct`、`readbackText`「…的 Express 回读」、`operator_dialog`「Express 提示框」 | — | B | 保持 |
| 代录停因 `party_missing / item_missing / login_failed / login_missing / license / company_pick / unknown_screen / crash_repeated / partial_saved / left_open / dialog_choice / interrupted / placeholder_left / express_restarted`（i18n.ts:1292–1300，及 core tsv 同名英文词条） | Express 中没有此对方 / Express 登录失败 / Express 授权名额已满 … | B（说的是那个 Express 窗口） | 保持 |
| `expressLogin`「Express 登录」（代录卡片里） | — | B | 保持；桌面版云端已另有「云端 Express 登录」 |

### 1.5 报错与状态原因（网页列表、LINE 回执、CC 卡片共用）

| 词条组 | 条数（约） | 例 | 指 | 建议 |
|---|---|---|---|---|
| Cowork `intake.error.*`（含 Express） | 约 50 | 「Express 正在使用此账套」「Express 中没有此单位」「写入 Express 失败，已撤回，将自动重试」 | B | 保持 |
| ERP `express.error.* / express.reason.* / express.fail.* / express.comment.* / express.state.*` | 约 70 | 同上，另「标记为已在 Express 手工处理」「未写入 Express（已断开）」 | B | 保持 |
| core 通用（`Express 单号`、`Express 中没有此对方`、`From Express history` 等） | 约 30 | — | B | 保持 |
| 其中提到「电脑」的：`intake.error.OPERATOR_UNAVAILABLE`「此电脑不能代录 Express」、`REINDEX_UNAVAILABLE`「此电脑缺少 Express 索引程序，请重新安装 CC 桌面版」、`cowork.masters.failed`「请确认 {0} 上的 Express 能打开此账套」 | 3 | — | B（云主机也是一台装 CC 的电脑） | 保持 |
| ERP `express.reason.noWriter`「没有能写此账套的电脑」、`express.reason.offline`「电脑离线」 | — | — | B | 保持 |

### 1.6 网页其他显示

| 位置 | 现中文 | 指 | 建议 |
|---|---|---|---|
| ERP `sales.js:87` 列 `__("Express")`、`Express Status`「Express 状态」、`transactions.js` `Express No.`「Express 单号」 | 单据列表列名 | 单据有 `ledger_target` | 列名**保持**（泛指）；如要区分，在列值里按 `ledger_target` 加「云端」——列入 B，可选 |
| ERP `product.origin.express`「Express 同步」、`product.codeKind.expressCode`「Express 编码」、「由 Express 维护」、「期初从 Express 读取」、「收银写 Express 起始日」 | 商品 / 收银 | B | 保持 |
| ERP `warehouses.js:91`「请在 Express 中建仓库，再在公司页点「同步 Express」」 | 仓库空态 | B | 保持 |
| Cowork 内部 DocType 标签「Cowork Express 账套登记 / 可达 / 资料 / 回读 / CC 桌面版凭据」「Express 程序目录(键)」「Express 索引程序」 | 只在 Desk 表单 / 管理后台可见 | B | 保持（不是客户入口） |
| Cowork `pos.not_express`「POS 导出只能录入 Express」、`cowork.readback.not_express`「只有 Express 账套可以回读。」 | — | B | 保持 |

### 1.7 LINE

LINE 回执与卡片复用 1.5 的报错 / 状态词条，未发现 LINE 专有的含「Express」文案（core `Express Push Guide`「Express 推送手册」是手册标题，B，保持）。→ 全部 C 类。

### 1.8 CC 桌面版（`companion/src/companion/i18n.py`，四语元组）

| 键 | 现中文 | 指 | 建议 |
|---|---|---|---|
| `lbl_express` | Express 账套 | L（本机窗口「这台电脑」） | **A**：「本地 Express 账套」——可选；窗口在客户电脑上，语境已是本地，**建议保持** |
| `browse_title` / `browse_hint` / `express_not_found` / `status_reg_error` / `pair_err_probe_fail` | 请选择 Express 数据所在文件夹 … | L（本机找文件夹） | 保持（同上，语境已是本机） |
| `ph_code`、`profiles_empty` | 在 Pearnly 网页「连接 Express」中获取 / 复制配对码 | L | **A**：指向的网页名已不存在（10-10 起不用配对码，Cowork 弹窗标题是「连接 Express」）。若 1.2 把弹窗改成「连接本地 Express」，这里跟着改，否则指引对不上 |
| `cloud_login_title` | 云端 Express 登录 | C | 保持 |
| `op_login_title` | Express 登录 | 本机代录时为 L，云主机上为 C | **B 动态**：桌面版知道自己是否云端运行（`runtime_mode`）；或保持 |
| `tray_no_connection` | 未连接 Express | B | 保持 |
| `st_waiting_lock` / `busy_body` / `notif_recorded_*` | 正在等待 Express 释放账套… / 已录入 Express | B | 保持 |

## 2. 汇总（给用户看）

### A 只换字（改已有文案或写死标签改走词条）——6 处，需用户确认文案后登记 `copy-approved.tsv`

1. CC「选择公司」标签 Express →「本地 Express」（company-picker.tsx）
2. ERP「从连接添加」标签 Express →「本地 Express」（company-connect.js）
3. Cowork 录入选目标 Express →「本地 Express」；弹窗「连接 Express」→「连接本地 Express」（targets.js）
4. CC 定时任务目标卡片与弹窗同上（scheduled-tasks.tsx）
5. CC 桌面版 `ph_code` / `profiles_empty` 里「连接 Express」跟着第 3 条改（指引对得上）
6. 新增 1 个词条 `localExpress` / `company.connect.expressLocal`（四语照第二阶段草稿：本地 Express / Local Express / Express ในเครื่อง / ローカル Express）

### B 要按连接类型动态显示（要动代码）——3 处必要 + 2 处可选

| 位置 | 数据是否已有标记 | 要动什么 |
|---|---|---|
| ERP 公司页「Express」段标题（company.js:288） | 公司没有；经 账套 → `Pearnly CC Book.device` → 电脑 `link_kind` 可推出 | 服务端公司详情多给一个 `express_kind`（local/cloud），前端按它显示「本地 Express」/「云端 Express」 |
| CC 设置电脑行 / 成员种类（settings.tsx:429、891） | 电脑行已有 `link_kind` | **归连接页窗口**一起做 |
| CC 代录标题 `op.writeTo`（「写入 {target} 的 Express」） | 任务 `ledger_target` / 电脑 `link_kind` 已有 | 前端按任务类型选「本地 Express」/「云端 Express」 |
| 可选：ERP 单据列表 Express 列值 | 单据 `ledger_target` 已有 | 列值带类型 |
| 可选：CC 桌面版 `op_login_title` | 桌面版 `runtime_mode` 知道自己在不在云主机 | 云主机上用 `cloud_login_title` |

### C 建议保持「Express」——约 150 条

- 报错 / 状态原因 / 代录停因 / 单号 / 历史 / 回读 / 商品来源 / 仓库空态 / LINE 回执：两边同一写法、同一套原因码，说的是 Express 这个软件或账套本身，硬加「本地 / 云端」反而错（同一原因码两种主机都会出）。
- CC 桌面版本机窗口里的「Express 账套 / 数据文件夹」：窗口就在客户电脑上，语境已是本地。
- Cowork 内部 DocType 标签：只在管理后台可见，不是客户入口。

## 3. 要用户定的事

1. **生产里云端入口仍隐藏**，现在把标签改成「本地 Express」，生产用户会看到只有一个「本地 Express」标签、没有「云端」——是**现在就改**，还是**跟云端第二阶段放开入口一起改**？（建议：跟第二阶段一起上，避免现在只出现「本地」显得突兀；若用户要先改也无冲突。）
2. A 类 6 处译法确认（照第二阶段草稿四语）。
3. B 类做不做「可选」两项（单据列表列值、桌面版代录登录标题）。

## 4. 工作量与上车

- 工作量（机器耗时口径）：A 类 写代码约 0.5 小时 + 重建翻译包、`check-copy.py`、`check-architecture.py`、前端单测约 0.5 小时；B 必要两项（ERP 公司页类型 + 代录标题）写代码约 1.5 小时 + 测试约 1 小时；连带回归按共用件闸门（company-picker / company-connect 是登记共用入口）逐入口实测约 1 小时。合计约 **4–5 小时**，不含用户确认文案的等待。
- 在途分支文件交叠（对 main 6ffa02b4d 比）：
  - 合并头 `pearnly/opv-merge-next-eed295`：动了三个 `messages.tsv`、`frontend/assistant/src/i18n.ts`、`cowork/public/desk/targets.js`；其中 targets.js 改的是 `express_choices_ready` 一带，与第 26 / 115 行标签不在同一处；含 Express 的词条行**没有**改动。文本冲突风险低，但同文件。
  - 部门预选 `pearnly/cowork-dept-preselect-939da9`、对方以主档为准 `pearnly/party-from-master-1215`：另外动了 `scheduled-tasks.tsx`；含 Express 的词条行未改。
  - 提问重做 `pearnly/ask-redo-83c24d`：同文件（tsv、i18n.ts、targets.js），含 Express 行未改。
  - `pearnly/cc-site-switch`：`settings.tsx`、`i18n.ts`；本任务把 settings.tsx 全留给它；它若新增 `localExpress` 键，本任务应**复用同名键**，不要各加一份。
  - 第二阶段草稿 `pearnly/express-cloud-stage2-build`：已有 `company.connect.expressLocal` / `localExpress` 草稿，照抄四语即可。
- 建议上车：**下一批**，叠在合并头 `opv-merge-next` 与 `cc-site-switch` 之后（先让连接页窗口定下 `localExpress` 键名，本任务复用），最好与云端第二阶段放开入口同一批上线（见第 3 节第 1 条）。

## 5. 用户答复（12-16，主会话转述原话）

「一起改吧，不用等云端，其实这批次可以把线上的云端放开，现在几乎没人用，可以打开，打开后可以一步步的做，没关系，有问题也可以放开」。
主会话定：A 类 6 处 + B 类必要 3 处 + 可选 2 处这一批做（「本地 Express」四语按第 2 节，copy-approved 登记 12-16、记录即本文件）；C 类不动；
「本地 Express」词条与 CC 设置电脑行归连接页窗口（分支 `pearnly/cc-connections-page`），本任务叠在它上面做前端 / 词条部分；另评估放开线上云端入口。

## 6. 评估：放开线上「云端 Express」入口（只读，基线 main 6ffa02b4d）

### 6.1 挡着的地方（全仓 4 处判断，同一个开关 `cc_desktop/cloud_entry.visible()`，生产为假）

| # | 判断点 | 挡着什么 | 在 main 上放开后点下去会怎样 |
|---|---|---|---|
| 1 | `settings.tsx:603` `CloudExpressRow` | CC 设置 → 连接里「云端 Express」一行（连接 / 断开 / 安装命令） | 连接框 → 桌面版原生框收密码 → 远程桌面隧道能连上；之后要手动在云端跑「安装命令」装 CC；装好后**云端 CC 没有成员（D3）、受限账号找不到账套（D4）**，行上 places 恒空。→ **半截，走到一半卡死** |
| 2 | `desktop.ts:715/720` `registerCloud` | 有云端连接时把云端那台电脑登记到站点 | 依赖 #1 连上；云端 CC 不报账本 → 登记了一台永远没有账套的电脑。→ **半截** |
| 3 | `company-picker.tsx:62` CC「选择公司」的「云端 Express」标签 | 从连接添加云端公司 | main 上是**占位**：不取数、永远空状态（`:158`）。→ **死路** |
| 4 | `company-connect.js:26` ERP「从连接添加」的「云端 Express」标签 | 同上，网页端 | 同样**占位**、永远空（`:180`）。→ **死路** |

另：CC 桌面版线上版本是 **1.12.27**（12-11 发，main），里面只有第一阶段云端代码（连接、隧道、配对命令）；第二阶段的桌面版改动（成员下发、找账套、自动安装、输一次记住、代录找程序等）都在分支，**线上客户端没有**。

### 6.2 第二阶段在哪、什么状态

- 最新是 `pearnly/express-cloud-stage2-v136` 87820eeb1（含 0fc853faa），**81 个提交都不在 main**，基于 11-30 的 main；对现 main 改了 114 个文件、+7935 行，其中 59 个文件 main 之后也改过 → 要整体变基，冲突面大（companion 34 个文件、ERP/core/Cowork 各约 5–11 个、CC 前端 8 个）。
- 桌面版在分支上编到 1.12.36（测试通道号），与 main 已正式发的 1.12.27 之后的号段要重新排。
- 真机证据：11-25 测试机 A 组、11-28 / 11-30 / 12-01 夜间几轮云主机实测，最后停在「代录卡在工作日期」（1.12.35/36 已改、**未见复验通过记录**）；主线总表 12-15 记：分支落后很多、Flows 62/68 红待查。
- 放开前**必须有**的（第二阶段里）：D3 云端成员下发、D4 云端找账套与状态回报、段 ⑤ 账本来源 `link_contracts.source_of / adapter_of`（选择器两个「云端 Express」标签据此取数，ERP 与 Cowork 都做了）、自动安装（路径 A，不靠人跑安装命令）、输一次记住、断开 / 移除、代录找程序（`program_missing`）。少了任何一项，#1–#4 至少一处会停在半截。

### 6.3 可选方案（请主会话定）

- **甲：这批真放开**＝先把 v136 变基到现 main、跑全闸门与 Flows、发新版 CC 桌面版（1.12.28），夜间（20:00–07:00）云主机复验「连接 → 自动装 → 报账套 → 选择器里看到云端公司 → 直写 / 代录一张」，过了再删 `cloud_entry`。机器耗时估：变基与修冲突 3–5 小时、闸门 + Flows 约 1.5 小时、夜间真机 2–3 小时（需你批准连云主机），另有发版。风险：分支大、两周没动。
- **乙：这批放开但只露能走通的**＝在 main 上不可行：main 上四处都是半截或占位，没有一处能单独走通。
- **丙：放开挪到第二阶段那条线**（本批只做文案 A/B，云端入口仍按开关隐藏；「云端」相关的 B 类动态显示在数据上已就绪，入口一开就生效）。

建议：**丙**，或主会话另开一个窗口专做「第二阶段变基 + 夜间复验」走甲，本窗口不叠。原因：用户口径是「放开的入口不能点了就坏或把人带进死路」，main 上四处全是半截 / 占位；第二阶段的 `source_of` 正好是 B 类「ERP 公司页标题按本地 / 云端显示」要用的同一个判据——**B 类服务端那部分最好直接复用它**，所以本窗口 B 类服务端字段也建议等第二阶段进 main 后叠上去，或本窗口只把 `link_contracts.source_of` 这一个纯函数单独先带进 main（第二阶段变基时同名即消冲突）。

## 7. 施工记录（分支 `pearnly/express-local-cloud-copy-a39fbb`，基线 main 6ffa02b4d）

主会话 12-16 改口径（用户原话：「我说了，云端可以全开，没关系，没人用，不用评估，关着干嘛，都没人用，关着干嘛」）：云端入口这批**全开**，
半截、占位的也露出，不藏、不补功能；第二阶段（v136 变基 + 夜间复验）另排。`source_of` 批准先带进 main。

### 7.1 已做

- 放开云端入口：删 `pearnly_core/cc_desktop/cloud_entry.py` 及全部调用（`hooks.py` 启动信息、`www/assistant.py` / `.html`、
  `frontend/assistant` 的 settings 行、company-picker 标签、desktop.ts 两处云端登记、frappe.ts 类型、ERP `company-connect.js` 标签）。
  不留开关，所有部署、所有租户一样。测试 `tests/test_cc_cloud_express.py::OpenEverywhere` 守住「全仓没有这个开关」。
- 账本来源：`link_contracts.source_of / adapter_of`（与第二阶段同名同签名）；共用 `cc_desktop.books` 合成的每份账套多 `source`
  （报它的电脑全是云端那份才是 `cloud`，一次查询，不逐份查）。
- ERP 公司页：服务端 `express_source`（`express.push.source`：这家公司的账套全是云端才是云端）；那一节标题按它显示
  「本地 Express」/「云端 Express」（`company.connect.expressLocal` / `company.connect.expressCloud`）。
- CC 代录问话：写入目标带 `source`（ERP `operator.book_target`，共用 `shapes.TARGET_FIELDS`）；全是云端时说云端，其余说本地。

### 7.2 文案清单（改已有，用户 12-16 已同意「本地 Express / 云端 Express」区分，四语照第 2 节）

| 来源:键 | 旧（zh） | 新（zh） | en / th / ja |
|---|---|---|---|
| assistant:OPERATOR.writeTo | 写入 {x} 的 Express | 写入 {x} 的本地 Express / 写入 {x} 的云端 Express | Write to {x} in Local Express / Cloud Express；บันทึกลง Express ในเครื่องของ {x} / Express บนคลาวด์ของ {x}；{x} のローカル Express / クラウド Express に書き込む |

### 7.3 放开后各入口现状（已知情况，不挡合入；线上 CC 桌面版 1.12.27）

| 入口 | 现状 |
|---|---|
| CC 设置 → 连接「云端 Express」一行 | 半截：能填地址账号、原生小窗收密码、建隧道；之后要手动在云端跑安装命令；云端 CC 没有成员、找不到账套（D3 / D4），行上位置为空 |
| 页面自动登记云端电脑（`registerCloud`） | 半截：有云端连接时登记云端那台电脑，它报不上账套 |
| CC「选择公司」的「云端 Express」标签 | 占位：空列表（沿用现有空状态），不报错 |
| ERP「从连接添加」的「云端 Express」标签 | 占位：空列表（沿用现有空状态），不报错 |
| ERP 公司页标题、CC 代录问话 | 能用：没有云端账套时都显示「本地 Express」 |

### 7.4 不做 / 挪走（原因）

- ERP 单据列表 Express 列的值：main 上 ERP 单据的 `ledger_target` 只写 `express`（云端单也一样），列值是单号或状态词，加「本地 / 云端」只是噪音；
  列名「Express」是混排列的泛指，保持。第二阶段若单据记上 `express_cloud` 再议。
- CC 桌面版代录登录小窗标题：改它要发新版 CC 桌面版；建议随第二阶段桌面版一起发（那时云端代录才走得通），本批不发版。
- Cowork 代录问话：Cowork 的写入目标在 main 上没有电脑来源（第二阶段 `pool.sources` 才有），按本地显示。

### 7.5 真机记录（产品地图要求的固定格式）

本批改 `settings.tsx` 只去掉「云端 Express」一行的显示条件，取日志的代码未改；`cc-site-switch` 分支（本批叠在它之后）已有这两行的测试机1 真机通过记录。

真机记录 | erp.cc.action.computer-logs | 2026-12-16 | 6ffa02b4d | 无 | 没测到：本批只去掉云端行显示条件，取日志代码未改，不连测试机 | 同批 cc-site-switch 有测试机1 通过记录
真机记录 | cowork.cc.action.computer-logs | 2026-12-16 | 6ffa02b4d | 无 | 没测到：本批只去掉云端行显示条件，取日志代码未改，不连测试机 | 同批 cc-site-switch 有测试机1 通过记录

### 7.6 A 类进度与补查

- 已做（56a92efed）：共用层词条 `company.connect.expressLocal`（本地 Express / Local Express / Express ในเครื่อง / ローカル Express，主会话定放 pearnly_core）并重建翻译包；
  ERP「从连接添加」标签、Cowork 录入页目标与「连接本地 Express」弹窗标题、**LINE Cowork 录入选目标**（盘点时漏列，补上：`line/flow.py`，快捷按钮 17 字内）。
- CC 桌面版 `ph_code` / `profiles_empty`：查实已无代码引用（10-10 起不用配对码），用户看不到 → 归 C，不改、不发版。
- `targets/choice.py` 的「Express」只是连接没有名称时的兜底叫法，且该文件是纯规则不能用 `_()` → 归 C。
- `line/intake.py` 部署前记下的待发件判 `push` 时比旧叫法「MR.ERP / Express」：核实是本意——旧版待发件 `target` 存的就是叫法（`tests/test_cowork_line_intake.py` 1137–1150 守着），不是问题；本批改成字面量原样保留。
- 待做：CC「选择公司」与定时任务的标签，复用连接页分支的前端词条 `localExpress`（分支推上来后变基叠上）。

### 7.7 代码审查（code-review medium，0ee8b69da..HEAD）

- 已修：写入目标恒带空的 `source` 改了形状（两处既有测试失败）→ 只有本地 / 云端时才带（`shapes.target_view`、ERP `operator.book_target`）。
- 记录不改：`cc_desktop.books` 每次合成多一次按主键查电脑（有界，候选检查看耗时）；正式环境有云端连接的电脑打开对话页会调 `registerCloud`（带 `cloud_link` 的桌面版本就有这组桥动作）；
  Cowork 代录问话恒为本地（第二阶段 `pool.sources` 才有来源）；`line/intake.py` 旧待发件的比较核实是本意（见 7.6）。
