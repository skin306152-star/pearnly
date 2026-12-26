# 名称只差泰文声调被自动认成同一个（D-118）、LINE 打公司全名找不到（D-117）

2026-12-26，分支 `claude/quizzical-wozniak-47fc38`，起点 `0bb732244`。主会话 12-26 定：两件先单独修，各一个提交。

## 原因

- D-118：库的排序规则 `utf8mb4_unicode_ci` 在「等于」时不论泰文声调，「包含」时论。拿品名、对方名、编码用「等于」取到一行就直接用的地方，会把「ปูนตราเสือ」（虎）当成「ปูนตราเสื้อ」（衣服）。
- D-117：LINE 选公司 / 客户 / 供应商比名称时先去掉公司类型词，打的字里单独成词的「บริษัท」「จำกัด」却还要在名称里找，永远对不上。

## 改法

- `pearnly_core/desk/text_search.same`：是不是同一个字。大小写、全半角、空白不算不同，泰文声调、标点算不同。
- `pearnly_core/desk/equal_rows`：照原来的「等于」取数（走索引），再按原字核一遍；直接写的 SQL 用 `equal_rows.sql`，加一段 `COLLATE utf8mb4_uca1400_as_ci`。
- LINE：单独成词的公司类型词不再当名称里的词找，改按原样核名称里有没有。类型不同的（บริษัท 与 ห้างหุ้นส่วน）不对上。

## 改了以后会不一样的

票面品名与主档只差声调时（可能是识别读错），以前自动用那件物料，现在按认不出处理：照现有流程交人选，或随单新建。这与写 Express 的认法（`norm_name` 论声调）一致。

## 同类核对

| 处 | 怎样 |
| --- | --- |
| 物料：`selection.match_product`（识别预选、采购 / 销售提交、写账）、`products.service.find`、`products.codes.candidates`、`line_memory.agreed`、`api_choices` 回车 / 扫码 | 一起修 |
| 客户 / 供应商：`selection.match_party`（按名称那一路）、`purchasing.service._resolve_supplier`、`api_choices` 回车 | 一起修 |
| 按编码认领与挂码：`express.masters._claimed`、`express.push` 的 `answered_party` / `link_party` / `link_products`、`collection.service._customer_name`、`mrerp.push._synced_units` | 一起修 |
| 历史推荐：`express.operator._line_history`、`express.precheck._account_history` 按对方名称那一路 | 一起修 |
| 仓库按名称：`inventory.warehouses.resolve` | 一起修 |
| Cowork 买家记忆：`masters.clients` | 一起修 |
| 写账规则 `norm_name`、`book_match`、MR.ERP `xlsx/lookups`、CC 桌面版 | 已一致：在内存里比，论声调。它们另有「1/2 与 12 不分」的问题，登记 D-119，这次不动 |
| 记住的选择（ERP / Cowork choices） | 已一致：按哈希主键或按原字归键 |
| Cowork 单据查重 `history/duplicates` | 已一致：取回后逐字核 |
| 防撞名撞码（`codes.holders`、`warehouses.assert_*`、分类唯一索引） | 不动：是拦新建，宁可多拦 |
| 物料分类按名称 `categories.find` | 不动：分类名有唯一索引，两个只差声调的分类本来就存不下 |
| 部门按编码 `document_department` | 不动：部门由人从表里选 |
| DMS | 不动：另一类产品 |

## 验证

离线：`tests/test_equal_rows.py`、`tests/test_line_search_and_loading.py`。实验栈与流程结果见本批交件小表。

要补真机一项 `erp.line.postback.erp_item`：LINE 识别后点「选已有物料」、打字找、选上、保存。这次只动了它后面的物料取数，提问和按钮没改；进集成分支后随下一趟真机点。
