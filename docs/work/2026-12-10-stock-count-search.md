# 盘点明细搜索与录入框同一套字段 · 记录弹窗泰文按钮（2026-12-10）

分支 `pearnly/stock-count-search`，基线 origin/main b9f2ee10b。来源：polymer 正式租户 12-10 盘点，排查记录在
`~/pearnly-devtools/polymer-盘点搜不到物料-1210.md`（时间线、testerp 复现、截图 `~/pearnly-devtools/polymer-1210-repro/shots/`）。
主会话 12-10 转达用户定：做「盘点明细搜索与录入框认同一套字段」和「泰文记录弹窗按钮被挤掉」；被拒提示加重盘按钮、录入框显示已记数量不做；
筛选后搜索只在筛选范围内是对的、不改。全仓搜索框统一另做评估（`~/pearnly-devtools/评估-搜索框字段统一-1210.md`），审定后另排。

## 影响评估（简）

- 0 需求：polymer 盘点里，录入框按系统编码（P-…）搜得到的物料，记完数在本次盘点明细里按同一串搜不到；泰文记录弹窗「ยกเลิก」（撤销）被挤成「...」点不到。
  范围外：筛选 / 类别范围下的搜索口径（用户认可现状）、其它搜索框（另评估）。
- 1 复用：字段定义放 `products/codes.py` 的 `SEARCH_FIELDS`（名称 + 认码命名空间 `FIELDS`），同文件已有客户 / 供应商的 `SEARCH_FIELDS` 写法。
- 2 原生：明细是 `p.table`（Frappe DataTable）浏览器端过滤，录入框是原生 Link `get_query`，均不变；列宽用 DataTable 列 `width`。
- 3 按类：盘点明细搜索——ERP 网页明细、`list_items(q=…)`（服务端同口径）；LINE 手机盘点只按码精确认（`codes.candidates`，本来就全码），CC 盘点引导走录入框的 `search_count_products`，都已同口径。
  Cowork 盘点录入框与明细本来同为 名称 / 编码 / 条码，不改。记录弹窗按钮：表格一格里放按钮的只有 ERP、Cowork 盘点记录弹窗两处，都改。
- 4 上下游：只读匹配，不写数据，不动 Express / CC 桌面版载荷。
- 5 隔离：`list_items` 原有权限与公司范围不变，新增字段取自本行物料主档。
- 6 入口：网页电脑 / 窄屏同一份 JS；LINE、CC 见 3。
- 7 共用件：`check-impact.py` 影响清单见下；流程由分支推送后 GitHub Flows 跑。
- 8 成本：无。9 删除：不涉及。10 文案：无新增 / 改动文案（`check-copy.py` 0 处）。

## 改动

- `products/codes.py`：`SEARCH_FIELDS = ("product_name", *FIELDS)`。
- `inventory/count.py`：`search_count_products` 按 `SEARCH_FIELDS` 逐列 like；`_with_specs` 给每行带 `search_text`（物料现在的名称与全部码）；`list_items(q=…)` 也比 `search_text`。
- ERP `public/desk/stocktake.js`：明细搜索框并入 `search_text`；记录弹窗状态 / 操作列按最宽那格定宽（ERP、Cowork 两份 `stocktake.js`）。
- 测试 `tests/test_erp_stock_count_search.py`（候选离线车道）。

## 检查

- 生产镜像（cacad2667）离线：`test_erp_stock_count_search` 4 条、`test_erp_stocktake_photos`、`test_erp_large_lists` 通过；`test_erp_stocktake_guide` 通过。
- `check-architecture` 通过；`check-unbounded-queries` 通过；`check-copy` 0 处；`check-impact` 出清单（见下）。
- `check-product-map`：改到 ERP / Cowork 盘点页文件，命中只能真机的 `erp.scan.line.stocktake.liff-camera`、`cowork.scan.line.stocktake.liff-camera`，需测试环境挂本分支后用三星真机补「通过」记录再进 main。

待测（测试环境挂本分支后）：testerp 盘点 → 补录物料记数 → 明细按系统编码 / 名称 / 内部编码 / 条码搜得到；泰文界面记录弹窗「แก้ไขรายการ」「ยกเลิก」两个按钮完整可点（en / ja 同看）；Cowork 盘点记录弹窗同看；两条 LINE 盘点相机真机记录。
