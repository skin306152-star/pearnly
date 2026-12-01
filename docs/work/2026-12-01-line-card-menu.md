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
