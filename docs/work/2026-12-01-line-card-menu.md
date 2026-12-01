# 需求影响评估：ERP / Cowork 的 LINE 聊天内菜单卡片与关键词

- 基线：`main = origin/main = edd4c597d`（工作树 `.claude/worktrees/line-card-menu-9f7cf4`，只读阶段未改代码）
- 状态：主会话 12-01 审定放行（Q2 不加重来词、Q3 绑定成功带卡、Q4 不画编号、Q5 DMS 本批不动；Q1 说明小字待用户定，先不画）；施工见文末「施工记录」

## 0. 需求原文与理解

用户 2026-12-01：「再看下 erp 和 cowrk 那边好像没有卡片菜单，只有副菜单，而且也没关键词触发，和 dms 一样的那种，这批一起加进来吧」。

核实后的理解（**与主会话的理解有一处出入**）：ERP、Cowork **已经有**关键词「เมนู / menu / 菜单 / メニュー」，但打了只回
**一句文字 + 原生快捷回复按钮**（不是卡片）；认不出的话回「Tap the menu to start」文字。DMS 是 **Flex 行卡**（图标 + 标题 + 说明 + 箭头，
整行可点），而且认不出的话（无会话时）直接回这张卡。所以要补的是：**把「เมนู」回的东西换成和 DMS 同款的 Flex 菜单卡，认不出的话也回卡，
关键词补上 DMS 的容错写法**；不是从零造关键词功能。

## 1. 现有同类与复用（证实，文件:行号）

### DMS（参照物）
- 关键词单一来源 `apps/pearnly_dms/pearnly_dms/line/commands.py:16-47`：
  - 菜单：`menu 菜单 選單 メニュー`（casefold 整句相等）+ 泰文前缀 `เมน` 且总长 ≤6（容错 `เมน`、`เมนB` 等打错，:22-23,:43）
  - 问候：`สวัสดี` 前缀 + `你好 您好 こんにちは hello hi` 整句 → 菜单卡前加一句欢迎语（:24,:30,:45）
  - 重来：`เริ่มใหม่ 重新开始 やり直し restart start over` → 清会话回「已重新开始…」（:20,:28,`text_router.py:42-45`）
  - 其他语言一律整句相等，不做前缀（:26-27 注释：逐问里会打姓名备注，前缀太宽会误判）
- 分发顺序 `line/text_router.py:39-110`：全局命令**先于任何状态**；菜单 / 问候**覆盖进行中会话**（放弃那一轮，收料阶段已拍的卡带过去，`menu/menu_flow.py:64-79,83-104`）；`menu` 态下单字 `1/2/5/6` = 点对应项（`menu_flow.py:58-63,112-134`）；**无会话时认不出的话 → 回菜单卡**（`text_router.py:96-100`）。
- 菜单卡 `menu/menu_cards.py:135-240`：Flex `bubble`，body 竖排：
  ```
  [头] 图标圆(menu-head) | 粗体「请选择需要的菜单」/ 灰小字「选择一项继续」
  ── 分隔线 ──
  [行] 图标圆 46px | 大号编号「1」(主题色) | 粗体标题 / 灰小字说明 | 「›」   ← 整行 action
  ... 1 客户资料(postback menu_customer) · 2 订车(postback menu_booking)
      3 进入 DMS(LIFF uri) · 4 修改账号密码(LIFF uri)（未配 LIFF 不画）
      5 报表查询(postback menu_query，花名册有查询权才画) · 6 使用手册(postback menu_manual，人人有)
  [底] 灰小字居中「随时输入 菜单 即可调出此菜单」
  ```
  每行一个主题色（`THEME_BLUE/PINK/PURPLE/GREEN/ORANGE/TEAL`，:33-38），圆角 14px、1px 边、内边 14px（:64-132）；图标是本站 `/assets/pearnly_dms/images/menu/menu-N.png`（96×96，:41-61）；`altText` = 「Pearnly DMS」。
- 什么时候发：打菜单 / 问候词、无会话时认不出的话。**加好友（follow）不发卡**，只回绑定提示文字（`line/handlers.py:80-82`）。
- 富菜单对应：富菜单 6 格与卡片同一组 postback / LIFF 动作（`menu/rich_menu.py:85-115`），卡片是富菜单的聊天内副本。
- 未绑定的人打「เมนู」：被当绑定码试 → 「绑定码无效」（`handlers.py:165-170`）；点卡片/图片 → 「请先绑定」（:142-151）。

### ERP 现状
- 富菜单 `integrations/line_menu.py:30-91`：按人（岗位 × 手机语言）挂，3×2 格：采购 `a=mode:purchase`、销售 `a=mode:sales`（postback）、盘点（uri `line_login.entry_url("/desk/pearnly-stock-count")`）、收款 `a=col&s=start`（postback）；没权限的格画锁不可点，后两格恒锁。判据 `wanted_variant`（:142-148：`integration.read` + `purchase.write / sales.write / count.write / collection.write`）。
- 打字 `integrations/handlers.py:269-291`：未绑定 → 当绑定码；无 `integration.read` → 「LINE 未开」；`MENU_WORDS`（`line_flow.py:49`：`เมนู menu 菜单 メニュー`，casefold 整句）→ `line_flow.menu`（:109-119）= 文字「Choose what to record」+ 快捷回复 买/卖/收款（**没有盘点**）；然后依次：收款中的字 → 识别后追问选物料 → 写前判定题 → 选公司/对方的搜索 → 方向词 `1/2/ซื้อ/ขาย/buy/sell/仕入/売上`（:47-48）→ 兜底「Tap the menu to start」。
- 菜单词判定**排在所有答题之前**（:276），且 `line_flow.menu` 不动会话；答题中的题由 `line_out` 在本次回复末尾重带（`line_out.py:1-8`）。
- follow：回「Send the code from the ERP page to bind」（:227-229）。

### Cowork 现状
- 富菜单 `line/menu.py:28-92`：按人挂，格：发单据进 ERP（postback `action=cowork_erp_start`）、盘点（uri `/desk/pearnly-stocktake`）、工作协调（uri `/desk/pearnly-work`）；判据 `wanted_variant`（`scope.allowed("intake")` / `stocktake.allowed` / `work.allowed`）。
- 打字 `line/handlers.py:159-189`：`MENU_WORDS`（`flow.py:38`：多一个繁体 `菜單`）且有录入权限 → `flow.menu`（:95-97）= 文字「Choose what to do」+ 一个快捷回复按钮「Send to ERP」（**没有盘点、工作协调**）；然后选账套搜索 → 出卡前答题 → 兜底「Tap the menu to start」。只有盘点 / 工作协调权限的人打「เมนู」落到兜底。
- follow：回「Send the code from the Cowork page to bind」（:143-145）。

### 结论
三家都是「产品各自一份」：DMS 的卡片排版函数（`menu_icon_disc` / `menu_item`）是纯排版、不含业务，可抽共用；菜单项、权限判据、动作、关键词里的业务词（ERP 方向词、DMS 的 1/2/5/6）必须留在产品。

## 2. Frappe 原生能力

不涉及 Desk 界面。LINE 侧用 LINE 官方 Flex Message 与快捷回复（官方组件）。没有新页面、新 DocType。

## 3. 按类通用（建议方案）

- **共用层新增一件** `pearnly_core/line_ui/menu_card.py`（文件头写明「多产品共用」，纯函数无 IO）：
  - `card(alt_text, head, rows)` → Flex bubble；`row(icon_url, theme, title, action, num="", desc="")`，排版与 DMS `menu_cards.py` 逐像素同款（主题色表也搬过来）。
  - `is_menu_word(text)`：整句 casefold 的菜单词（施工时定：**不带** DMS 的 `เมน` 前缀容错——它排在答题前，会把答题中的短名称如「เมนา」吃掉；打错的写法落到兜底，照样回卡）。
- **产品各自声明**（ADR-009）：ERP `integrations/line_chat_menu.py`、Cowork `line/chat_menu.py` 的 `card(user)`——**项、顺序、动作直接取富菜单的 `wanted_variant` + `payload()` 的格子**，卡片与富菜单永远一致（一份事实源）；富菜单文件本身不改（发布内容零变化，不触发盘点相机真机行）。
- **DMS 本批不迁移**到共用件：`dms-address` 窗口正在改 `pearnly_dms` 的 LINE 入口，避免撞文件；DMS 迁到共用 `menu_card` 列为后续小项（行为零变化）。

## 4. 上下游数据

只读权限、只发回复。不写业务数据、不改会话（ERP/Cowork 现在的 `menu` 也不动会话，保持），不触 Express / CC。

## 5. 隔离与权限

- 卡片项 = 富菜单同一判据（按人，不按租户）；**没权限的项不画**（同 DMS；富菜单是画锁，卡片里画锁没有意义）。
- 点了以后的权限照旧在服务端判（`handlers._postback` 已有 `integration.read` / 各 `*.write` 检查；uri 项进网页仍走登录与页面权限）。
- 一项都没有：ERP 回现有「This account cannot send documents」，Cowork 回现有「LINE is not enabled…/ cannot send documents」（沿用现有文案）。
- 未绑定：不变（当绑定码试 / 「请先绑定」）。

## 6. 入口：网页、手机、LINE、拍照

### 卡片项
| 产品 | 项 | 动作（与富菜单同一个） | 需要 | 没权限 |
|---|---|---|---|---|
| ERP | 采购 Buy | postback `a=mode:purchase` | `purchase.write` | 不画 |
| ERP | 销售 Sell | postback `a=mode:sales` | `sales.write` | 不画 |
| ERP | 盘点 Stock count | uri `entry_url(/desk/pearnly-stock-count)` | `count.write` | 不画 |
| ERP | 收款 Collections | postback `a=col&s=start` | `collection.write` | 不画 |
| Cowork | 发单据进 ERP | postback `action=cowork_erp_start` | `scope.allowed("intake")` | 不画 |
| Cowork | 盘点 | uri `entry_url(/desk/pearnly-stocktake)` | `stocktake.allowed` | 不画 |
| Cowork | 工作协调 | uri `entry_url(/desk/pearnly-work)` | `work.allowed` | 不画 |

全部是现有富菜单的格子，**不新造功能**。ERP 卡片比现在的快捷回复多了「盘点」、Cowork 多了「盘点」「工作协调」——这是向富菜单对齐，不是新功能。

### 关键词（建议）
| 词 | ERP | Cowork | 说明 |
|---|---|---|---|
| `เมนู menu 菜单 菜單 選單 メニュー`（整句） | 回卡片 | 回卡片 | 打错的 `เมน` 等落到兜底，同样回卡 |
| 认不出的话（兜底） | 回卡片（替换「Tap the menu to start」） | 同左 | 同 DMS 无会话时的做法 |
| ERP 方向词 `1/2/ซื้อ/ขาย/…` | 不变 | — | 已有 |
| `สวัสดี / hello / 你好…` 问候 | 不单独做 | 不单独做 | 兜底已回卡片，效果相同，免得问候前缀抢答题中的名称（如供应商「สวัสดีมาร์ท」） |
| `เริ่มใหม่` 等重来词 | 见问题 Q2 | 见问题 Q2 | ERP/Cowork 会话里有识别后待答的题，清会话会让卡片失联 |
| 数字选项（DMS 菜单态的 1/2/5/6） | 不做 | 不做 | 卡片不画编号；ERP 已有 1/2；数字会和答题里的「打编号」相撞 |

**答题中不误触发**：菜单词位置保持现状（ERP `handlers.py:276`、Cowork `handlers.py:177` 已在答题之前，整句匹配），不显示卡片以外的副作用、不动会话；卡片发出后答题由 ERP `line_out` / Cowork `ask.reattach` 在同一次回复末尾重带那道题，用户继续答即可。兜底回卡片只在**所有答题处理器都没认领**之后发生，答案文字到不了兜底。发图片 / 文件路径不变。

### 主动发卡时机（建议）
1. 打菜单词：是（替换现在的文字+快捷回复）。
2. 认不出的话：是（替换「Tap the menu to start」，同 DMS）。
3. 加好友首条：**否**——此时还没绑定，卡片上每项点了都是「请先绑定」，同 DMS（follow 只回绑定提示）。
4. 绑定成功那条回执：**建议是**（「已绑定 XX」+ 卡片，同一次免费 reply）——这是第一个能用卡片的时刻。DMS 没有这条，列为问题 Q3。
5. 定时群发：不做（memory `line-oa-no-scheduled-broadcast`）。
6. 「请先选择类型」（ERP 未选方向就发文件，`line_flow.not_ready`）：保持快捷回复不变（流程内的追问，不是菜单）。

## 7. 共用件与连带回归

- 新共用件 `line-menu-card`（`pearnly_core/line_ui/menu_card.py`）登记进 `scripts/impact/shared-parts.toml`，entries：`erp.line.chat`、`cowork.line.chat`（新增 `erp.line.menu-card` / `cowork.line.menu-card` 两行产品地图）。
- 改到 ERP `handlers.py` / Cowork `handlers.py` 会命中现有 `line` 共用件的影响清单（erp/cowork/dms 的 LINE 各入口）；**不改** `pearnly_core/line.py`、`line_lane`、`line_session`、`line_surfaces`、富菜单发布（卡片不需要发布到 LINE，随回复发出）。
- 与其他窗口：`frozen-col-fix` 改 `pearnly_core` 的 css/js，`dms-address` 改 `pearnly_dms`，本任务都不碰。
- 「LINE 连发按用户排队」：本改动在 webhook 处理器内部，走现有 `line.batch` / `line_out` 出口，不改排队。

## 8. 存储与成本

- 全部是 **reply**（免费），不新增 push，不新增识别调用，不新增 LINE API 调用（卡片不需发布）。
- 图标：每产品 4 / 3 个 96×96 PNG，从现有富菜单格子渲染脚本（`scripts/render-line-menu-tiles.py`、`render-cowork-line-menu-tiles.py`）同一套图标画出，随 app 静态资源走（同 DMS 用本站 `get_url()`）。

## 9. 删除、作废、追溯

不涉及数据。旧的快捷回复版 `menu()` 文字「Choose what to record / Choose what to do」改作卡片头部标题（见 10），`not_ready` 仍用快捷回复，函数保留。

## 10. 文案与官方 UI

- **零新增文案（建议方案）**：卡片项标题复用富菜单 label（`Buy`、`Sell`、`Stock count`、`Collections`、`Send documents to ERP`、`Task Management`，四语已有）；头部标题复用 `Choose what to record`（ERP）/ `Choose what to do`（Cowork）；`altText` 复用 `ERP menu` / `Cowork menu`（已有）。
- **不画** DMS 那种每项灰色说明小字、底部「随时输入 菜单…」提示（界面文案规矩：不写提示/说明）——若要和 DMS 完全一样就需新增约 9 条 × 4 语，列为问题 Q1。
- **改已有文案的用法**：「Tap the menu to start」在兜底处不再出现（被卡片替换），文案本身不改、不删（Cowork 别处是否还用待施工时核）。按规矩列给用户看。
- 样式：沿用 DMS 行卡排版与主题色；ERP / Cowork 的行颜色取各自富菜单格子的强调色（渲染脚本里的 accent），保持与底部菜单一致。

## 11. 测试与验收

- 单测：共用 `menu_card`（结构、无权限项不画、label ≤20、altText）、`is_menu_word`（容错 + 答题词不误判）；ERP `test_line_intake.py`、Cowork 对应测试补：菜单词回卡、兜底回卡、按权限的项、答题中打菜单词后题仍被重带、绑定成功带卡（若 Q3 同意）。
- 闸门：`check-architecture` / `check-copy` / `check-product-map` / `check-impact` / 全闸门；候选三车道 offline / flow / snapshot（改了 pearnly_core）；受影响流程 `erp.line.*`、`cowork.line.*`。
- 产品地图：新增 `erp.line.menu-card`、`cowork.line.menu-card` 两行，同一提交。
- 真机（三星，testerp / testcowork 测试官方号，测试账号，不碰真实绑定）：打「เมนู」「เมน」见卡、各项点击去向、无盘点权限账号不见盘点项、答题中打「เมนู」后题还在、认不出的话见卡、泰/英/中/日各看一眼。约 20 分钟，需先问主会话排测试机/三星。
- 证据分层：实现 / 本地测试 / 真机分别报告。

## 12. 要问用户 / 主会话定的点（每题附建议）

- **Q1 卡片文字**：A 只放标题（零新增文案，**建议**）；B 和 DMS 完全一样带每项说明小字 + 底部「随时输入 菜单」提示（新增约 9 条 × 4 语，要先给用户过目）。
- **Q2 「เริ่มใหม่ / 重新开始 / restart」**：A 不加（**建议**，ERP/Cowork 每步已有「取消」按钮）；B 当菜单词用（只回卡片、不清会话）；C 像 DMS 一样清会话（会丢识别后待答的题，不建议）。
- **Q3 绑定成功回执带卡片**：A 带（**建议**，一次 reply 免费，第一时间看到能做什么）；B 不带（同 DMS）。
- **Q4 卡片编号**：A 不画编号（**建议**）；B 照 DMS 画 1/2/3…（ERP 打「3/4」打不开网页项，号码与答题「打编号」相撞）。
- **Q5 DMS 迁到共用 menu_card**：A 本批不动 DMS、后续单独小项（**建议**，避开 dms-address）；B 本批一起（要等 dms-address 合入后再改）。

## 13. 工作量与排期（机器耗时）

- 写代码：共用件 + 两产品接入 + 图标渲染 + 测试 + 产品地图/共用件登记 ≈ 1.5 小时。
- 机器跑：全闸门 ≈ 15 分钟；候选三车道 ≈ 40–60 分钟（可与 code-review medium 并行）；受影响流程 ≈ 15 分钟。
- 等真机：≈ 20 分钟实测 + 排队时间（取决于测试机 / 三星占用）。
- 合计：放行后约 **3–3.5 小时**到「可合入」。能否赶上今天这批：若下午放行、部署在今晚，**可以赶上**；若这批要在 3 小时内部署，则赶不上，需如实顺延到下一批。

## 施工记录（第二阶段）

- 分支 `pearnly/line-card-menu`，基线 `origin/main = edd4c597d`。
- 新增：`pearnly_core/line_ui/menu_card.py`（共用版式 + 菜单词）、ERP `integrations/line_chat_menu.py`、Cowork `line/chat_menu.py`、
  两产品 `public/images/line-menu/card/*.png`（`scripts/render-line-menu-card-icons.py` 从富菜单格子裁出）。
- 改动：ERP `integrations/handlers.py`（菜单词 / 兜底 / 绑定成功回卡）、`line_flow.py`（删 `MENU_WORDS`，`menu()` 只留给「请先选择类型」）；
  Cowork `line/handlers.py`（同上；贴图等非文字仍回原句）、`line/flow.py`（删 `MENU_WORDS` 与 `menu()`）。
- 登记：共用件 `line-menu-card`（`scripts/impact/shared-parts.toml`，入口 erp.line.chat / cowork.line.chat，真机步骤已补）；产品地图 erp / cowork 的 `line.message.text` 两行补说明与测试引用。
- 测试：`tests/test_line_menu_card.py`（新，Development checks 新步骤）；ERP `test_line_intake.py` 新 `MenuCard` 类与答题中两条；Cowork `tests/test_cowork_line_intake.py` 新 8 条。
- 文案：零新增、零改动（`check-copy`：新增 0 · 改动 0）。「Tap the menu to start」只剩无项账号与非文字消息时出现。
- code-review medium：3 条（前缀容错抢答题 important、Cowork 贴图回卡 nit、图标缓存版本 nit），均已修并补测试。

### 第二版（12-01 主会话转用户口径）

- 用户：「文字加小按钮取消掉吧，以后副菜单和卡片菜单要同步更新」。
- 卡片默认画说明：标题、说明小字直接用富菜单每格已有的四语词条；底部加一句「Type menu to bring up this menu any time」
  （共用层术语表新增 1 条，四语与 DMS `dms.card.TXT_MENU_HINT` 同字）。之前给用户看的新写说明草稿作废。
- 「文字 + 快捷回复」的菜单回法彻底去掉：ERP「เมนู」与「请先选择类型」（还没选类型就发文件、方向已失效的旧按钮）都回菜单卡，后者卡片标题为
  「Choose a type first」；Cowork 原来的 `flow.menu()` 已删。答题选项等流程里的快捷回复不动。
- 同一份声明：每格标题 / 说明词条（`TEXT`）挪进富菜单模块，两个格子渲染脚本改读它（`scripts/line_menu_text.py`），并写 `tiles/text.json`；
  卡片读同一份。重画格子图时发现 7 张格子是旧文案画的（ERP 泰文采购 / 销售 / 盘点，Cowork 泰 / 中发单据 / 盘点），已按现词条重画——
  **部署时富菜单会按新图重新发布**（部署 surfaces 步骤自动，LINE 控制台不用手动）。
- 自动检查 `tests/test_line_menu_card.py` 的 `RichMenuAndCardStayInStep`：声明的格与词条一致且四语齐、格子图按当前声明与词条画过、
  卡片不另写项 / 文字、渲染脚本读声明；ADR-009 记了一段。
- 后续项：DMS 的菜单卡（`pearnly_dms/menu/menu_cards.py`）与富菜单（`menu/rich_menu.py`）收进同一机制（共用 `menu_card` + 同一份声明 + 同一条检查）。

#### 文案清单（新增 / 不再出现 / 仍保留的出口）

| 类别 | msgid | 中文 | 泰文 | 说明 |
|---|---|---|---|---|
| 新增 | Type menu to bring up this menu any time | 随时输入 菜单 即可调出此菜单 | พิมพ์ เมนู เพื่อเรียกเมนูนี้ได้ตลอดเวลา | 卡片底部一句，与 DMS 同字；日文 いつでも メニュー と入力するとこのメニューを表示します |
| 用法改变（文字不改） | Choose what to record | 请选择要录入的类型 | กรุณาเลือกประเภทที่ต้องการบันทึก | 原「เมนู」回的问话 → ERP 卡片标题 |
| 用法改变（文字不改） | Choose what to do | 选择操作 | เลือกสิ่งที่ต้องการทำ | 原 Cowork「เมนู」回的问话 → Cowork 卡片标题 |
| 用法改变（文字不改） | Choose a type first | 请先选择类型 | กรุณาเลือกประเภทก่อน | 原文字 + 快捷回复 → ERP 卡片标题 |
| 仍有出口 | Tap the menu to start | 请点击下方菜单开始 | กรุณากดเมนูด้านล่างเพื่อเริ่มต้น | 只剩：账号一项菜单都没有时打字；Cowork 发贴图等非文字 |
| 删除词条 | 无 | | | 被删的快捷回复菜单用到的词（Buy / Sell / Collections / Send to ERP）仍是富菜单按钮与卡片标题在用 |

#### 富菜单格子图重画清单（改用户看得见的已有字，等用户过目）

格子图是按旧词条画的、词条后来改过没重画；这次按**现有词条**重画，文字与聊天菜单卡同一份声明。只有下表 7 张变了，其余格子（含英文、日文全部）重画后逐字节不变。
重画前后对照图：`~/pearnly-devtools/handoff-1201/line-card-menu-tiles/before-after.png`（左旧右新，自上而下与下表同序）；单张在同目录 `before/`、`after/`。
单独一个提交（「重画格子图」）。注意：单独回退它会让走样检查变红（检查就是拦「图与词条不一致」）；用户若不同意新字，做法是把词条改回旧字再重画，同时卡片也跟着变回。

| 产品 | 格 | 语言 | 图上旧字（标题 / 说明） | 词条现字（标题 / 说明） |
|---|---|---|---|---|
| Cowork | 发单据进 ERP | 泰 | ส่งเอกสารเข้า ERP / อัปโหลด · ตรวจสอบ · เลือกปลายทาง | ส่งเอกสารเข้า ERP / อัปโหลด · ตรวจทาน · เลือกปลายทาง |
| Cowork | 发单据进 ERP | 中 | 发单据进 ERP / 上传 · 复核 · 选目标 | 发送单据至 ERP / 上传 · 复核 · 选择目标 |
| Cowork | 库存盘点 | 泰 | ตรวจนับสต็อก / สแกนบาร์โค้ด · บันทึกจำนวน | ตรวจนับสินค้า / สแกนบาร์โค้ด · บันทึกจำนวน |
| Cowork | 库存盘点 | 中 | 库存盘点 / 扫码 · 记数量 | 库存盘点 / 扫描条码 · 记录数量 |
| ERP | 采购 | 泰 | บันทึกซื้อ / รับเอกสารและเพิ่มสินค้าเข้าสต๊อก | บันทึกการซื้อ / รับเอกสารและรับสินค้าเข้าสต็อก |
| ERP | 销售 | 泰 | บันทึกขาย / ออกเอกสารและตัดสินค้าออกจากสต๊อก | บันทึกการขาย / ออกเอกสารและตัดสินค้าออกจากสต็อก |
| ERP | 盘点 | 泰 | ตรวจนับสต็อก / นับสินค้าคงคลังผ่านหน้าเว็บ | ตรวจนับสต็อก / ตรวจนับสินค้าผ่านหน้าเว็บ |

顺带发现（未改）：同一个 msgid「Stock count」泰文在 ERP 词条是「ตรวจนับสต็อก」、Cowork 是「ตรวจนับสินค้า」，两产品叫法不一（存量）。

#### 底部一句（新增，四语）

| 语言 | 文字 |
|---|---|
| 中 | 随时输入 菜单 即可调出此菜单 |
| 泰 | พิมพ์ เมนู เพื่อเรียกเมนูนี้ได้ตลอดเวลา |
| 英 | Type menu to bring up this menu any time |
| 日 | いつでも メニュー と入力するとこのメニューを表示します |

四语与 DMS 菜单卡 `dms.card.TXT_MENU_HINT` 同字。

## 上线影响

- 部署时 `deploy-run.sh` 的 surfaces 步骤会发现 ERP、Cowork 富菜单内容散列变了（7 张格子图），对**每个装了 ERP 或 Cowork 且已发布过富菜单的租户 LINE 频道**
  重新发布全部菜单（ERP 每频道 4 语 × 15 组合、Cowork 4 语 × 7 组合；首次发布级别耗时，ERP 约 2–3 分钟 / 频道），并把已绑定用户重挂到新菜单。
  涉及频道即生产上所有 ERP 租户与 Cowork 租户的 Messaging API 频道（含 testerp / testcowork 测试频道）；DMS 频道不变。具体清单以部署
  `--dry-run` 的 surfaces 计划输出为准。LINE 控制台无需手动操作。
- 聊天菜单卡本身不需要发布（随回复发出），只是新代码上线即生效；不增 push、不增识别调用。
- 部署前核对要重发布的频道：跑 `scripts/production/deploy.sh --dry-run`，输出里「站外 LINE 表面预览」逐产品、逐站列出「无变化」或
  「部署时会发布 N 套（每套图与文字改了什么）」，这就是本批会重发布富菜单的频道清单；正式部署时 deploy-run.sh 激活前同样跑一遍，没跑成即部署失败。
- 测试官方号：用户 12-01 授权（「发」），真机窗口在测试环境对 testerp / testcowork 两个测试站点各发布一次（`line_surfaces sync --site`），
  之后正式部署时这两个站点显示「一致」不再重发。

## 真机清单（三星，testerp / testcowork 测试官方号，测试账号；由真机窗口执行）

被测提交：本分支推送后的头提交。每行记「通过 / 不通过 / 没测到（原因）」。

| # | 入口 | 步骤 | 应有结果 |
|---|---|---|---|
| 1 | ERP 菜单词 | 已绑定、有采购 / 销售 / 盘点 / 收款岗位的测试账号打「เมนู」，再打「menu」「菜单」 | 回一张菜单卡（同 DMS 版式）：顶部图标 +「กรุณาเลือกเมนูที่ต้องการ / เลือกรายการเพื่อดำเนินการต่อ」，4 行（图标 + 标题 + 灰色说明 + ›），底部「พิมพ์ เมนู เพื่อเรียกเมนูนี้ได้ตลอดเวลา」；没有快捷回复小按钮 |
| 2 | ERP 卡片各项 | 逐项点：采购、销售、收款、盘点 | 采购 / 销售进上传前的选择（同点富菜单那格）；收款进收款第一步；盘点在 LINE 里打开盘点页（同富菜单盘点格） |
| 3 | ERP 按权限 | 换只有采购岗位的测试账号打「เมนู」 | 卡片只有采购一行 |
| 4 | ERP 认不出的话 | 打「ทดสอบ」、打错「เมน」 | 回菜单卡 |
| 5 | ERP 先发图 | 没选类型直接发一张图 | 回菜单卡，标题「กรุณาเลือกประเภทก่อน」；不识别、不扣费 |
| 6 | ERP 答题中 | 采购选公司那步打一个公司名的一部分；识别后在等物料题时打「x」；再打「เมนู」 | 打名称是搜索、打「x」重问那道题，都不出卡；打「เมนู」出卡，卡后那道题带按钮重新出现，点按钮能接着答 |
| 7 | ERP 绑定 / 加好友 | 测试账号解绑后删好友再加好友；发绑定码 | 加好友只回绑定提示（无卡）；绑定成功回「ผูกกับ …」+ 菜单卡（同一次回复） |
| 8 | ERP 富菜单图 | 看底部富菜单 | 采购 / 销售 / 盘点格的泰文是上表「词条现字」，与卡片同字；各格点下去与卡片同项一致 |
| 9 | Cowork 菜单词 | 已绑定、有录入 / 盘点 / 工作协调权限的测试账号打「เมนู」 | 菜单卡 3 行（发单据进 ERP / ตรวจนับสต็อก / 任务），顶部图标 + 「กรุณาเลือกเมนูที่ต้องการ」，带说明与底部一句；无快捷回复 |
| 10 | Cowork 卡片各项 | 逐项点 | 发单据进 ERP 进选目标那步；盘点、任务在 LINE 里打开对应网页 |
| 11 | Cowork 认不出 / 贴图 | 打「ทดสอบ」；发一个贴图 | 打字回菜单卡；贴图回原来那句「กรุณากดเมนูด้านล่างเพื่อเริ่มต้น」 |
| 12 | Cowork 答题中 | 识别后在等存货题时打「x」，再打「เมนู」 | 「x」交给答题，不出卡；「เมนู」出卡，卡后题重新出现 |
| 13 | Cowork 绑定 / 加好友 | 同第 7 行 | 同第 7 行 |
| 14 | Cowork 富菜单图 | 看底部富菜单（泰 / 中各一次：手机切中文） | 与 ERP 同样式（白底细描边、彩色方块图标、无整格底色）；盘点泰文 ตรวจนับสต็อก；文字与卡片同字 |
| 15 | erp.scan.line.stocktake.liff-camera | ERP-TEST 富菜单「盘点」→ 打开一份 → 开始盘点 → 相机 | LIFF 弹原生相机授权后有画面、读出码（产品地图真机行，按固定格式记一行「真机记录 \| …」） |
| 16 | cowork.scan.line.stocktake.liff-camera | Cowork-test 富菜单「库存盘点」→ 打开一份 → 开始盘点 → 相机 | 同上（固定格式记一行） |

真机记录按产品地图固定格式写进本文件：`真机记录 | <行 id> | <日期> | <被测提交 SHA> | <设备> | <结果> | <步骤与看到的>`。

### 第三版（12-01 14:35 用户看了格子前后对比与三个测试官方号截图后定）

用户原话：「盘点叫法两边统一成 ตรวจนับสต็อก。另外cowork的菜单图标感觉和其它两个不一致，好像有底色，其它两个没有底色，做到一样吧，修改cowork的样式，卡片菜单做成dms样式」。

1. 盘点泰文统一：Cowork 术语表无 key 的「Stock count」泰文 ตรวจนับสินค้า → **ตรวจนับสต็อก**（与 ERP 同）。权威语言中文未变，check-copy 记为「译文改动 1」，按规则不需登记 copy-approved。
   影响面：Cowork 里所有 `_("Stock count")` 都变（富菜单格、卡片、盘点网页标题等）。CC 引导步骤的带 key 词条 `guide.step.stocktake.count`
   在 ERP、Cowork 泰文都还是 ตรวจนับสินค้า，没改（不是菜单）——要不要一起统一由主会话 / 用户定。
2. Cowork 富菜单格子改成与 ERP 同一套画法：两个渲染脚本合成一个（`scripts/render-line-menu-tiles.py` + 共用画法 `scripts/line_menu_tiles.py`），
   删掉 Cowork 自己那套（`render-cowork-line-menu-tiles.py` 与它的旧菜单原图）。白底细描边、彩色圆角方块里白线图标、彩色标题、灰说明，锁格同 ERP；
   盘点图标、颜色与 ERP 同一个。每格颜色进同一份声明（富菜单模块 `COLORS`），格子与卡片都读它。ERP 格子图重画后逐字节不变。
   Cowork 菜单拼图底色 `#F8F9FD` → `#FAF9FC`（同格子底色）。Cowork 全部 12 张格子 + 锁格重画，预览：`~/pearnly-devtools/handoff-1201/line-card-menu-tiles/cowork-tiles-all-languages.png`（泰 / 中 / 英 / 日 四行）。
3. 卡片照 DMS 版式：顶部图标（与 DMS 同一张，放共用层 `pearnly_core/public/images/line-menu/menu-head.png`）+ 标题「请选择需要的菜单」+
   副标题「选择一项继续」（与 DMS 同字）；每行浅色圆底里是**彩色线条图标**（由格子图标的白线转成该格主色，`render-line-menu-card-icons.py`）、
   标题、说明、箭头，描边 / 箭头 / 圆底颜色取该格 `COLORS`；底部一句同 DMS。编号仍不画（版式留位）。
   效果图：`~/pearnly-devtools/handoff-1201/line-card-menu-tiles/card-preview.png`（ERP / Cowork × 泰 / 中；HTML 近似 LINE 排版，真机以手机为准）。
   卡片图标换了，地址缓存版本 `ICON_VERSION` 升为 2。
4. 走样检查加上 `COLORS`：卡片不得自带颜色 / 项 / 文字；两个产品的格子只能由同一个脚本画。

#### 文案清单（截至第三版，相对 main）

| 类别 | 位置 | msgid | 中文 | 泰文 | 英 / 日 |
|---|---|---|---|---|---|
| 新增 | 共用层 | Please choose a menu | 请选择需要的菜单 | กรุณาเลือกเมนูที่ต้องการ | Please choose a menu / メニューを選んでください |
| 新增 | 共用层 | Choose an item to continue | 选择一项继续 | เลือกรายการเพื่อดำเนินการต่อ | Choose an item to continue / 項目を選んで続けます |
| 新增 | 共用层 | Type menu to bring up this menu any time | 随时输入 菜单 即可调出此菜单 | พิมพ์ เมนู เพื่อเรียกเมนูนี้ได้ตลอดเวลา | 同英 / いつでも メニュー と入力するとこのメニューを表示します |
| 译文改动 | Cowork | Stock count | 库存盘点（不变） | ตรวจนับสินค้า → ตรวจนับสต็อก | 不变 |
| 删除（无出口） | ERP | Choose what to record | 请选择要录入的类型 | กรุณาเลือกประเภทที่ต้องการบันทึก | 原「เมนู」问话 / 卡片标题，已换成 DMS 同字标题 |
| 删除（无出口） | Cowork | Choose what to do | 选择操作 | เลือกสิ่งที่ต้องการทำ | 同上 |
| 用法改变 | ERP | Choose a type first | 请先选择类型 | กรุณาเลือกประเภทก่อน | 原文字 + 快捷回复 → 卡片标题 |
| 仍有出口 | ERP / Cowork | Tap the menu to start | 请点击下方菜单开始 | กรุณากดเมนูด้านล่างเพื่อเริ่มต้น | 只剩：一项菜单都没有的账号打字；Cowork 发贴图等 |

新增三条均与 DMS 菜单卡现有词条（`dms.card.TXT_MENU_PICK` / `TXT_MENU_PICK_SUB` / `TXT_MENU_HINT`）同字。

### 第四版（12-01 用户：编号加上、Cowork 第 1 格改名、盘点叫法全仓统一）

1. **编号**（用户「编号也加上吧，尽量做到统一」；主会话定口径）：编号 = 该项在富菜单里的格子位置（`FUNCTIONS` 顺序），固定不重排——
   ERP 采购 1、销售 2、盘点 3、收款 4；Cowork 采购销售录入 1、盘点 2、任务 3。看不到的项不显示、编号留空缺（只有收款岗位的人卡上是一行「4」）。
   打数字 = 点该项（同一个动作）：采购 / 销售 / 收款 / 采购销售录入走点按钮那条处理；盘点、任务这类开网页的项回只有这一行的卡，点了即开；
   没这个编号或这个账号看不到这一项 → 按认不出的话回整张卡。只认半角数字。答题中（数量、金额、编号选项等）打数字先由各答题处理器接走，不触发；
   上传前的选择做到一半（停在按钮题）时打的数字也不当编号（code-review 12-01 补；ERP 原来这时打 1 / 2 会从头重选，现在不会）。
   ERP 原来的「1 / 2」= 采购 / 销售行为不变（并进编号；没采购权限的人打「1」由原来的「此账号不能发送单据」改为回卡）。Cowork 打数字原来没有含义（落到「请点击下方菜单开始」）。
2. **Cowork 第 1 格改名**（用户「就按推荐的改吧。不要送入，录入」）：新建菜单专用词条，旧的三条（Send documents to ERP / Send to ERP /
   Upload · Review · Choose destination）只被这一格用，已删；富菜单点下去聊天里显示的字也换成新标题。

| 语言 | 标题 | 说明 |
|---|---|---|
| 泰 | บันทึกการซื้อ-ขาย | อัปโหลด · ตรวจทาน · บันทึกเข้า ERP |
| 中 | 采购销售录入 | 上传 · 复核 · 录入 ERP |
| 英 | Purchase & sales entry | Upload · Review · Record in ERP |
| 日 | 仕入・売上の入力 | アップロード · 確認 · ERP へ入力 |

   仍引用旧名的一句（未改，待定）：Cowork 还没选好就发文件时回的「Tap Send documents to ERP in the menu first / 请先点击菜单中的「发送单据至 ERP」」。
   菜单词与旧标题没有绑定（关键词只有「เมนู」等），无别名问题。
3. **盘点泰文全仓统一 ตรวจนับสต็อก**（只改作标题 / 功能名的）：共用层「Stock Count」（无 key 与 `nav.stocktake`）；Cowork `guide.business.stocktake`、
   `guide.step.stocktake.count`、`guide.step.stocktake.counts`；ERP `guide.business.stocktake`、`guide.step.stocktake.count`（加上第三版的 Cowork 无 key「Stock count」）。
   句子里的普通用词不动（如「ไม่พบรายการตรวจนับสินค้า」「งานตรวจนับสินค้านี้ปิดแล้ว」、上传盘点表、重新盘点该物料等）；CC 桌面版写进 Express 的凭证摘要
   「ตรวจนับสินค้า + 单号」是 Express 原生记法（数据），不动。拿不准、待定：Cowork 三个 DocType 名「ตรวจนับสินค้า Cowork / รายการตรวจนับสินค้า Cowork /
   งานตรวจนับสินค้า Cowork」；ERP 盘点格说明「ตรวจนับสินค้าผ่านหน้าเว็บ」。
4. 效果图 v2：`~/pearnly-devtools/handoff-1201/line-card-menu-tiles/card-preview-v2.png`、`cowork-tiles-all-languages-v2.png`。
5. 文案闸门：新增 5（含第三版 3 条）、删除 5、译文改动 8、拦截 0。

真机清单补充：

| # | 入口 | 步骤 | 应有结果 |
|---|---|---|---|
| 17 | ERP 编号 | 全岗位账号打「เมนู」；换只有收款岗位、只有销售 + 收款的账号再打 | 编号 1–4 与富菜单格子位置一致；少项时留空缺（只「4」、只「2 / 4」） |
| 18 | ERP 打数字 | 全岗位账号依次打 1、2、3、4 | 1 / 2 进采购 / 销售的选择；3 回只有盘点一行的卡、点了开盘点页；4 进收款第一步 |
| 19 | ERP 无权限编号 | 只有销售的账号打 1、4、5 | 都回整张卡（只有「2」） |
| 20 | ERP 答题中打数字 | 识别后等物料题时打 1、3；收款录金额时打数字 | 都是答案，不出卡、不跳去别的功能 |
| 21 | Cowork 编号与数字 | 打「เมนู」看 1 / 2 / 3；打 1、2、3；答题中打 1 | 编号与格子位置一致；1 进采购销售录入第一步，2 / 3 回单行卡；答题中不触发 |
| 22 | Cowork 第 1 格新名 | 看富菜单、卡片（泰 / 中）；点富菜单这一格 | 「บันทึกการซื้อ-ขาย / 采购销售录入」，说明同上表；点了聊天里显示新标题 |

### 第五版（12-01 主会话定三处待定项）

1. Cowork 未选好就发文件时的提示跟着改名：引号里的名字改为取富菜单第 1 格的标题（同一份声明 `menu.TEXT`，不再手写第二份）。
   msgid「Tap Send documents to ERP in the menu first」→「Tap {0} in the menu first」：

| 语言 | 旧 | 新（{0} = 第 1 格标题） | 实际显示 |
|---|---|---|---|
| 中 | 请先点击菜单中的「发送单据至 ERP」 | 请先点击菜单中的「{0}」 | 请先点击菜单中的「采购销售录入」 |
| 泰 | กรุณากด «ส่งเอกสารเข้า ERP» ในเมนูก่อน | กรุณากด «{0}» ในเมนูก่อน | กรุณากด «บันทึกการซื้อ-ขาย» ในเมนูก่อน |
| 英 | Tap Send documents to ERP in the menu first | Tap {0} in the menu first | Tap Purchase & sales entry in the menu first |
| 日 | 先にメニューの「書類をERPへ送信」を押してください | 先にメニューの「{0}」を押してください | 先にメニューの「仕入・売上の入力」を押してください |

2. Cowork 三个 DocType 的泰文名（只改译文，DocType 名与标识不变）：ตรวจนับสินค้า Cowork → ตรวจนับสต็อก Cowork；
   รายการตรวจนับสินค้า Cowork → รายการตรวจนับสต็อก Cowork；งานตรวจนับสินค้า Cowork → งานตรวจนับสต็อก Cowork。
3. ERP 盘点格说明「ตรวจนับสินค้าผ่านหน้าเว็บ」是句子里的普通用词，不动。

## 检查记录（推送 0d3e4cd9a 时）

- 基线：变基到 main `66ef1956a`（DMS 新客户地址那批），无冲突。推送 `0d3e4cd9a`（pre-push 公开扫描 14 个提交拦截 0）。
- 全闸门（`gate.sh`）：除「产品地图：erp / cowork.scan.line.stocktake.liff-camera 需真机记录」（等真机）外全过；中途「未加锁读后写回」两处
  （打编号时先读会话只为判断、随后同点按钮那一步自己重新读写）以 `overwrite-ok` 标注，重跑通过。
- 候选车道（生产镜像 `sha256:42503ce942f3…`，挂本提交源码）：offline、flow 通过。snapshot 两次被杀：LANE EXIT 137，停在 DMS
  `NativeSnapshotStore` 的并发用例中途、无断言失败——snapshot 实验栈 bench 容器 `mem_limit: 1g`，本机 ARM 模拟 amd64，两次都与全闸门同时跑，
  内存超限被 OOM 杀掉；DMS 窗口在同一镜像、同一 main 上单独跑通过。本分支未改 DMS。按主会话口径不豁免，单独重跑结果见下。
- snapshot 单独重跑（固定栈清空后新建、不叠其他重活）：LANE EXIT 0（6 组）。
- GitHub（0d3e4cd9a）：candidate、flows 通过；architecture-and-offline 只红「Product map gate」，内容只有上述两行真机记录。

## 真机结果（0d3e4cd9a，12-01 15:12–15:46，真机窗口，三星 SM-A146P）

全文与截图：`~/pearnly-devtools/handoff-1201/LINE卡片菜单-真机结果.md`、`~/pearnly-devtools/handoff-1201/line-card-device/`。
测试官方号 ERP-TEST、Cowork-test 的富菜单已按用户授权单站点发布为新图。

- 通过：1–4、8–11、14、16–20、22。
- 第 6 行不通过：停在上传前「选供应商」这类按钮题时打「เมนู」，出卡后那道题没有重新出现（识别后的题会重带，上传前那几步原来不在重带范围）。
  已修（本提交）：打菜单词或认不出的话回卡时，若停在上传前某一步，卡后把这一步连按钮再问一遍、不写会话（ERP `line_flow.ask_again`，
  Cowork 同类 `flow.ask_again`）；单测钉住。待真机复测。随后打「1」被当作供应商关键字搜索——那一步本来就是打字找供应商，是预期。
- 第 5 行没测到：类型选过后 30 分钟内连发都按这组选择继续（用户 09-25 口径「同一组选择可以连发多张」），卡片上的「取消」只取消那张单；
  造「没选类型」：在上传前某一步点快捷回复里的「取消」（清掉这组选择），或等 30 分钟会话过期，再发图。待真机复测。
- 第 15 行（ERP 盘点相机）：授权与画面通过、读码没测到——按产品地图口径不能记「部分」，待真机补测读码。
- 第 7、13 行（绑定 / 加好友）没测到：三星绑的是用户本人账号，按「不碰真实 LINE 绑定」不解绑；绑定回执带卡有单测。
- 第 12、21 行答题中部分没测到：testcowork 副本未配识别路线；同一逻辑在 ERP 第 6、20 行已测。
- 附注（待主会话定）：ERP 富菜单「收款」点下去聊天里显示「รับชำระหนี้」（富菜单按钮自己的词条），卡片标题是「บันทึกรับชำระ」；
  采购 / 销售点下去显示「ซื้อ / ขาย」也同理。

真机记录 | cowork.scan.line.stocktake.liff-camera | 2026-12-01 | 0d3e4cd9a | Samsung SM-A146P · LINE 内置浏览器 · testcowork 测试环境 | 通过 | Cowork-test 富菜单「库存盘点」→ 123 → 开始盘点 → 扫码 → LINE 原生相机授权「仅允许本次」→ 画面 → 扫测试机屏幕 Code128 P-0004 → 认出 ข้าวหอมมะลิ ตราฉัตร 5 กก.；未录数

### 答题中调出菜单卡：所有「等用户答」的状态逐一核对（主会话 12-01 要求按类修）

规则：答题中打菜单词（或认不出的话落到兜底）回菜单卡时，卡后把当前这道题重新出一次（同一次回复），会话不变；答题中打数字仍由答题接走。

| 产品 | 等答的状态 | 会话 | 卡后重出 | 测试 |
|---|---|---|---|---|
| ERP | 上传前：手动 / 识别、公司、供应商 / 客户、已付、付款方式 | `erp_intake`（未选完） | `line_flow.ask_again`（不写会话） | `Flow.test_the_menu_card_while_an_upload_step_waits_asks_that_step_again` |
| ERP | 识别后：物料 / 仓库题 | `erp_intake.items` | `line_out` 统一出口重带（原有） | `LineItems.test_the_menu_word_while_a_question_waits_shows_the_card_then_the_question_again` |
| ERP | 识别后：写前判定题 | `erp_intake.precheck_ask` | 同上（原有） | `LineItems` 写前判定用例 |
| ERP | 收款各步：公司、日期、账本、菜单、客户、发票、方式、金额、逐张、凭证、确认卡 | `erp_collection` | `line_collection.ask_again`（同点旧步骤按钮那条现有处理；确认卡、方式会重出一张） | `tests/test_erp_collection_line.py::test_ask_again_gives_the_current_step_for_the_menu_card_without_sending`、`MenuCard.test_the_menu_card_during_a_collection_is_followed_by_that_step` |
| ERP | 收款「再加一种方式」「分摊」 | `erp_collection` | **不重出**：这两步可能要等电脑读数据（用这次回复令牌接着回），拼不进菜单卡那次回复；点菜单「收款」或直接打字照常接着走 | — |
| Cowork | 上传前：目标、账套、进销项、付款方式、服务 / 存货 | `cowork_intake`（未选完） | `flow.ask_again`（只读：不写会话；账套目录还没读到时不重问，不请电脑读、不起等结果） | `test_ask_again_repeats_the_waiting_step_without_writing_the_session`、`test_the_menu_card_is_followed_by_the_waiting_upload_step` |
| Cowork | 识别后：按行追问存货、写前判定题 | 会话 `tickets / items / precheck_ask` | `ask.reattach`（原有） | 原有用例 |

上传前那几步与收款之外，ERP / Cowork 的 LINE 没有别的「等打字答」的状态（盘点、任务都在网页里）。

### 真机清单补充（第 6 行按类修后）

| # | 入口 | 步骤 | 应有结果 |
|---|---|---|---|
| 23 | ERP 收款答题中调出菜单卡 | 只用测试账套（NLTTEST 等，可写测试收款单）：富菜单「收款」→ 选公司 → 在「输入客户编号或名称」那步打「เมนู」；再进到「选择收款方式」那步打「เมนู」；点重出的按钮接着完成到确认卡并保存 | 每次都是菜单卡在前、当前这一步连按钮在后（同一次回复），会话不变，能接着完成收款。「再加一种方式 / 分摊」两步打「เมนู」只出卡、不重出那一步（预期，见核对表） |
| 6' | 上传前各步复测 | ERP 采购选供应商那步、Cowork 选目标那步各打「เมนู」 | 卡后那一步连按钮重出，点了能接着答 |

### 待用户定：富菜单点下去聊天里显示的字（主会话已拿去问用户，答复前不动）

ERP 富菜单点下去，聊天里显示的是富菜单按钮自己的词条（`line_menu.LABELS`），与格子图 / 卡片标题（`line_menu.TEXT`）不同字；
Cowork 第 1 格 12-01 起已改为显示标题。拟改为 ERP 也显示格子 / 卡片标题（同一份声明）：

| 格 | 语言 | 现在显示 | 拟改为（= 格子 / 卡片标题） |
|---|---|---|---|
| 采购 | 泰 / 中 / 英 / 日 | ซื้อ / 采购 / Buy / 仕入 | บันทึกการซื้อ / 采购录入 / Record purchases / 仕入入力 |
| 销售 | 泰 / 中 / 英 / 日 | ขาย / 销售 / Sell / 売上 | บันทึกการขาย / 销售录入 / Record sales / 売上入力 |
| 收款 | 泰 / 中 / 英 / 日 | รับชำระหนี้ / 收款 / Collections / 入金 | บันทึกรับชำระ / 收款录入 / Record collections / 入金入力 |
| 盘点 | — | 打开网页，聊天里不显示字 | 不变 |

服务端：富菜单点下去发来的是按钮数据（`a=mode:purchase` / `a=mode:sales` / `a=col&s=start`），显示的字只是聊天里的回显、服务端不读它，
所以改了不影响识别；手机上缓存的旧菜单发来的也是同样的按钮数据。用户手打的「ซื้อ / ขาย / 仕入 / 売上 / buy / sell」等方向词继续认（`line_flow.DIRECTION_WORDS` 不动）。
改法若用户同意：显示字取 `TEXT` 标题（同 Cowork 第 1 格）；`LABELS` 只剩读屏用的按钮 label，或一并取标题截 20 字。

### 测试官方号的菜单会不会被线上旧代码挂回

富菜单是**按人挂**（每个已绑定用户 `user/{id}/richmenu`），频道默认菜单（未绑定的人看到的）不动。测试环境 sync 后，测试号上已绑定的人挂到新菜单；
切回线上后，线上旧代码每次收到消息核一次「这个人该挂哪套」，但它先看线上 Redis 里「已挂过」的记录（24 小时有效），记录还在就不重挂——
所以可能挂回旧图，也可能保持新图到记录过期。今晚部署后新代码按新菜单再核，结果都一样，不需要处理。

### 富菜单点下去显示的字统一成标题（用户 12-01「统一」）

- ERP 富菜单每格点下去聊天里显示的字、按钮 label 改为这一格的标题（`line_menu.TEXT`，同格子图、卡片）：
  采购 ซื้อ → บันทึกการซื้อ（采购 → 采购录入）、销售 ขาย → บันทึกการขาย（销售 → 销售录入）、收款 รับชำระหนี้ → บันทึกรับชำระ（收款 → 收款录入），
  英 Buy / Sell / Collections → Record purchases / Record sales / Record collections，日 仕入 / 売上 / 入金 → 仕入入力 / 売上入力 / 入金入力；
  盘点是打开网页，聊天里不显示字，按钮 label 本来就是标题「ตรวจนับสต็อก / 盘点」，不变。Cowork 三格本来就是标题，不变。
- 服务端照样认旧字：点富菜单发来的是按钮数据（不变）；手打的字新旧都进同一项——每格认标题（四语）、ERP 再认旧按钮字
  （ซื้อ / ขาย / รับชำระหนี้、采购 / 销售 / 收款、Buy / Sell / Collections、仕入 / 売上 / 入金）和原有方向词，编号 1–4 照旧（`line_chat_menu.words`）。
- 走样检查：富菜单「点下去显示的字 = 声明里的标题」、菜单卡认字取同一份标题，`tests/test_line_menu_card.py`。
- 上线影响更新：ERP 富菜单内容变了（显示字），部署时 ERP 各租户频道的富菜单重新发布（本来就因格子图要重发）；Cowork 富菜单定义未变。
  测试号 ERP-TEST 需按新定义在测试环境再发布一次（仍只 `--site testerp.pearnly.com`，沿用用户对两个测试站点的授权，由真机窗口执行）。

| # | 入口 | 步骤 | 应有结果 |
|---|---|---|---|
| 24 | ERP 富菜单点下去显示的字 | 测试号按新定义再发布后，泰 / 中各点一次采购、销售、收款、盘点四格；再手打「รับชำระหนี้」「ซื้อ」 | 聊天里显示 บันทึกการซื้อ / บันทึกการขาย / บันทึกรับชำระ（中：采购录入 / 销售录入 / 收款录入），并进到对应功能；盘点打开盘点页；手打旧字同样进收款 / 采购 |
- 车道判断（按事实）：候选 flow / snapshot 两条车道的站点只装 `pearnly_dms`（`dms-flow-lab-init.py` / `dms-snapshot-lab-init.py` 的
  `SITE_APPS = {SITE: "pearnly_dms"}`），ERP / Cowork 虽挂了源码但不安装，其钩子（含 LINE 处理器）与本提交改的模块不会被加载，车道脚本也不引用它们；
  本提交只改 ERP / Cowork 的 LINE 代码、测试、文档与文案登记，所以这两条不重跑（`1c3214ae8` 上已 LANE EXIT 0）。全闸门与候选离线照跑。

### 真机补测（1c3214ae8，12-01，三星 SM-A146P；没花付费识别）

全文：`~/pearnly-devtools/handoff-1201/LINE卡片菜单-真机结果.md`「补测」节，截图 `line-card-device/r2-*.png`。

- 第 6'：通过（ERP 选供应商、Cowork 选目标打「เมนู」→ 卡在前、那一步连按钮在后，能接着答）。
- 第 5：通过（已付 / 未付那步点快捷回复「取消」后发图 → 「请先选择类型」卡，未识别）。
- 第 21：通过（Cowork 选目标时打「1」→ 整张卡，卡后选目标题重出）。
- 第 23：通过（收款「输入客户编号或名称」「选择收款方式」两步打「เมนู」→ 卡后当前步重出；做完到确认卡并保存，测试账套 69EXP\TEST，RE0000039）。
  「再加一种方式」「分摊」两步没测到（按设计这两步不重出）。
- 第 15：通过（记录如下）。`14f691514` 只改 ERP 富菜单点下去显示的字，盘点那格的动作与页面不变。
- 第 24（显示字统一）：通过（被测 a90aad1c3，产品代码同 14f691514）。ERP-TEST 按新定义 check → sync（失败 0）→ 再 check 一致，BEFORE 行存
  `~/pearnly-devtools/handoff-1201/line-card-device/erp-sync2-output.txt`。中 / 泰四格点下去显示 采购录入 / 销售录入 / 收款录入（บันทึกการซื้อ / บันทึกการขาย /
  บันทึกรับชำระ）并进到对应功能，盘点开盘点页；空闲时手打 ซื้อ、ขาย、รับชำระหนี้、2 都进对应项。收款「选公司」那步未答时手打这些字按公司搜索——答题中优先，预期。

真机记录 | erp.scan.line.stocktake.liff-camera | 2026-12-01 | 1c3214ae8 | Samsung SM-A146P · LINE 内置浏览器 · testerp 测试环境 | 通过 | ERP-TEST 卡片「3 盘点」→ LINE 内开盘点页 → QA1101 → 开始盘点 → 扫码 → LINE 原生相机授权「仅允许本次」→ 读测试机屏幕 Code128 P-000008 → 认出 QA1101-item；未录数关闭
