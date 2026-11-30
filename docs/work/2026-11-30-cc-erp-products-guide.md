# CC 补齐 ERP —— 库存类第 3 期：物料卡（11-30）

- 分支 `pearnly/cc-erp-products-guide`，基线 origin/main `9c431d0cb`。评估见 `docs/work/2026-11-30-cc-erp-parity-stock.md`（分支 `pearnly/cc-erp-parity-stock-3750b1`）第 3 期；
  主会话 11-30 已审定：CC 与网页同样的限制（不多开也不多拦）、物料导入 / 按台编号导入进 CC（本期末尾，另一个提交）。
- 本提交：物料卡主体（列 / 看 / 新建 / 编辑 / 停用启用 / 分类）。导入在下一提交。

## 做法

| 项 | 落点 | 说明 |
|---|---|---|
| 「物料」卡 | `products/cc_guide.py`（声明）+ `products/guide.py`（产品函数） | 做什么：新建物料 / 编辑物料 / 新建分类 / 编辑分类。只转调物料页同一组 `products.service.list_products / get_product / create_product / update_product / set_active` 与分类小弹窗同一组 `products.categories.create / update` |
| 各格 | 子题组（`questions`）：新建 `fields` 必答（名称必填），编辑 `changes` 可不答 | 字段与先后照物料页弹窗 `product_fields`（条码 / 二维码一格、名称、特性 / 颜色、内部编码、单位、库存单位、售价、参考成本、低库存提醒、含 VAT）；编辑时子题下一行是现值，只交答了的格（同网页只交改了的）；条码 / 二维码按码型落列同 `products.js` |
| 锁定字段 | `fields_options` / `status_options` | Express 同步来的物料（有 Express 编码），`express.locks.LOCKED` 那几格（名称、编码、内部编码、条码 / 二维码、单位、库存单位、售价、启用）不出题、状态只给现在那一个——同网页查看弹窗把这几格设只读；服务端 `express.locks.guard` 兜底，绕过来照样拒、原因原样退回 |
| 停用 | 状态题（编辑时必答、推荐现值）；`consent: {key: status, value: inactive}` | 物料、分类改成停用走允许卡（只有拒绝 / 允许） |
| 新建不按账本隐藏 | `ledgers` 三种都给 | 物料页「新建物料」只看 `products.manage`，不按 Express / MR.ERP 隐藏（`products.js` `can_create = frappe.model.can_create`），CC 同样给。任务书里「MR.ERP 公司不出新建物料」是评估第 12 节第 2 条的建议，网页实际没这么做，按主会话「与网页同样限制」口径照网页 |
| 只读工具 | `products/cc_tools.py` `erp_products` | 列 / 搜 / 看一件（物料页同一组查询，服务端分页）；别家公司的 Express 档读不到 |
| 打字开卡 | `inventory/cc_tools.py` `CARDS` 加 `products` | 同一个 `erp_stock_guide` |
| 行内新建物料 | `products.guide.create_inline(company, *, product_name, unit, unit_price, default_cost, code_value, vat_applicable, category, attribute, internal_code)` | 接缝约定修订 1 的入口；在给定公司下转调同一个 `create_product`，拒了照原样抛 frappe 异常 |
| 图标 | `declaration.ICONS` + `business-icon.tsx` 加 `package` | 同一提交 |

没做（不在本期）：物料图片（网页是附件控件）、按台开关与期初（评估第 4 期）、售卖单位（网页弹窗也没有）。

## 新文案（`check-copy.py --report`，新增 15、改动 0）

业务名「物料」、开场「选择操作。」、题名（操作 / 物料 / 分类 / 物料资料 / 分类名称 / 状态）、「编辑物料」「编辑分类」、允许卡问句「要停用吗？」、工具标签两句；
其余全部复用物料页已有词条（`product.field.*`、`product.action.new`、`product.active / inactive`、`New Category`、`express.option.yes / no`）。不改已有文案。

## 产品地图

删基线 3 行（依据：都已对上 CC）：
- `erp.desk.pearnly-products`：`cc = ["erp_products", "erp_stock_guide"]`（列 / 看 = 只读工具；建改停用 = 物料卡）；
- `erp.desk.pearnly-products.action.product.action.new`：`cc = ["erp_stock_guide"]`（物料卡「新建物料」）；
- `erp.desk.pearnly-products.action.product.action.submit`：`cc = ["erp_stock_guide"]`（物料卡确定 = 弹窗提交）。
`…product.action.import` 留到导入提交。新增行 `erp.cc.tool.erp_products`。

## 验证（本提交）

- 离线 `tests/test_erp_products_guide.py` 25 条：菜单按 `products.manage`、三种账本都给；新建交的字段同网页弹窗；编辑只交答了的、现值在子题下；停用允许卡；
  锁定字段不出题、作答被拒、绕过被服务端拒；分类新建 / 改名停用 / 重名退回；别家公司隔离、对话公司不可用拒、无权限不写；只读工具；行内新建。
- 流程 `erp.cc.guide.products`（电脑 + 手机）：建分类 → 带分类建物料 → 停用一件；闭环读回：分类在分类选择框可选、新物料在物料页默认列表且各格一致、
  在入库单物料选择框（`search_link`，`is_active=1`）选得到；停用那件默认列表没有、选择框选不到。
  11-30 本机实验栈 pearnly-prd3-lab（线上镜像 4b5dec8b + 本工作树源码）：电脑、手机两格通过（日志 `~/pearnly-devtools/handoff-1130/products-logs/lab-flows2.*`），控制台 0 报错、手机无横向滚动。
- 共用件：改了 `assistant`（`declaration.ICONS` 加一个名字），入口由 `check-cc-guides` 与各引导流程守；新调用方已登记 `shared-parts.toml`。

## code-review（medium）

| 发现 | 真问题 | 修了 | 说明 |
|---|---|---|---|
| 3 | 1 | 1 | 修：本来就停用的物料 / 分类，状态照现值「已停用」时原来也画允许卡「要停用吗？」——现在那一项另用一个码（不改），允许卡只在真要停用时出（离线单测补一条） |

已知限制（记录，不在本期改）：
- 编辑时一张卡既改格又改状态，是两次网页调用（同网页：弹窗保存与启用停用是两个按钮）；后一次被拒时前一次已写，卡退回那一步。
- 编辑时子题留空 = 不改，清不空已有值（引擎子题没有「清空」值）；要清空在网页弹窗里清。

## 第二个提交：导入（第 3 期末尾）

| 项 | 做法 |
|---|---|
| Excel 导入 | 物料卡「做什么」多一项（词条沿用物料页 `product.action.import`）：交对话里的一份 Excel（一次一份，同网页上传框）→ 复核列文件名与行数（物料页导入同一个解析 `workbook.parse_workbook`，表读不了挡在复核、原因是网页同一句）→ 确定转调物料页同一个 `import_products`（逐行建、逐行报错不整批回滚）；结果卡「已导入 N 个物料」，跳过的写网页同一句加前几行原因 |
| 按台期初登记 | 只在按台管理的公司出（`companies.unit_tracking`，同网页 `p.unit_tracking()`）：选物料 → 号码种类（推荐物料现在的）→ 交一份 Excel → 复核台数 → 确定 = 网页 `api_turn_on_from_file` 同一组 `serials.parse_workbook` + `turn_on`（每个仓台数等于账面数才开，差多少由它说，在本对话公司下认仓） |
| 模板 | 不另做：表头四语与字段名都认（同网页）；要模板在网页下载 |

产品地图：再删基线 1 行 `erp.desk.pearnly-products.action.product.action.import`（`cc = ["erp_stock_guide"]`，物料卡「Excel 导入」）。
新文案 6 条：题名「Excel 文件」「号码种类」、复核行「行数」、拒收「请选择一个文件」、复核挡住「已按台管理」、结果「已跳过 {0} 行」（网页弹窗那句「部分明细见上方」是弹窗排法，结果卡一行不沿用）。
流程 `erp.cc.guide.products-import`（电脑 + 手机）：同一份表 CC 导入与网页导入建成 / 跳过行数一致（2 / 1）、物料页同名各两件；按台记录列表读回两台在库。

导入提交的 code-review（medium）：发现 2 / 真问题 2 / 修 2——①按台开不了时网页函数的原因是给弹窗的 HTML（逐仓 `<br>`、仓名转义），卡上原样露出；退回的原因一律转成纯文字一行。②已按台管理的物料再交一份表，`turn_on` 什么都不登记却报成功；复核时挡住「已按台管理」（网页也只在开按台时出这个登记）。离线单测各补一条。
