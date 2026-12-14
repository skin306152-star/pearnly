# 网页三件修复：收款读取中、取日志子菜单、切走要弹（12-14 实测 C / E / F）

来源：12-14 线上实测（生产 release-20261212-1649、CC 桌面版 1.12.27）记录 `docs/work/2026-12-14-cc-1.12.27-live-test.md`（在实测窗口分支）的问题 C、E、F；
F 即 12-10 走查 O7。分支 `pearnly/fix-web-cef`，基线 `a70570e4a`（= 开工时 origin/main）。

## C 网页收款：未收发票「读取中」不再取

**根因**
- `collection-new.js` 的 `pick_customer` 只调一次 `api_collection_open_invoices`，服务端回 `refresh: "reading"`（电脑还在读这位客户）时页面不再取，一直空着。
- 「再选同一客户」：原生 Autocomplete 选回同一个值时根本不报 change（`base_control.validate_and_set_in_model` 值相同直接返回），页面自己的 `listed` 判重也挡着，所以不重取。

**改动**（`apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/collection-new.js`）
- 回 `reading` 就过一会儿再取：3、5、8、13 秒……封顶 30 秒，最多 12 次（同 CC 引导卡 `WAIT_TRIES` / `waitDelay`），读好 / 电脑没连 / 要更新即停；换客户、换公司 / 日期、关弹窗后还在等的那一轮作废（`ticket`）。
- 再取到的行换进表格时，已勾、已填「本次收」按单号留着（读取中先列出的快照行，人可能已在填）。
- 挂原生 `awesomplete-selectcomplete`：点的那一刻记下列着的是谁，过一拍还是同一位才算「点回同一客户」→ 重取；换人仍由 change 取，正在取的不重发；失焦报的 change 仍不重取、不冲掉已填的（11-14 真机那条保护不变）。
- 服务端不改：同一客户在读时重复调用 `snapshot.request` 不重发请求（同请求号在读回 `reading`、读好落库回 `ready`）。

**同类核对**（同一个 `service.open_invoices`、同类「读取中」状态）

| 入口 | 怎么处理 reading | 结论 |
|---|---|---|
| LINE 收款 `integrations/line_collection._pick_customer` | 没有行时先三个点，读好由 `line_receipt` 叫醒接着回；等不到回「正在读取」+【刷新】 | 已处理，不改 |
| CC 引导卡 `collection/guide.invoice_options` | 带 `wait`，页面 `guide-run-card` 退避再取（上限 12 次） | 已处理，不改 |
| CC 对话工具 `collection/cc_tools._fresh_invoices` | 服务端短等 8 秒，仍在读如实说「正在读取」 | 已处理，不改 |
| 网页新建收款 | 只取一次 | **本次修** |
| 网页其它「读取中」页：ERP 公司页同步（`company.js` 实时叫醒）、Cowork 推送目标（`targets.js` 有放弃时限）、录入文件夹（`intake-folders.js` 计次） | 都有再取 / 叫醒且有上限 | 不改 |
| 收款草稿编辑弹窗 `collections.js` | 不取未收发票列表（用卡片里存的） | 不涉及 |

- LINE 有行（快照里已有）而仍在读时直接列快照、不等读好：服务端「读好前先给快照里的」原设计，本次不动。

## E 远程取日志：「最近 N 小时」子菜单点不到

**根因**：设置弹窗里的「···」菜单抬到 `--cc-z-confirm`(80) 盖过设置遮罩 `--cc-z-modal`(70)；宽屏子菜单（`menu.tsx` 的 `SubMenu` → 组件库 `SubContent`）另起弹层挂到 body，只带 `.cc-menu` 的 `--cc-z-menu`(60)，落在遮罩下面，点到遮罩弹窗就关了。ERP、Cowork 同一组件。

**改动**
- `frontend/assistant/src/components/ui/menu.tsx`：父菜单 `Content` 量出自己算好的 z-index，经 `LayerContext` 交给子菜单，`SubContent` 跟父菜单同层（组件库把内容的 z-index 抄到外层定位层）。在包装里统一做，所有子菜单一起受益，不在各处单独补 class；窄屏子菜单本来就在同一块菜单里换页，不受影响。
- 下载文件名时间统一：`pearnly_core/cc_desktop/logs.filename` 自己取站点本地时间（`frappe.utils.now_datetime()`），ERP 原来传 UTC、Cowork 传本地，两条通道不再各传各的。

**同类核对**（弹窗里再开子菜单 / 下拉）

| 位置 | 层级 | 结论 |
|---|---|---|
| 设置弹窗：Express 位置行「···」、电脑行「···」（含「取日志 ›」）、公司文件夹「···」 | 父 80 > 遮罩 70；子菜单原 60 | 子菜单只有「取日志 ›」一处，**本次修**（包装统一） |
| 设置弹窗：云端 Express「···」（`cloud-express.tsx`） | 80，无子菜单 | 不涉及 |
| 定时任务弹窗（`scheduled-tasks.tsx`，弹窗 50）里的菜单 | 60 > 50 | 正常 |
| 页面上的子菜单（头像「语言 ›」「了解更多 ›」、手机对话「…」的月份 / 分店、侧栏组「分组 / 排序 / 显示 ›」） | 不在弹窗里 | 正常；改动后跟父菜单同为 60 |
| 组件库 Popover / Select | 只在组件样例页用 | 不涉及 |
| 产品 Web（原生 Frappe Desk）弹窗里的下拉 | 原生组件 | 不是同一组件，不涉及 |

## F 切走要弹（O7）：先看过旧对话再新对话提问切走不弹

**根因**：服务端「最后在用的设备」（`attention.last_device`，留 12 小时）只在页面报「开着某段对话且看得见」时记。新打开的页面停在新对话（还没对话编号）时页面一次都不报（`attention.ts` 的 `toServer` 在没对话编号且没报过时直接返回），提问后建出对话、还没来得及报就切走，记的还是先前看过旧对话的那页；回复完成事件带旧页编号，新页按编号过滤掉不弹，桌面版心跳（`away_since` 按 `attention_device` 过滤）同样不给——所以网页没弹的两次桌面也没弹。从没看过对话的，编号为空、都给，所以 4/4 弹。

**改动**
- 页面（`frontend/assistant/src/lib/attention.ts`）：没开对话但看得见时也报一次（服务端据此记「最后在用的是这页」）；没开对话又看不见、之前也没报过，照旧不发请求。
- 服务端（`pearnly_core/assistant/attention.seen`）：看得见就记这台为最后在用（不论开没开对话）；「在看哪段」仍只记开着的对话；原来「从开着的对话切到新对话」按看不见处理补叫（`_late`）的行为保持不变。
- 桌面版联动：桥 `attention_seen` 早就在新对话时带设备编号给桌面版（`away.set_device`），桌面版心跳带的 `attention_device` 与服务端现在记的是同一页，网页推送与托盘兜底一起恢复；桌面版代码不改。

**测试**（旧代码上新测试失败、新代码通过）
- `tests/test_cc_attention.py`：`test_a_new_page_on_a_new_conversation_is_the_device_in_use`（先在页 a 看过旧对话 → 页 b 新对话看得见 → 提问 1.5 秒后切走 → 回复完成事件与心跳都给 b、不给 a）、`test_a_new_conversation_shown_counts_as_leaving_the_one_before`。
- `tests/test_assistant_ui.py`：`test_a_page_on_a_new_conversation_reports_itself_in_use`（真跑 `watchAttention`：新对话看得见报 `["", 1]` → 建出 S1 报 `["S1", 1]` → 失焦报 `["S1", 0]`，同一编号）、`test_a_hidden_page_on_a_new_conversation_sends_nothing`。

**各种先后顺序**

| 顺序 | 改前 | 改后 |
|---|---|---|
| 没看过旧对话：打开 → 新对话提问 → 切走 | 弹（编号为空都给） | 弹（记的是本页） |
| 先看过旧对话 → 重开页面 → 新对话提问 → 马上切走 | 不弹 | 弹 |
| 本页看着旧对话 → 点新对话 → 提问 → 切走 | 弹（同一页编号） | 弹 |
| 看着回完、3 秒后才切走 | 不弹（看过了） | 不弹（不变） |
| 两个 CC 标签页，切到另一个 CC 标签页 | 不弹（另一页在前台，侧栏圆点） | 不变（原设计） |

## 验证

| 层 | 内容 | 结果 |
|---|---|---|
| 单测 | `test_cc_attention`、`test_assistant_ui.AttentionPageTests`、`test_cc_mobile_overlays`、`test_cc_desktop_channel`、`test_erp_collection`、`tests/test-erp-collection-reading.cjs`（6 条，旧代码 4 条失败） | 通过 |
| 静态检查 | `check-architecture.py` PASS；`check-copy.py` 新增 / 改动 0；`check-product-map.py` 通过（无入口增删） | 通过 |
| 前端构建 | `frontend/assistant` `npm run build` | 通过 |
| 本地全闸门 | `gate.sh`（b2482a5c9） | 322 步只有「流程用例覆盖」不过（改到的 `menu.tsx` 没流程覆盖）→ 给 `cc.settings` 加 covers 后该步重跑通过 |
| 候选离线 | `cand-local.sh offline`（生产镜像 release-20261212-1649 `b27e0159…`） | LANE EXIT 0 |
| 受影响流程 | 本窗口回归实验室 `pearnly-cef-lab`，`run.py --changed --migrate --jobs 2` | 11 条流程 32/32 通过（含 erp.web.collection、erp.collection.date、cc.settings、cc.chat） |
| 代码审查 | code-review medium | 2 条小问题（`seen` 说明没跟上、缩进），已改（49fd04837） |

### 实验栈真鼠标实测（本分支构建的前端；无头 chrome-headless-shell，`Input.dispatchMouseEvent` 真鼠标事件）

| 项 | 产品 / 栈 | 做法 | 结果 |
|---|---|---|---|
| C 读取中接着取 | ERP（回归实验室 erp-new，收款员） | 收款 → 新建 → 客户框输入 → 真点下拉项；前两次「未收发票」接口改写成 `reading`（浏览器拦截） | 通过：第 3 次列出两张（1000 / 500），间隔 3.0 秒、5.0 秒，点选到列出 8.4 秒；读好后 4 秒内不再取 |
| C 点回同一客户 | 同上 | 选中框内文字重打同一客户码、真点下拉项 | 通过：重取 1 次，两张照旧列出 |
| C 失焦不冲掉 | 同上 | 真点第一行勾选框（客户框失焦） | 通过：不重取，勾上的那张带出 1000 |
| E 子菜单点得到 | ERP（erp-new 管理员） | 设置 → 连接 → 电脑行「···」→ 真鼠标悬停「取日志 ›」→ 真点「最近 6 小时」（电脑列表接口拦截成一台在线电脑） | 通过：子菜单层级 80（同父菜单，改前 60 < 遮罩 70），点的那一点最上层是菜单项；发出 `{"device":"PCD-CEF-1","hours":6}`；设置弹窗没关；行内出服务端回话（假电脑，服务端回「没有权限」，符合预期） |
| E 子菜单点得到 | Cowork（cowork-new 管理员） | 同上 | 通过：同上 |
| F 新对话页上报 | Cowork（maclab `pearnly-cef-cowork`） | 服务端先记旧页为最后在用 → 打开 /assistant（新对话）→ 失焦 → 服务端 `reply_done` | 通过：页面报 `("",1)`，服务端最后在用改成本页；回复完成事件带本页编号；桌面版心跳本页取到 1 条、旧页 0 条 |
| F 新对话页上报 | ERP（maclab `pearnly-cef-erp`） | 同上 | 通过：同上 |
| F 页面弹窗 | 两套 maclab | 推送经实时通道到页面 → 弹通知 | **没测到**：maclab 的 socketio 回站点做登录校验时 `fetch failed`（实时服务在容器里按页面来源地址回站点，maclab 只为 CC 桌面版写账链路配过，浏览器实时通道不通；服务端推送已进 Redis 房间 `user:<用户>`），页面没收到事件。页面这一半的过滤判法未改（`desktop.ts` 比 `device` 与本页编号），新的上报与服务端记录已验证 |

- 收尾：回归实验室 `pearnly-cef-lab`、maclab `pearnly-cef-cowork` / `pearnly-cef-erp` 都已删（容器、卷、网络回读 0）；maclab 配置 / 状态目录已删。
- 证据：`~/pearnly-devtools/CEF-verify.json`、`CEF-verify-e.json`、`CEF-verify-f-cowork.json`、`CEF-verify-f-erp.json`、`CEF-flows.json`、截图 `~/pearnly-devtools/CEF-shots/`。

### 共用件连带回归（`check-impact.py`）
命中 `cc-desktop`（15 个入口）、`assistant`（13 个入口）。本次对这两个共用件只改了：取日志文件名的时间（`cc_desktop/logs.filename`，两条通道同一函数）、`attention.seen` 记最后在用的设备。
- 通过：erp.page.collections（流程 erp.web.collection / erp.collection.date）、cc.assistant / shared.assistant（cc.chat、cc.settings 流程）、上面 E、F 实测。
- 没测到（与改动无关、要真电脑或真模型）：erp.cc.connect、erp.cc.write、erp.cc.masters、erp.cc.stock-void、cowork.cc.channel、cc.desktop.bridge、cc.desktop.cloud-express、cc.mrerp-login、erp.mrerp.direct、cc.operator.*、erp.cc.*（对话工具）、cowork.cc-chat.push、cowork.cc.troubleshooting、control.assistant：本次没有改它们走的代码（只动 `seen` 与日志文件名），离线单测全过；由测试机补验一并覆盖。

文案：没有新增 / 改动用户可见文案（`check-copy.py --report` 为空）。

## 需要测试机 / 真机补验

- F（实验栈没测到的弹窗一步）：浏览器网页 CC（testcowork / testerp）先看过旧对话 → 重开 → 新对话提问 → 马上切走，网页弹通知；
  测试机1 CC 桌面版（1.12.27，不用换包）连本分支服务端 + 前端：先看过旧对话 → 关掉重开 → 新对话提问 → 马上最小化，托盘弹；实验栈只能验网页一半。
- E：Windows 上真鼠标点「取日志 › 最近 6 小时」→ 出「下载日志」，下载的文件名时间是本地时间（ERP / Cowork 一致）。
- C：服务器账套刚有新单的客户，网页收款选客户 → 约 10–40 秒内列出新单。

## 状态（12-14 主会话答复）

- 补验排在合入前：F 页面弹通知、E 在 Windows 真鼠标点「最近 6 小时」并下载、C 真账套新单客户等到列出，三项在测试机 1 用真实入口跑过才算修完；「没测到」的行不带着合入。现在不推分支、不合入，工作树与分支保留。
- 取日志文件名统一成站点本地时间：主会话同意。

### 测试机 1 补验的构建与挂载（测试机空出来后由主会话安排）
前端两份产物已在本工作树构建好（`public/assistant`、`public/pearnly-app`，构建于 49fd04837 之后、源码未再改）；底座用线上同一份镜像 release-20261212-1649。

```bash
# 先在工作树里确认产物最新（源码有改动才需要）
(cd /Users/skin/pearnly/.claude/worktrees/optimistic-varahamihira-2dbb91/frontend/assistant && npm run build) && (cd /Users/skin/pearnly/.claude/worktrees/optimistic-varahamihira-2dbb91/frontend && npm run build)
# ERP、Cowork 各挂一次（只动测试租户；切域名前按规矩先问主会话）
PEARNLY_TESTENV_SRC=/Users/skin/pearnly/.claude/worktrees/optimistic-varahamihira-2dbb91 PEARNLY_TESTENV_LOCAL_SPA=1 PEARNLY_TESTENV_IMAGE=ghcr.io/skin306152-star/pearnly/frappe@sha256:b27e0159038601f50808e34bd0e63b5499939781cd13f7b2cc431a5340a84984 bash scripts/testenv.sh lab-start erp
PEARNLY_TESTENV_SRC=/Users/skin/pearnly/.claude/worktrees/optimistic-varahamihira-2dbb91 PEARNLY_TESTENV_LOCAL_SPA=1 PEARNLY_TESTENV_IMAGE=ghcr.io/skin306152-star/pearnly/frappe@sha256:b27e0159038601f50808e34bd0e63b5499939781cd13f7b2cc431a5340a84984 bash scripts/testenv.sh lab-start cowork
# 已在跑时只换源码：PEARNLY_TESTENV_SRC=/Users/skin/pearnly/.claude/worktrees/optimistic-varahamihira-2dbb91 PEARNLY_TESTENV_LOCAL_SPA=1 bash scripts/testenv.sh live <erp|cowork>
```
- 挂好后先从外部读回：`https://testerp.pearnly.com/assistant` 页面引用的 `assets/index.*.js` 与工作树 `apps/pearnly_core/pearnly_core/public/assistant/index.html` 里的同名（当前 `index.Bzsgvc7s.js`）。
- CC 桌面版 1.12.27 不用换包（F 只改服务端与网页）。
- 补验场景：
  1. F：网页 CC（testcowork、testerp 各一次）先点开一个已有对话 → 关掉重开 /assistant → 新对话提问 → 1–2 秒内切到别的窗口 → 回复完成弹系统通知；测试机1 CC 桌面版同样走一遍后最小化 → 托盘弹。
  2. E：测试机1 浏览器 / CC 桌面版 设置 → 连接 → 测试机1 那行「···」→「取日志 ›」→ 真鼠标点「最近 6 小时」→ 约 10 秒出「下载日志」→ 下载，文件名时间为站点本地时间（ERP、Cowork 各一次）。
  3. C：在挂 69EXP\TEST 的测试公司，Express 里新开一张赊销单给某客户 → 立刻在 ERP 网页 收款 → 新建 → 选这位客户 → 等到列出新单（预计 10–40 秒）；再点回同一客户能重取。
- 测完 `testenv.sh lab-stop erp` / `lab-stop cowork` 切回线上（按主会话安排）。

## 测试机 1 真实入口补验（拼车分支 `pearnly/integration-verify-1214`，由实测接手窗口执行；记录在拼车工作树 `docs/work/2026-12-14-integration-verify.md`）

被测：拼车提交 `35ff2139e`（含本分支 `345c83e57`），ERP 测试栈挂本分支前端 `index.Bzsgvc7s.js`。

| 项 | ERP | Cowork |
|---|---|---|
| E 取日志 | 通过：网页设置 → 连接 → 测试机1「···」→ 取日志 › → 真鼠标点「最近 6 小时」，子菜单在最上层，约 3 秒出「下载日志」，下载 200、zip 13654 字节，文件名本地时间 `…-20261214-1359.zip` | 通过：同步骤，约 3 秒出「下载日志」，zip 200、15771 字节，文件名本地时间 `…-20261214-1438.zip` |
| F 切走要弹（网页） | 通过 3/3（14:00:42、14:01:34、14:25:26；上午同步骤 0/2） | 通过 2/2（上午同步骤 0/2） |
| F 切走要弹（CC 桌面版最小化看托盘） | 通过 1/1：测试机1 skin3 会话里启动 CC 窗口 → 新对话提问 → 1.5 秒后最小化 → 3 秒后 companion.log「应用通知已发：reply:sesn_01DbHH…（可点）」（此前最后在用的是 Mac 网页） | 桌面版连的是 ERP，Cowork 侧同一服务端代码，未单独走 |
| C 收款读取中 | 通过：网页新开赊销 → CC 写成 IV0000052 → 收款选客户：先回 reading、页面接着取到 ready，约 2 秒列出新单；同一客户再选重取 | 不涉及（只有 ERP 有收款） |

- 观察（E）：工具把鼠标瞬移过去（没有中间移动事件）时，组件库的子菜单先收起、点到遮罩；逐步移入正常。真人鼠标都是连续移动，按组件库原生行为处理，不改。

真机记录 | erp.cc.action.computer-logs | 2026-12-14 | 35ff2139e | 测试机1（CC 桌面版 1.12.27，网页 CC testerp） | 通过 | 设置 → 连接 → 测试机1「···」→ 取日志 › 最近 6 小时 → 约 3 秒出「下载日志」，zip 200、13654 字节，文件名本地时间
真机记录 | cowork.cc.action.computer-logs | 2026-12-14 | 35ff2139e | 测试机1（CC 桌面版 1.12.27，网页 CC testcowork） | 通过 | 设置 → 连接 → 测试机1「···」→ 取日志 › 最近 6 小时 → 约 3 秒出「下载日志」，zip 200、15771 字节，文件名本地时间
- F 桌面版补查（实测接手窗口读测试机1 companion.log）：Mac 网页（testerp 测试栈）3 次都弹（14:00:42、14:01:34、14:25:26），测试机1 CC 同时段 0 条「应用通知已发：reply:…」。符合 12-04 口径「多台登录只在完成时最后在用的那台弹」（`attention.away_since`）：修复后 Mac 页报了自己的设备号，测试机桌面版不收。上午修复前桌面也同时弹，是因为服务端没记下在用设备（编号为空谁都给），与 O7 同一个根因。所以「网页弹时桌面也弹」不能当判据；桌面版托盘兜底要在测试机 CC 桌面版那一页里提问后最小化才验得到，记没测到。

真机记录 | cc.desktop.away-notify（无地图行，记录用） | 2026-12-14 | 35ff2139e | 测试机1 CC 桌面版 1.12.27（ERP） | 通过 | 先在 Mac 网页用过（最后在用是 Mac）→ 测试机 CC 窗口新对话提问 → 1.5 秒后最小化 → 3 秒后托盘通知（companion.log 应用通知已发：reply:…）；跨设备时桌面版按口径不弹，已核对日志

结论：C、E、F 在测试机 1 真实入口全部通过（ERP 与 Cowork；记录在拼车工作树 c05a0d67f）。上午「第一回为空」那一支没重现。等主会话放行后再推分支、等 GitHub 检查、合入。
