# 12-10 走查网页小修（O2 / O3·O4 / O6 / F1 / O8）

- 窗口：walk-web-fixes（主会话 local_ea4c00aa 派，12-12），分支 `pearnly/walk-web-fixes-5e2a7a`，基线 `dabac649b`（= 当时 origin/main）
- 来源：`~/pearnly-devtools/线上走查-1210.md`、`主线总表.md`「下一批」
- 部署不由本窗口执行：合入后交主会话，今晚 20:00 后统一部署

## 影响评估（五项合一，按 `templates/impact-assessment.md`）

### 0. 需求与理解

| 项 | 现象（走查） | 我的理解 | 不在范围 |
|---|---|---|---|
| O2 | 只勾「采购」的员工在采购表单供应商下拉里没有「新建供应商」 | 在单据表单里**就地新建**主档，按所在功能放行（勾了采购就能在采购单里建供应商），服务端判 | 不放开改名 / 停用 / 删除主档；不动「供应商」「客户」「物料」「仓库」主档页本身的权限 |
| O3/O4 | 同名供应商（ERP 档 + Express 档，同税号）、同名公司（总部 00000 与分店 00012）在 LINE 列表和按钮上一模一样 | 同名的几条在选择处带上能区分的信息（税号 / 分店号 / Express 编码）；网页用原生下拉第二行，LINE 只改服务端生成的列表与按钮标签（≤20 字） | 不合并重复主档（ERP 档与 Express 档是否合并另议） |
| O6 | Cowork「新建」弹窗 Express 状态已「已连接」，旁边按钮仍是「连接」 | 已连接时不再出「连接」按钮，只留状态（同类：自动录入规则弹窗同一写法） | 不改连接流程本身 |
| F1 | DMS 卡片菜单说明与富菜单不一致 | 两边读同一份声明，统一成富菜单短文字（用户已认可清单），四语同步，登记 copy-approved | 标题、顺序不动（已一致）；底栏标题「菜单」三产品不统一不在本次 |
| O8 | 7 个正式 ERP 频道各剩 82 套旧富菜单 | 查清为什么没删完并修原因；实际清理今晚部署时执行，命令与回读交主会话 | 不自己动生产 |

### 1. 现有同类与复用

- O2：就地新建全走 `entry-choice.js`（采购 / 销售表单的供应商、客户、物料行）与共用 `pearnly_core/public/desk/link.js`（其余原生 Link），是否出「新建」看 `frappe.model.can_create(doctype)`（原生 DocPerm），保存走各主档服务（`purchasing/suppliers.create_supplier` 要 `suppliers.write`、`masters/customers.create_customer` 要 `customers.manage`、`products/service.create_product` 要 `products.manage`、`inventory/warehouses` 要 `warehouses.manage`）。
  先例：物料分类「盘点岗只能建、不能改」（`products/categories.py` 的 `CREATE_CAPS`），盘点里就地建物料（`count.create_product_here`）。→ **复用这个「只能建」写法**，不新造机制。
- 原因已定位：员工勾的是菜单岗位 `ERP Menu purchase`，它对 `ERP Supplier` 只有读（`access/menu.py` CATALOG `purchase` 把 ERP Supplier 放在 readable），能力里也没有 `suppliers.write`（只给「供应商」菜单）。销售员工建客户、采购 / 销售员工建物料同样缺。
- O3/O4：LINE 端已有共用 `pearnly_core/line_ui/labels.choice_labels`（名称不同时保证按钮标签不同，名称完全相同就不强分）；`integrations/line_flow.company_rows` 已有「同名带分店号」但只用在打字找公司，点选列表 `_options("company")`、供应商 / 客户 `recent_parties`、`_searchable` 都只给名称。网页 `entry-choice.js` 第二行已显示「税号 / 分店号」，但同税号的 ERP 档与 Express 档第二行仍相同。→ **扩展现有**：加一个「同名才补区分信息」的纯函数，LINE 各处与网页下拉共用。
- O6：`cowork/public/desk/targets.js` 的 `describe / ready` 已是唯一判据；两个弹窗（`intake-choices.js`、`intake-folders.js`）各自写死 `action: {label: "Connect"}`。→ 在 `targets.js` 加一个 `action(...)` 统一派生，两处共用。
- F1：DMS 富菜单格子读 `dms.card.rich.*.title/sub`，卡片菜单读 `TXT_MENU_D1..D6`。ERP / Cowork 已是一份 `TEXT` 声明 + `tests/test_line_menu_card.py` 拦走样。→ DMS 照 ERP / Cowork 做：卡片说明改读 `dms.card.rich.*.sub`，补同类走样测试，删掉不再用的 `TXT_MENU_D*` 词条。
- O8：清理机制已有（`pearnly_core/line_surfaces/prune.py`，部署 `sync` 末尾自动删，12-03 用户授权）。

### 2. Frappe 原生能力

- O2：原生 DocPerm 的 `create`（不给 `write`）正好是「能建不能改」；前端继续用原生 `frappe.model.can_create` 判出不出「新建」，服务端主档服务按能力再判（原生 REST 写入也受 DocPerm 限制）。
- O3/O4：网页仍是原生 Autocomplete / Link 下拉的 description（第二行），不自绘。
- O6：Cowork 选择卡片是现有共用组件 `p.cowork_choice` 的 `action` 插槽，只是不传。
- F1 / O8：不涉及 UI。

### 3. 按类通用

- O2「表单里就地新建主档」全仓盘点：

| 主档 | 出现在哪些表单 | 现在谁能建 | 本次改成 |
|---|---|---|---|
| 供应商 | 采购单（网页）、LINE / CC 引导卡（`masters/guide_party`） | 「供应商」菜单 | + 采购（只建） |
| 客户 | 销售单（网页）、引导卡 | 「客户」「销售」旧角色；菜单岗位只有「客户」 | + 销售（只建） |
| 物料 | 采购 / 销售单物料行、盘点录入（已放行） | 「物料」菜单；盘点岗经盘点接口 | + 采购、销售（只建，接口照盘点那条：来由记这张单，不出期初库存格；成本格跟成本可见权） |
| 仓库 | 采购 / 销售单仓库格、库存各单 | 「仓库」菜单 | **不放开**：仓库是公司结构，接了 Express 的公司仓库读 Express（`warehouses.js` 已禁）；建议仍归「仓库」功能（见 12 表 Q1） |
| 物料分类 | 物料弹窗 | 物料、盘点（已有） | 不变 |

  收银台不新建客户（现无此入口），不涉及。Cowork 网页没有供应商 / 客户主档选择，不涉及。
- O3/O4「供应商 / 客户 / 公司选择处」：ERP LINE 采购销售选公司、选供应商 / 客户（点选列表 + 打字找），ERP LINE 收款选公司（收款选客户已带 Express 编码，不改），网页采购 / 销售表单供应商 / 客户下拉、侧栏公司切换。Cowork LINE 选的是账套（`account_search.labels` 已带位置区分），网页没有供应商选择，不涉及。DMS 不涉及。
- O6：Cowork 两个弹窗同一处改；ERP 没有这个弹窗。

### 4. 上下游数据

- 不改任何单据结构、Express 映射、CC 载荷（O2 新建的供应商 / 客户 / 物料与管理员在同一表单建的完全一样，走同一个服务函数，接了 Express 的公司照旧由 CC 按现有规则写主档）。
- O8 只影响 LINE 频道上本产品前缀、没人在用的旧菜单。

### 5. 隔离与权限

- O2 全在服务端判：新增「只建」能力码 `suppliers.create / customers.create / products.create`，主档服务的新建函数改认它，改 / 停用照旧只认原能力；菜单岗位对主档表只加原生 `create` 不加 `write`。公司隔离沿用现有 `master_access`（新建的本地档全公司共用，同管理员建的一样）。
- 反面要测：只勾采购的员工不能改 / 停用供应商（接口 403）；只勾销售的不能建供应商；只勾首页的什么都建不了。
- 不新增跨公司可见面。

### 6. 入口

- 网页电脑 / 窄屏都测。LINE：O2 不改 LINE（引导卡供应商新建本来按 `cc_guide_party` 能力，随能力码一起放行，会跑单测）；O3/O4 改 LINE 文字与按钮标签，**今天无真机，按钮实际显示「没测到」**，只能用服务端单测断言标签内容与长度。拍照、CC 对话不涉及。

### 7. 共用件与连带回归

- 会动到的共用件：`pearnly_core/line_ui/labels.py`（若区分函数放这里）、`pearnly_core/line_surfaces`（O8）、`access/rules.py`、`access/menu.py`、`access/setup.py`、`entry-choice.js`。施工后跑 `scripts/check-impact.py --files …`，清单里的入口逐个实测或写明没测到。

### 8. 存储与成本

- 不涉及：不新增数据、外部调用或固定月费。O8 反而减少频道上的菜单数。

### 9. 删除、作废、追溯

- O2 新建的主档与现有一样「停用不删」，停用权限不放给采购 / 销售员工。
- O8 只删本产品前缀、不在保留集合（当前 + 上一版 + 默认 + 绑定用户身上的）里的菜单，删完逐站回读 drift。

### 10. 文案与官方 UI

- 新增文案：无（「新建供应商」等沿用现有 `Create a new {0}`；区分信息只用税号、分店号、编码等数据，不加字）。
- 改已有文案：只有 F1（用户已认可）：DMS 卡片菜单 5 项说明改成富菜单那版（客户资料「新增和修改客户资料」、订车「建立和跟进订车单」、进入 DMS「使用后台系统」、修改账号密码「更新 DMS 登录资料」、使用手册「教程视频」，四语用富菜单已有的四语），`copy-approved.tsv` 登记 12-10 与走查报告路径。
- O6 去掉按钮，不加文字。

### 11. 测试与验收

- 单测：能力码（采购员工 has suppliers.create、无 suppliers.write）；区分函数（同名补税号 / 分店 / 编码、≤20 字、不同名不动）；DMS 卡片与富菜单说明逐字相同；O8 限额（本次没发布的频道多删）。
- 本机实验栈（线上同一镜像）+ 无头 Chrome：建一个只勾采购的员工 → 采购单下拉出「新建供应商」→ 真建出来并回读主档；同员工改供应商接口 403；只勾销售员工建客户回读；采购员工在物料行建物料回读；同名两条供应商下拉第二行不同；Cowork 新建弹窗已连接时无「连接」按钮（造一条已连接 Express 的状态）；四语、390 宽。
- 真机 LINE：今天没有，O3/O4 的 LINE 显示与 F1 卡片显示写「没测到」，部署后由走查窗口补。

### 12. 待定（交主会话）

| # | 问题 | 我的建议 | 不定的影响 |
|---|---|---|---|
| Q1 | 采购 / 销售单里的「仓库」格要不要也能就地新建仓库 | 不放开，仓库归「仓库」功能（公司结构、接 Express 的读 Express） | 放开要另做 Express 公司拦截 |
| Q2 | 采购 / 销售员工就地建物料要不要做（比供应商 / 客户多一层库存影响） | 做，只建不改、不出期初格、成本格跟成本可见权，同盘点里就地建物料一样 | 不做则 O2 只修到供应商 / 客户，物料行仍缺「新建」 |
| Q3 | O8：一次部署每频道限删 35 套是为了给同次发布留 LINE 配额（每频道每小时建 + 删 100 次）。改成「这次没在该频道发布就最多删 90 套，发布了仍 35」 | 这样改；今晚 ERP 若不重发菜单，47 套一次删完 | 不改则还要再部署 2 次才删完 |

### 13. 工作量

- O2 约 1.5h 代码 + 0.5h 实验栈；O3/O4 约 1h；O6 0.3h；F1 0.3h；O8 0.5h；闸门 + code-review + Flows 约 1h（机器）。实验栈排队按 Mac 上限。

## O8 原因（只读，已查清）

- 部署日志 `~/pearnly-devtools/deploywin-deploy-1205.log` 与 `deploy-1210.log` 的 `PRUNE` 行：每个频道每次部署只删 `PER_RUN = 35` 套（`line_surfaces/prune.py`）。12-05 部署：177 → 142（可删 117，删 35，剩 82）；走查是 12-10 13:00 读的，正是这 142 / 82。12-10 15:00 部署：142 → 107（删 35，剩 47）；12-11 只部署了 DMS，ERP 没跑。所以不是没删，是**限额太小、积压要多次部署才清完**。
- 限额本来是怕同一次部署里发布刚建了 60 套、再删就撞 LINE 每频道每小时 100 次的配额；但这两次 ERP 都**没有发布新菜单**（SUMMARY `changes: {}`），配额是空的，仍只删 35。

## 主会话审定（12-12）

- O2 / O3·O4 / O6 / F1 按评估施工。Q1 仓库不放开；Q2 物料做（只建不改、不出期初格、成本格跟成本可见权）；Q3 同意改，条件：核对 35 的依据、
  90 要在 LINE 删除接口限流内、仍只删本产品建的没被引用的、删完逐频道回读，记录里写部署后预期剩余数。
- 客户、供应商、物料三种「只建」都要在实验栈上用只勾采购、只勾销售的员工号实建再回读；LINE 真机没测到的写「没测到（原因）」；
  开实验栈、合入前先报主会话排队。

## 施工结果（分支 `pearnly/walk-web-fixes-5e2a7a`）

| 项 | 提交 | 改了什么 |
|---|---|---|
| F1 | 9b8b1d19e | `pearnly_dms/menu/menu_cards.py` 六行说明一律读 `dms.card.rich.<格>.sub`（富菜单图 `scripts/render-dms-line-menus.py` 按它画），删 `dms.card.TXT_MENU_D1–4/6` 四语与翻译包旧行；`tests/test_dms_menu_manual.py` 补「卡片说明 = 富菜单词条、旧长说明不会回来」；`copy-approved.tsv` 登记 5 行（12-10、本记录） |
| O6 | 08d3552c9 | `cowork/public/desk/targets.js` 新增 `connect_action`：状态为「已连接」不给按钮；新建弹窗、自动录入规则弹窗都改用它；`tests/test-intake-targets-online.cjs` 补用例（CI 已跑这个文件） |
| O3/O4 | ba38d5dfe、853ff1a1a | 共用纯函数 `pearnly_core/line_ui/labels.distinguish`（同名才补，只补分得开的那几项）；ERP 口径 `masters/labels.py`（公司：分店号 → 税号；供应商 / 客户：税号 → 分店号（总部记 00000）→ 账本编码 → 主档编号）；接到 `integrations/line_flow` 的选公司按钮、打字找公司、最近用过的供应商 / 客户、打字找供应商 / 客户，以及 `collection.service.companies_for`（LINE / 网页 / CC 收款选公司同一列）；`link_search.rows` 多给分店两列；网页采购 / 销售单对方下拉第二行补账本编码。`tests/test_line_choice_labels.py` 补用例与调用点核对 |
| O2 | 49d5df3e3 | 新能力 `suppliers.create` / `customers.create` / `products.create`（`access/rules.py`）；菜单岗位：采购 + 建供应商、建物料、按税号查，销售 + 建客户、建物料、按税号查（`access/menu.py`，`CREATE_ONLY` 给原生 DocPerm 只建不写，`access/setup.py`）；服务端新建函数改认 `*.create`，改 / 停用仍认原能力；只建物料的人不放期初、看不到成本的不收参考成本（`products/service.create_product`）；启动数据加 `pearnly_cost`；供应商 / 客户弹窗「新建看建权限、改看写权限」，物料弹窗按上面两条收格。新单测 `tests/test_erp_create_in_form.py`（已进 development.yml） |
| O8 | a8ebec5c0 | `line_surfaces/prune.py` 加 `PER_IDLE = 90`；`__main__.py` 部署 `sync` 把这次真发布了菜单的站点传给清理，它们的频道仍最多删 35，其余 90；`PRUNE` 行多一个 `limit`。`tests/test_line_surfaces.py` 补用例 |

### F1 追加：DMS 卡片菜单标题（用户 12-12 同意，主会话转达）

施工中发现 DMS 泰文卡片菜单与富菜单的**标题**也有两项不同（中英日一致），用户 12-12 同意统一成富菜单那一版。文案清单（只改泰文，卡片上显示的字）：

| 项 | 卡片原来 | 改成（= 富菜单） |
|---|---|---|
| 订车 | จัดทำใบจอง | จัดทำใบจองรถยนต์ |
| 修改账号密码 | บัญชีและรหัสผ่าน | เปลี่ยนบัญชีและรหัสผ่าน |

做法：卡片六行的标题与说明一样读富菜单那份 `dms.card.rich.<格>.title`（同一份声明，测试断言六行标题 = 六宫格词条）。
`dms.card.TXT_MENU_ITEM*` 不改：它还是 LINE 按钮标签（≤ 20 字，`check-line-labels.py` 拦；「เปลี่ยนบัญชีและรหัสผ่าน」23 字放不进按钮标签）、
网页 DMS 记录页「类型」列、使用手册分类卡标题的词条，这几处不在本次同意范围。`copy-approved.tsv` 登记两行（2026-12-12，本记录）。

产品地图：「单据下拉里就地新建主档」原来只有管理员能用，现在按功能放给采购 / 销售岗位，是已有入口的权限变化，不新增入口锚点，
地图不改（`check-product-map.py` 一致）。

## O8 依据与今晚部署

- 35 的依据：LINE Messaging API reference「Rate limits」表（12-12 核对）：建富菜单、删富菜单各是**每频道每小时 100 次**，超了回 429；
  35 是 12-03 我们自己定的（同一次部署发布可能新建 60 套，100 − 60 再留余量）。没发布时 90 在 100 以内，碰到 429 照旧停下、不算失败。
- 不变的保护：只删名字是本产品前缀（`pearnly-erp-`）、且不在保留集合（全部同频道站点的当前 + 上一版配置、官方号默认菜单、全部有效绑定
  用户身上挂着的）里的；正在用的一套都读不到、配置引用的不在列表里、要删的超过「总数 − 正在用」都整频道不删；删前在发布锁里重读保留集合；
  删完逐站回读 `drift()`。
- 今晚怎么执行：不需要单独命令。`scripts/production/deploy.sh` 的 surfaces 步骤跑 `python -m pearnly_core.line_surfaces sync --product erp`，
  末尾自动清理（用新镜像里的这版代码）。
- 预期剩余数（12-10 部署后读数：7 个正式频道各 107 套、正在用 60、可删 47；testerp 61、nlt 60 已干净）：
  - ERP 这次**不重发菜单**（本分支没改 ERP 富菜单的内容和图）：7 个频道各删 47 套，**各剩 60 套**（= 正在用的），`left: 0`，`limit: 90`；
  - ERP 这次**重发了菜单**（别的分支改了 ERP 富菜单）：新建 60 套、旧当前套变成「上一版」保留，可删仍 47，限 35，**各剩 107 + 60 − 35 = 132 套**、`left: 12`，下次部署删完。
- 回读：部署日志里 `LINE surfaces erp` 段的 `PRUNE` 行逐频道看 `before / after / in_use / deleted / left / limit / rate_limited`，`SUMMARY.pruned`；
  部署后 `deploy-readback.sh` 的 `line_surfaces check` 照旧核每站无漂移。
- 要单独补跑（例如部署时碰到 429 剩了一部分）：
  - 只读演练：`docker exec -w /home/frappe/frappe-bench/sites pearnly-production-erp-web-1 /home/frappe/frappe-bench/env/bin/python -m pearnly_core.line_surfaces prune --product erp`
  - 真删：同上加 `--apply`（单独跑没有发布，按 90 一次），输出的 `PRUNE` 行即回读；再跑一次不带 `--apply` 的看 `deletable` 应为 0。

## 验证（证据分层）

证据文件：本机 `~/pearnly-devtools/walk-web-fixes-1212/`（站点脚本、浏览器脚本、输出、截图）。

- **离线 / 单测**：本地按 development.yml 同名闸门 321 步全过（7a1b46db，`~/pearnly-devtools/WWF-gate-7a1b46d.log`）；只在镜像里跑的
  `test_line_surfaces`、`test_line_search_and_loading`、`test_line_lane_phase2`、`test_erp_product_category_master`、`test_erp_report_menu_roles`、
  `test_erp_admin_all_features`、`test_dms_stock_report`、`test_check_line_labels` 在线上镜像（sha256:60a09ed2…，挂本分支源码、断网一次性容器）全过。
  变基到 origin/main 809c29595（窗口①合入后，无冲突）后在 d92a64fb7 重跑同名闸门 322 步、0 失败（`~/pearnly-devtools/WWF-gate-d92a64f*.log`），
  文案 / 架构 / i18n 检查重跑通过。
- **受影响流程**（`check-impact` 列出的，本机回归实验栈 `pearnly-wwf-flows`，`scripts/flows/run.py --changed --base origin/main --migrate`）：
  第一次跑到 60 格时进程被断网打断（退出码 144、没出结果），作废；变基后在 d92a64fb7（工作树干净）整轮重跑：44 个流程 × 新旧两套数据，
  138/138 通过，耗时约 84 分钟（`~/pearnly-devtools/walk-web-fixes-1212/flows-result.json`、`flows-run2.log`）。日志里的「skip on_trash」
  是测试清理阶段对已提交单据不删的正常跳过。跑完当场 `down -v`，回读容器 / 卷 / 网络 0 残留。
- **生产镜像候选检查**：第一次推送（2a4a6e0b3）后 GitHub 候选检查失败 1 条——`tests/test_dms_entrypoints.py` 扫代码里引用的卡片键，
  把 `menu_cards.py` 注释里的 `cards.TXT_MENU_ITEM*` 当成了不存在的键 `TXT_MENU_ITEM`。改注释措辞后，本机用线上镜像（60a09ed2）跑
  完整 `ci-candidate-checks.sh offline`（`~/pearnly-devtools/cand-local.sh`）：119 组、`LANE EXIT 0`。漏在本机没先跑全套候选检查（改了共用层应先跑）。
- **本机实验栈**（`pearnly-wwf`，线上镜像 60a09ed2 + 本分支实时源码；用完 down + reset，容器 / 卷 / 网络 0 残留）：
  - O2 服务端（真站点，以员工本人身份调服务）：只勾采购的建供应商、建物料成功，回读录入人是本人；改供应商、改物料、建客户、带期初建物料被拒；
    送了参考成本也不入库（`cost_set=0`）。只勾销售的建客户、建物料成功，建供应商被拒。只勾首页的全拒。原生权限：采购对供应商、物料
    `create=1 / write=0`，仓库谁都不能建。
  - O2 网页（无头 Chrome）：
    - 采购 / 销售单对方下拉「新建」→ 填名 → 保存 → 回读：四语 × 电脑 1280 / 手机 390 共 16 格全过，下拉选项与弹窗标题四语正确，无页面报错。
    - 物料行就地新建：采购、销售 × 两种宽度 4 格全过，弹窗里没有参考成本、按台、期初。
    - 打开已有的供应商 / 客户：只读，主按钮是「关闭」。管理员不受影响（能改、看得到成本）。
  - 实测发现并修掉：原生 `frappe.model.can_write` 把「能建」也算成能写（`frappe/utils/user.py`：`can_write += can_create`），
    只建员工打开已有主档会显示成可改、物料弹窗出成本格。改由服务端启动数据 `pearnly_edit` 给「能不能改」（63b22c592），复测通过。
  - O3：网页下拉里三条同名供应商第二行分别是「税号」「税号 / 00012」「税号 · S 编码」。LINE（真站点上调 `line_flow`）：列表名称
    「… (00000 · S3341b)」「… (00000)」「… (00012)」，按钮「1. …(00000 · S3341b)」「2. …(00000)」「3. …(00012)」，都 ≤ 20 字、互不相同。
  - O4：同名公司总部 / 分店的 LINE 名称「… (00000)」「… (00012)」，按钮「…(00000)」「…(00012)」。
  - O6（Cowork 栈）：新建弹窗里 MR.ERP 已连接时显示「已连接」、没有按钮；Express 未连接 / 没有能写的电脑时显示状态 + 「连接」。四语 × 两种宽度都对。
    Express 的「已连接」要电脑上报能写的账套，探针心跳带不了，所以已连接这一态用 MR.ERP 验（同一个 `connect_action` / `describe` 判据）。
    自动录入规则弹窗只有单测覆盖（同一个函数）。
- **LINE 真机**：没测到。原因：ERP-TEST 官方号的 webhook 指向线上 testerp，本机实验栈收不到 LINE 消息；按主会话要求不改测试频道 webhook。
  `check-product-map.py` 放行（改到的 `erp.line.postback.erp`、`erp.line.manual-entry` 两行都是「手机绿」，不属于只能真机）。
  部署后由走查窗口在 ERP-TEST 上补看：选公司、选供应商按钮带分店号 / 编码；DMS 卡片菜单标题与说明和六宫格逐字一致。
- **部署、线上业务验收**：未做（部署由主会话统一执行）。
- **code-review（medium）**：4 条。修 1 条（只建物料的人不出按台格）；3 条记已知问题——采购员工能用原生接口直接建供应商、绕过税号格式
  检查（「供应商」菜单原来就有这个口子）；同名补后缀后 LINE 打字找时打全名不再算「名称完全相同」，排序可能略变；
  `tests/test-entry-choice.cjs` 改动前就是 40 条失败、不在 CI。

## 进度

- [x] 评估交主会话审定
- [x] 五项施工 + DMS 泰文标题、离线单测、架构、文案闸门
- [x] code-review medium
- [x] 本机实验栈 + 无头 Chrome 实测（已拆栈）
- [x] 变基 809c29595、同名闸门 322/0、受影响流程 138/138（已拆栈）
- [ ] 推分支、Development checks、排队合入
