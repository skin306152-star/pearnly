# 需求影响评估：CC 补齐 ERP 网页——库存类（物料、库存、仓库、四种库存单、盘点）

- 窗口：cc-erp-stock（分支 `pearnly/cc-erp-parity-stock-3750b1`，基线 main = origin/main = `9f6555c75`）
- 读代码以 `origin/pearnly/train-1130`（`97736a807`）为准；本阶段只评估、不写产品代码，交主会话审定后施工。
- 另一个窗口 cc-erp-docs 负责单据与往来，接缝约定见共享笔记「CC补齐ERP-接缝约定（单据往来×库存）.md」（对方先写，本窗口的修订已追加在文末）。
- 证据层级：本文只读了代码与文档，**没有起实验栈点页面**（页面现状以代码为证）；施工每期再按第 11 节补页面、手机与真机证据。

下文 `E/` = `apps/pearnly_erp_portal/pearnly_erp_portal/`，`C/` = `apps/pearnly_core/pearnly_core/`。

## 0. 结论（一屏版）

1. 库存类在产品地图基线里欠 **28 行**（`pearnly-inventory` 7、`products` 4、`stock-in/out/transfer/adjust` 各 3、`stock-card` 1、`stock-count` 2、`warehouses` 2），
   对应盘点 §11 的 13 行库存类动作。CC 现在有：四种库存单「新建并提交」引导（只服务端、页面没点过）、盘点引导（✅）、收发存报表导出（✅）、6 个盘点打字工具 + 1 个报表导出工具。
   **没有**：物料任何动作、库存查询 / 导出 / 期初、仓库与仓位、库存单的作废 / 删草稿 / 改草稿 / 附件 / 打印、打字开库存单、盘点的导出 / 打印 / 改记数。
2. 全部复用现有引导引擎（`C/assistant/guide/*`，form 源）和网页同一组服务函数，**不另写业务**；引擎本身不用改（`edit`、`consent` 字典、`questions`、`file` 都已有）。
3. 分 5 期，总计写码约 21–25 小时 + 机器约 9 小时 + 等人（真机 / 测试机时段）；第 1 期（库存查询 + 打字开卡 + 四单页面证据）最常用、零依赖，可马上开工。
4. 不新增识别、模型调用或固定费用。
5. 要用户定 3 件（第 12 节）：MR.ERP 公司开不开四种库存单；接了 Express 的公司在 CC 里「建仓 / 期初 / 改同步来的物料」按网页照样拒、还是 CC 里干脆不出；物料导入 / 按台导入要不要进 CC。

## 0.1 总表 / 旧盘点与代码不一致的地方

| # | 旧记录 | 代码实际 | 影响 |
|---|---|---|---|
| D1 | 盘点 §11（11-08）「库存一览 / 单品明细：在做 `erp_stock_lookup` / `erp_stock_card`（P2-1）」 | 全仓没有这两个工具（ERP 工具只有 31 个，库存相关只有 `erp_stocktake_*` 6 个与 `erp_stock_card_export`，`E/inventory/cc_tools.py:204-254`） | **库存查询在 CC 里完全没有**，归本窗口第 1 期 |
| D2 | 总表四单 MR.ERP 格「⇢MR 等 MR.ERP（开着）」 | MR.ERP 写库存单已在 11-19 做完（`E/mrerp/stock.py:1-20`、`E/mrerp/push.py:35,275-282`）；只是引导声明 `ledgers` 没写 `mrerp`（`E/inventory/cc_stock_guides.py:34-35` 等四处） | 不是「等 MR.ERP」，是「没开」；第 12 节问用户 |
| D3 | 盘点 §11「入出库：建草稿 / 改草稿」 | 网页新建库存单是「一次建单并提交」（`E/public/desk/stock-entry.js:335`，`submit: 1`），草稿只来自「按盘点结果调整物料」（`count.py` 生成）；草稿能改后提交、能删（`stock-entry.js:314,335`） | CC 不做「存草稿」，只做「处理盘点生成的草稿」 |
| D4 | 盘点 §11「仓库：建 / 改仓库、仓位」 | 接了 Express 的公司 ERP 里不许建仓（`E/inventory/warehouses.py:30,255-258`），同步来的仓名称 / 启用只认 Express（`E/express/locks.py` `LOCKED["ERP Warehouse"]`）；而 CC 引导只对接了账本的公司出（`E/express/conversation.py:94-110`，纯 ERP 公司回 `none` → 一项都不出） | CC 里建仓只对 MR.ERP 公司有意义，而 MR.ERP 写单要仓库码，ERP 手建的仓写不进（`mrerp/stock.py` `ERR_MRERP_WAREHOUSE_UNMAPPED`）→ 建议 CC 不做建仓，见第 12 节 |
| D5 | 盘点 §11「库存期初（预览 / 提交 / 模板 / 读文件）」 | 接了 Express 的公司期初一律拒「Opening stock is read from Express」（`E/inventory/opening_batch.py:72-76`） | 同 D4：CC 里只剩 MR.ERP 公司能用；建议 `cc_na` 或只对 MR.ERP 出 |
| D6 | 总表 `stock_report` ✅，但产品地图基线仍有 `erp.desk.pearnly-stock-card`（`cc_baseline.txt:69`） | 引导 `stock_card` 已在（`E/inventory/cc_guide_card.py:7`） | 第 1 期顺手补 `cc = ["erp_stock_card_export"]` 删掉这一行 |
| D7 | 任务书列的口径「一单一仓」（11-06） | 11-18 / 11-19 用户已改为**按行选仓库**（入库界面每行选仓库，盘点只留仓位），代码照新口径：物料选项码是「仓库 + 物料」（`E/inventory/stock_guide.py:124`），调拨单头一出一进 | 按 11-19 口径做，「一单一仓」作废；请主会话确认（第 12 节第 4 条） |
| D8 | 11-19 评估「单价复核改不了格子，等表单源 `edit`」 | 引擎已收表单源 `edit`（`C/assistant/guide/declaration.py:150-152`） | 第 1 期把单价改成 `auto` + 复核卡可改（只给看得到成本的人），兑现 11-19 待改项 |

## 1. 逐项现状表（库存类 28 行 + §11 对应动作）

「CC 现状」：打字 = 有对话工具能办；引导 = 菜单有卡片；无 = 都没有。

| # | 动作（ERP 网页） | 网页入口 / 服务端函数 | 权限勾选（`E/access/menu.py` CATALOG） | CC 现状 | 缺什么 |
|---|---|---|---|---|---|
| 1 | 物料列表 / 搜索 / 看 | `public/desk/products.js:396-398,687` → `products/service.py:505-529` `api_list_products/count/get/find` | 物料（`products`：`products.view`） | 无 | 只读工具 + 卡（第 3 期） |
| 2 | 物料新建（码、单位、价格、条码） | `products.js:443,455` → `service.py:517,535` `api_next_product_code/api_create_product` | 物料（`products.manage`） | 无（只有盘点里「扫到没有的码当场新建」`inventory/guide.py:23`） | 引导卡（第 3 期） |
| 3 | 物料修改 / 停用启用 | `products.js:347,695` → `service.py:542,548`；Express 同步来的锁字段 `express/locks.py` | 同上 | 无 | 引导卡，只出可改栏（第 3 期） |
| 4 | 物料导入 Excel | `products.js:663,668` → `service.py:585,624` | 同上 | 无 | 对话附件 → 同一导入函数（第 3 期，待定见第 12 节） |
| 5 | 物料分类建改 | `products.js:741-747` → `products/categories.py:147-157` | 物料、盘点 | 无（盘点新建物料可填分类文字） | 并进物料卡（第 3 期） |
| 6 | 按台管理：开关、期初台、台查询导出 | `products.js:250-312` → `inventory/serials.py:450-652` | 物料 | 无（四单引导里已能选台 / 登记台） | 只读查台 + 开关（第 4 期） |
| 7 | 库存一览 / 按物料合计 | `public/desk/inventory.js:76,129,131` → `inventory/api.py:241-251` `api_stock/api_stock_totals/api_stock_count` | 库存（`inventory.read`） | **无**（D1） | 打字查询工具 + 「库存」卡（第 1 期） |
| 8 | 库存导出 | `inventory.js:162` → `api.py:340` `api_stock_export` | 同上 | 无 | 「库存」卡导出进对话（第 1 期） |
| 9 | 库存期初（预览 / 提交 / 模板 / 读文件） | `public/desk/stock-opening.js:210-256` → `api.py:845-878` | 库存 | 无 | 见 D5，建议只对 MR.ERP 或不做（第 4 期） |
| 10 | 仓库列表 / 建 / 改、仓位（盘点用） | `public/desk/warehouses.js:41-174` → `api.py:50-55`、`masters/api.py:53`、`inventory/locations.py:56-67` | 仓库（`warehouses.read/manage`） | 无 | 改仓库 ERP 自有栏 + 仓位（第 4 期）；建仓见 D4 |
| 11 | 入 / 出 / 调拨 / 调整：新建并提交 | `stock-entry.js:335` → `api.py:64` `api_create_stock_entry(submit=1)` | 入库 / 出库 / 调拨 / 物料调整（`stock.in/out/transfer/adjust`） | 引导（`inventory/cc_stock_guides.py`，只本地 / 云端 Express）；**页面没点过**（总表 ◐ P4）；打字不能开卡 | 页面整条证据 + 打字开卡 + 单价可改（第 1 期）；MR.ERP（第 5 期） |
| 12 | 同上：列 / 看 | `stock-entry.js:260,288` → `api.py:80,100,883` | 同上 | 打字部分有：`erp_list_documents` 列写 Express 的状态（`express/cc_tools.py:874`） | 卡里「选一张单」复用同一列表函数（第 2 期） |
| 13 | 同上：作废（单张 / 批量） | `stock-entry.js:231,330` → `api.py:193` `api_void_stock_entry` | 同上 | 无 | 卡里「作废」+ 允许卡（第 2 期） |
| 14 | 同上：草稿改后提交 / 删草稿 | `stock-entry.js:314,335` → `api.py:106,181` | 同上 | 无 | 卡里「处理草稿」（第 2 期） |
| 15 | 同上：附件增删 | `stock-entry.js:163-200` → `api.py:154-164` | 同上 | 新建时可挂（`file` 步） | 已提交单补挂 / 移除（第 2 期） |
| 16 | 同上：打印（出库领料单、入库收货单） | `stock-entry.js:303-306` `p.trade.print` | 同上 | 无 | 卡里「打印」→ PDF 进对话（第 2 期；共用件 `erp-printing`） |
| 17 | 收发存报表导出 | `public/desk/stock-card.js` → `api.py:830` | 收发存（`report.*`） | 引导 ✅ + 打字 ✅ | 只差地图一行（D6） |
| 18 | 盘点：新建 / 记数 / 新建物料 / 结束 / 生成调整单 / 删除 | `public/desk/stocktake*.js` → `api.py:639-780` | 盘点（`count.*`） | 引导 ✅ + 打字 6 个 | — |
| 19 | 盘点：导出差异表、打印 | `stocktake.js:200-238` → `api.py:804` | 盘点 | 无（地图 `pearnly-stock-count.action.Print/export` 两行） | 盘点卡加两个「做什么」（第 4 期） |
| 20 | 盘点：作废 / 改一条记数、按表上传新建 | `stocktake.js:485` → `api.py:727`、`api.py:639(file_url)` | 盘点 | 无 | 同上（第 4 期） |

另：盘点打字工具「新建可在别家公司建、记数不核本对话公司」（总表审计 C7）不在本次范围，施工第 4 期动盘点卡时一并核，不另开。

## 2. 做法

### 2.1 总原则

- **引导卡为主**：每个网页菜单页对应一张卡（ADR-009：声明写在产品自己的 `GUIDES`，hooks `pearnly_guides` 追加），卡的第一题「做什么」（`action`，同盘点 / 单据卡的写法）。
  常用路径不多点一下：「做什么」用 `rule: auto` + 默认「新建」进「已定」，要别的动作点开改（四单卡沿用这一写法，不改现在的新建路径）。
- **对话为辅**：打字只做两类工具——只读查询（库存、物料、台）和「开卡」（同收款 `erp_collection_guide`，`E/collection/cc_tools.py:546-563`，调共用 `run.start(session, business, hint=)`）。
  打字不经手数量、金额，不直接写库存单 / 主档（同收款 11-16 口径）。
- **一套服务**：卡的 `confirm` 只转调网页同一个 `api_*` 函数（同 `stock_guide.confirm` → `api.api_create_stock_entry`，`E/inventory/stock_guide.py:682-704`）；权限、公司隔离、Express 锁字段、负库存规则全由服务函数判，卡上不另判。

### 2.2 按类通用件

| 通用件 | 覆盖 | 说明 |
|---|---|---|
| 四单一套（已有）`inventory/stock_guide.py` | 出库 / 调拨 / 物料调整 / 入库 | 再加「做什么」：新建（默认）/ 作废 / 处理草稿 / 打印 / 附件，四种共用一组函数，方向按 `ctx["business"]` |
| 主档卡一套（新）`products/guide.py` | 物料新建 / 修改 / 停用启用 / 分类 | 一张「物料」卡；修改时只出这件物料此刻可改的栏（Express 同步来的锁字段按 `express.locks.LOCKED` 不出题，同网页只读） |
| 只读查询一套（新）`inventory/cc_lookup.py` | 库存一览、物料、台 | 打字工具与「库存」卡的选项函数共用；服务端分页（`limit_start/limit_page_length`），不一次取全 |
| 文件进对话（已有）`card_export` 写法 | 库存导出、盘点差异表、打印 PDF | 同收发存报表引导把文件放进对话（`form_result` 的 `files`）；不新增引擎能力 |
| 开卡工具一个（新）`erp_stock_guide(business, hint)` | 四单 + 库存 + 物料 + 仓库 + 盘点 | 一个工具按 `business` 开对应卡，不为每张卡各写一个 |

### 2.3 每项归类

| 动作 | 引导卡 | 打字工具 |
|---|---|---|
| 库存查询 / 导出 | 「库存」卡：仓库、物料范围 → 结果（导出 Excel 进对话） | `erp_stock_lookup`（物料在哪个仓多少，只读） |
| 物料列 / 看 | 物料卡里选一件看（复核卡展示） | `erp_products_search`（只读） |
| 物料建 / 改 / 停用 / 分类 | 物料卡 | 开卡 |
| 物料导入 | 物料卡「导入」：模板放进对话 → 交文件 → 复核行 → 确定（同网页两步） | 开卡 |
| 按台：查台 / 开关 | 物料卡里「按台」 | `erp_serial_lookup`（只读） |
| 仓库改 / 仓位 | 「仓库」卡 | 开卡 |
| 四单新建 / 作废 / 草稿 / 附件 / 打印 | 四张现有卡加「做什么」 | 开卡；列单仍用 `erp_list_documents` |
| 盘点导出 / 打印 / 改记数 / 上传新建 | 盘点卡加「做什么」 | 现有 6 个工具 |

## 3. 已定口径逐条对照

| 口径 | 怎么满足 |
|---|---|
| 引导式为主、对话为辅 | 每个网页页一张卡；打字只查询与开卡 |
| CC 直写与代录一套 | 库存类只做直写（11-12「代录库存先不做」）；`modes: ["chat"]`，不另写代录版 |
| 写入只走卡的确定；删除 / 作废加「允许」卡、不做「始终允许」 | 作废、删草稿、停用物料、移除附件、改记数作废：`consent` 字典按「做什么」出允许卡（同盘点 `{"key":"action","in":["close","delete"]}`）；允许卡只有「拒绝 / 允许」 |
| 要人定的事用卡片问不拒绝 | 缺仓库 / 物料 / 台 / 账本科目都是卡上的题；服务拒了退回对应那一步并带服务原话（同 `stock_guide.confirm` 的 `returned`） |
| 先复核再写 | 每张写卡都有 `review`，确定前不建单（四单草稿只是字符串，`stock_guide.py` 文件头） |
| 权限按勾选功能 | 菜单 `allowed` 用 `access.guard.has(<网页同一能力>)`（物料 `products.manage`、仓库 `warehouses.manage`、库存 `inventory.read` 等），能看本公司全部；施工时离线单测核「只勾入库的人看不到出库」（`menu.capabilities` 按勾选菜单给能力，`E/access/menu.py:69-78`） |
| 界面统称「物料」 | 新词条中文一律「物料」；日文现有「商品調整」等不在本次改（改已有文案要先列清单） |
| 四语齐全 | 新词条 th/zh/en/ja 同时进 `E/i18n/messages.tsv`；允许卡问句 `guide.consent.<id>` 四语齐由 `check-cc-guides.py` 拦 |
| 图标 SVG | 用 lucide 组件；新卡复用白名单已有的 `boxes / settings / file-spreadsheet`，若要新图标（`package`、`warehouse`）则 `declaration.ICONS` 与 `frontend/assistant/src/components/business-icon.tsx` 同一提交加 |
| 新文案简短官方；改已有文案先列清单 | 卡上题名尽量沿用网页已有词条（`nav.*`、`trade.*`、`stock.*`）；不改已有文案，如需改单列清单给主会话 |
| Express / MR.ERP 不拦我们不拦 | 负库存照服务端（Express 允许，MR.ERP 按账套设置 `mrerp/stock.check_negative`），卡上不加拦 |
| 只写对话选中的账套 | 全部在本对话公司下执行（`masters.company.acting`，同 `stock_guide._acting`）；`expires: ["company","ledger"]` |
| 一单一仓 | 已被 11-18/19 按行选仓覆盖（D7），照现代码 |
| 库存只对勾选 Express 的公司同步 | 不动写账路径；写 Express / MR.ERP 照 `express.push` / `mrerp.push` 现有判定 |
| 代录库存与 POS 先不做（11-12） | 不做 |
| 不做过渡版 / 按类修 | 四单、主档、查询各一套通用件，不为某家公司开口子 |

## 4. 上下游与各入口

- **ERP 网页**：不改页面；服务函数只读调用，不改签名。唯一可能动的是给网页打印、导出抽一个「产出文件字节」的服务函数（若现有只经浏览器下载）——动之前按共用件闸门实测网页打印 / 导出。
- **LINE**：不动（LINE 只有盘点手机页 `inventory/line_mobile.py`，本次不碰）。
- **CC 网页版 / CC 桌面版**：菜单、卡、工具都是服务端下发；前端只在加新图标时改 `business-icon.tsx`（重建 SPA）。桌面版加载同一 `/assistant`，预计**不用发 CC 桌面版**（施工时按 `companion/README.md` 核一次）。
- **Express 本地 / 云端**：新建 / 作废照现有写账队列（作废已进 Express 的单走 `ledger_void_state`，网页同一路径）；不新增写 Express 的种类。云端 Express 入口在正式部署仍不显示（总表 `cloud_entry`），四单「⇢云」不在本次。
- **MR.ERP**：四单写 MR.ERP 已在（D2）；开不开看第 12 节第 1 条。物料、仓库在 MR.ERP 公司是从 MR.ERP 主档整读来的，ERP 手建的写不进 → 建议 MR.ERP 公司的物料卡不出「新建」。
- **手机宽度**：卡片沿用现有组件；「更多」菜单会多 3 项（库存、物料、仓库），手机 375–430 宽已改成「更多」图标按钮（`9f70f4ecc`），施工时看「更多」列表顺序。
- **与单据往来窗口的接缝**：采购 / 销售行内「新建物料」调用本窗口第 3 期产出的产品函数（入口名施工后写进接缝约定「修订」）；行内搜物料、仓库清单只读调用现有函数。

共用件（`scripts/impact/shared-parts.toml`）会动到 / 新调用的：`assistant`（引导声明与工具注册）、`erp-masters-access`（公司隔离）、`erp-masters-selection` / `erp-products-lookup`（物料搜索，只读调用）、`erp-printing`（第 2 期打印）、`cc-ui-kit`（若加图标）。每期按 `scripts/check-impact.py` 出清单逐项实测。

**会与 cc-erp-docs 撞的文件**（只追加、不重排，后合入的一方变基重跑生成）：`E/hooks.py`（`pearnly_guides` / 工具列表）、`E/i18n/messages.tsv`、`scripts/impact/cc-coverage.toml` 与总表生成段、`scripts/impact/product-map/cc_baseline.txt` / `erp.toml`、`scripts/impact/shared-parts.toml`、`frontend/.../business-icon.tsx`、`C/assistant/guide/declaration.py`（`ICONS`，若加图标）。引擎其余文件本窗口不改。

## 5. 分期

估时按机器速度：写码 = 本窗口写；机器 = 闸门 + 候选离线 + 流程；等人 = 测试机 / 真机时段。

| 期 | 动作 | 主要文件 | 测试 | 写码 | 机器 | 等人 |
|---|---|---|---|---|---|---|
| 1 | 库存查询（打字 `erp_stock_lookup` + 「库存」卡：查 / 导出）；开卡工具 `erp_stock_guide`；四单页面整条证据（电脑 + 手机）；单价改 `auto` + 复核可改（D8）；地图补 D6 | 新 `inventory/cc_lookup.py`、`inventory/cc_guide_stock.py`（库存卡声明）、改 `inventory/stock_guide.py`、`inventory/cc_tools.py`、hooks、messages.tsv、地图 | 离线单测（查询分页、权限、公司隔离、单价可改只给看得到成本的人）；流程 `erp.cc.guide.stock-entries` 改成页面点卡，新 `erp.cc.guide.inventory`；Express 测试账套各写一张读回（NLTTEST / 70EXP\test） | 4 | 2 | 测试机约 0.5 |
| 2 | 四单「做什么」：作废（允许卡）/ 处理盘点草稿（改后提交、删）/ 附件补挂移除 / 打印（入、出 PDF 进对话） | `stock_guide.py`、`cc_stock_guides.py` | 离线单测每动作成功 / 拒绝 / 无权限；流程四单 × 作废；真账本：作废已进 Express 的单读回 Express 作废 | 5 | 2 | 测试机约 0.5 |
| 3 | 物料卡：列看 / 新建 / 修改（锁字段不出题）/ 停用启用 / 分类；打字 `erp_products_search`；导入（若第 12 节定做） | 新 `products/guide.py`、`products/cc_guide.py`、`products/cc_tools.py` | 离线单测含 Express 锁字段、码查重、条码命名空间；流程 `erp.cc.guide.products` 电脑 + 手机 | 5（导入 +2） | 2 | — |
| 4 | 仓库卡（改 ERP 自有栏、仓位）；按台查台 / 开关；盘点补全（导出差异表、打印、作废记数、上传新建）；期初（按第 12 节） | 新 `inventory/cc_guide_warehouse.py`、改 `inventory/guide.py` / `cc_guide.py`、`serials` 只读调用 | 离线单测；流程盘点补全、仓库卡 | 5 | 2 | — |
| 5 | MR.ERP 公司开四单（若第 12 节定开）：`ledgers` 加 `mrerp`，`book` 步改走 MR.ERP 菜单选择（`mrerp.choices`） | `cc_stock_guides.py`、`stock_guide.py` | 离线单测；MR.ERP 专属测试账套 四种各写一张读回 | 2 | 1 | 真机约 0.5 |

合计：写码 21–23 小时（含导入 +2）、机器约 9 小时、等人约 1.5 小时（测试机先登记占用、只写测试账套）。
顺序依据：第 1 期最常用（查库存、开四单）且不依赖别人；第 2 期依赖第 1 期的开卡与页面流程；第 3 期是单据往来窗口行内建物料的前置（它那边可先用「已有物料 / 只记账」）；第 4、5 期依赖用户定案。
每期各一个提交批、各过一次全闸门 + 候选离线 + `code-review`（medium），按第 6 条报主会话。

## 6. 成本

- 不新增识别、不新增模型调用种类（打字查询多一两次工具调用，量级同现有查询工具）、不新增固定费用、不加定时任务。
- 打印 PDF 在服务端渲染（Frappe 原生 `get_pdf`），与网页打印同一份，算力在现有服务器内。

## 7. 隔离、权限、删除与追溯

- 公司：一律本对话公司（`acting`）；物料无公司归属但按 `express_company` 划命名空间（`products/service.py:121-145`），搜索照网页同一函数。
- 作废是追加反向流水、不删（`stock-entry.js:226-228`）；删草稿是真删（同网页，`stock-entry.js:313`）；停用物料是软删（`service.py` 文件头）。都过允许卡。
- 幂等：写操作按「运行 + 版本」的 `dedupe_key`（同 `stock_guide._dedupe_key`）；作废 / 删除服务端本身幂等的照它。

## 8. 测试与验收（每期都做的）

- 离线：`python3 scripts/check-architecture.py`、`check-cc-guides.py`、`check-copy.py --report`、`check-product-map.py`、`check-cc-coverage.py --write`、`check-unbounded-queries.py`、对应 `tests/test_erp_*_guide.py`。
- 流程：本机 maclab 自起自删，电脑 + 手机 375 两格，结果卡断言业务状态（库里真有单 / 真作废），不是只看能打开。
- 真机：只写测试账套（NLTTEST、70EXP\test、MR.ERP 专属测试账套），用前登记测试机占用表；先确认 testerp 公司现用账套是测试账套。
- 没有起实验栈之前，本文对页面的描述只是代码层证据。

## 12. 要问用户的点

| # | 问题 | 建议 | 不定的影响 |
|---|---|---|---|
| 1 | 账本是 MR.ERP 的公司，CC 里开不开出库 / 入库 / 调拨 / 物料调整（MR.ERP 写库存单 11-19 已做完，只是 CC 没开） | 开（第 5 期，约 3 小时 + 真机 0.5 小时）；网页能做的 CC 都能做 | 不开则 MR.ERP 公司在 CC 里只能盘点、不能录库存单 |
| 2 | 接了 Express 的公司：网页本来就拒「建仓」「期初」「改同步来的物料名称 / 码 / 价」（要在 Express 里改）。CC 里这些动作 | 不出题、不出选项（同网页只读），卡上不出「建仓」「期初」；MR.ERP 公司同理不出「建仓 / 新建物料」（ERP 手建的写不进 MR.ERP） | 若要出，点了只会被拒，给人添堵 |
| 3 | 物料导入 Excel、按台导入进不进 CC | 进物料卡（模板放对话 → 交文件 → 复核行 → 确定），+2 小时；量大的初次建档仍建议网页 | 不进则这两项标「不适用：大批量初始化在网页」 |
| 4 | 「一单一仓」（11-06）已被 11-18/19「按行选仓库」覆盖 | 照 11-19 按行选仓（现代码即如此） | 只是口径确认，不影响工作量 |

## 13. 工作量与排期

见第 5 节。第 1 期不依赖任何待定项，审定后即可开工；第 1 期做完约 6 小时机器时间内可报 SHA。
