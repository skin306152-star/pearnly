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

## 待定（交主会话 / 用户定，本分支不做）

- 入库单（及同类库存单）行的单位格能选到这件物料没定义的单位，提交时才拒（「ไม่ได้กำหนดหน่วย…ไว้ในสินค้า…」）。polymer 12-10 15:03 因此失败两次，用户随后改了物料基本单位，连带让进行中的盘点要求重盘。是否让单位格只列这件物料的单位，待定。
- `api_create_stock_entry` 不带入库日期时回 500 TypeError（网页总会带日期，用户碰不到），应回业务提示。已知问题。

## 真机步骤（测试环境挂本分支后，三星 R92W60HEQPF，adb）

只经直达链接打开测试官方号，不在 LINE 聊天列表里按坐标点；打开后先核对聊天标题。
1. `adb shell am start -a android.intent.action.VIEW -d "https://line.me/R/oaMessage/@<ERP-TEST 官方号 ID>/"` → 核对标题是 ERP-TEST → 点富菜单「盘点」→ LIFF 打开盘点 → 打开测试盘点 → 开始盘点 → 相机：弹原生授权（已授权则直接出画面）、对准测试机屏幕上的测试物料条码图读出码 → 记一条数 → 刷新不再自动开相机。记「真机记录 | erp.scan.line.stocktake.liff-camera | …」。
2. 同样经 Cowork-test 官方号富菜单「库存盘点」→ LIFF → 开始盘点 → 相机有画面、读出码。记「真机记录 | cowork.scan.line.stocktake.liff-camera | …」。
3. 测完回桌面（`adb shell input keyevent KEYCODE_HOME`），删推到手机上的测试图片（如有）。

## code-review（medium）3 条

- 明细行带 `search_text` 后，盘点开着时有人改了物料名称 / 编码，结束盘点会提示「已变化请刷新」：保持现状（分类、特性早已同样参与，改了主档要刷新再结束是正确的）。
- LINE 手机盘点按物料取行（`rows_of_product`）也带上了 `search_text`：已改，只有明细（`list_items`）带，单测覆盖。
- 记录弹窗定宽用的量宽元素在表格样式之外，字号若不同可能仍差几像素：在测试环境泰 / 英 / 日 / 中四种语言实测按钮是否完整（结果见下）。

## 测试环境实测（2026-12-10 16:20–16:50，测试机1 lab-start erp / cowork，src=本工作树 7063257ee，线上同一镜像 sha256:9633e159…）

截图：`~/pearnly-devtools/polymer-1210-repro/lab-shots/`（网页与假摄像头）、`~/pearnly-devtools/sc1210-device/`（三星）。

- ERP 盘点明细搜索：建盘点后补一件新物料（无库存）→ 录入框按内部编码回车认出 → 记 7 → 继续 → 完成 → 明细按**系统编码 P-000064**、内部编码、条码、名称都搜到这一行（改前同一操作按系统编码 0 条）。三星 LIFF 盘点页明细搜 P-000064 同样搜到。
- 记录弹窗按钮：改前测试环境复现 polymer 截图（泰文「แก้ไขรายการ …」，「ยกเลิก」被挤成省略号）；第一版只定宽仍被表格组件铺满布局平摊扣宽，加 `resizable: false` 后，ERP 与 Cowork 记录弹窗泰 / 英 / 日 / 中四种语言两个按钮都完整在格内（脚本量了按钮与格子边界、格子无溢出）。
- 读码（假摄像头，主会话 12-10 定）：无头 Chrome `--use-file-for-fake-video-capture` 喂测试物料 Code 128 码图视频，ERP 盘点页开始盘点 → 扫码 → 画面 1280×720、读出 L12101285BX、认出「L12101285 补录物料」→ 记 2 → 明细实盘 7→9；Cowork 盘点页读出 CW1210BA、认出「CW1210 盘点物料A」→ 记 4 → 明细实盘 4。
- 测试副本里为 Cowork 测试账号 e2ecowork 补了「Cowork Stocktake」角色（只在测试环境副本，线上未动）。

真机记录 | erp.scan.line.stocktake.liff-camera | 2026-12-10 | 7063257ee | 三星 SM-A146P（R92W60HEQPF） | 通过 | 直达链接打开 ERP-TEST（核对标题）→ 富菜单「盘点」→ LIFF 打开测试环境 testerp 盘点 → 打开测试盘点 → 开始盘点 → 扫码：LINE 弹原生相机授权「仅允许本次 / 不允许」，允许后有实时画面；读码：无头 Chrome 假摄像头已验（真机读码未测，原因：手机不在测试机屏幕前；本次改动不涉及相机代码）
真机记录 | cowork.scan.line.stocktake.liff-camera | 2026-12-10 | 7063257ee | 三星 SM-A146P（R92W60HEQPF） | 通过 | 直达链接打开 Cowork-test（核对标题）→ 富菜单「库存盘点」→ LIFF 打开测试环境 testcowork 盘点 → 打开 CW1210 测试盘点 → 开始盘点 → 扫码：LINE 弹原生相机授权，允许后有实时画面；读码：无头 Chrome 假摄像头已验（真机读码未测，原因：手机不在测试机屏幕前；本次改动不涉及相机代码）

收尾：三星回桌面、关屏；测试机码图、临时目录 `C:\PearnlyStress\_sc1210`、计划任务已删（读回不存在）；testerp、testcowork lab-stop 回线上。
