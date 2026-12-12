# 需求影响评估：库存流水整行点开单据

分支 `pearnly/stock-row-open-doc-696614`，基线 `dabac649b`（= 开工时 origin/main）。

## 0. 需求原文与理解

- polymer 客户 12-12：库存页点一行弹出的流水弹窗（`p.stockLedger`）里「关联单据 / เอกสารอ้างอิง」只是文字（如 TF2569-000006），要能点开。用户口径：**流水表任意一行、点这一行任意位置，就打开这一行对应的单据**，同库存列表「点一行就打开」。
- 理解：ERP 员工在库存页 / 收发存二级页 / 物料按台记录里，看流水时直接点行看原单。
- 不在范围：不改流水表列、不改单据查看窗本身、不加新列、不加任何说明文案、不改 CC 与导出的内容。

## 1. 现有同类与复用

- 出入库 / 调拨 / 物料调整的只读查看：`public/desk/stock-entry.js` 的 `editor(name)`（闭包在 `p.stockEntry` 里，绑页面方向）。
- 收银小票只读查看：`public/desk/transactions.js` 的 `p.trade.receipt_view(name, t, {})`——销售记录页点「来源 = POS」的行已在用这个只读开法。
- 采购 / 销售单整页：`/desk/pearnly-purchase/<name>`、`/desk/pearnly-sales/<name>`（`purchase.js` / `sales.js` 已支持按名字打开）。
- 收银小票**没有按单号的路由**（`pearnly-pos-receipts/<x>` 第二段已被 Express 日汇总占用），所以小票用上面的只读查看窗叠层打开（见 §12 第 1 问）。
- 结论：扩展现有。把 `editor` 拆成「按方向建的工厂」，`p.stockEntry` 与新入口 `p.stock_entry_view(name)` 共用同一份；新增一个统一入口 `p.open_source(target)`，三处共用。

## 2. Frappe 原生能力

- 行可点：库存页弹窗用的是原生 DataTable（`p.table`）；收发存二级页是官方 `.table` 类拼的表；按台记录是 `p.list`（原生列表，自带 `on_open`）。
- 可点样式：只用 Bootstrap / Frappe 自带的 `cursor: pointer` 与 `.table-hover`（官方类），不加颜色。DataTable 行用其 `events.onClick` / 行点击委托。
- 权限：服务端用原生 `frappe.get_list(doctype, filters={"name": ["in", 名单]}, pluck="name")`，走各 DocType 已登记的 `permission_query_conditions`（采购 / 销售 / 出入库 / 小票都有），一类一次查询。

## 3. 按类通用

同一类「单据流水行点不开」：

1. 库存页流水弹窗 `p.stockLedger`（客户说的）。
2. 收发存二级页明细表 `p.ledger_table`：明细行可点，期初行、合计行不可点。
3. 按台记录：界面上**只有**物料 → 按台记录弹窗（`products.js` `open_units`）显示了 `out_ref`（出库单号，现在显示的是内部名）；`serials.js` 本身不显示履历、`in_ref` 界面上没出现。建议：该行有出库单（已售 / 已出库）时整行可点、打开出库那张单；在库的台不可点。
4. 做完全仓再 grep 其它「显示单号但点不开」的表，列给主会话定，不擅自扩大。

## 4. 上下游数据

- `inventory/report.py` `card()` 每行**加**两个字段：`ref_type`（来源类型）和 `open`（`{doctype, name}` 或 `null`）。已有字段不动；调用方只有 `inventory.api.api_stock_card`（页面 + CC 走同一个接口，CC 只读已有字段，加字段不影响）；导出 `card_export` 不经 `card()` 的行结构，不受影响。
- 来源 → 单据（`express/masters.KNOWN_REFS` 全覆盖）：

| ref_type | 打开 | 方式 |
| --- | --- | --- |
| `stock_entry` | ERP Stock Entry（入库 / 出库 / 调拨 / 物料调整） | 叠只读查看窗 |
| `count` | ERP Stock Entry（盘点生成的 AD 单：流水的 ref_id 就是这张出入库单） | 叠只读查看窗 |
| `purchase` | Purchase Document | 新标签 `/desk/pearnly-purchase/<name>` |
| `ERP Sales Document` | ERP Sales Document | 新标签 `/desk/pearnly-sales/<name>` |
| `sale` / `refund` | ERP Sale（收银小票 / 退货） | 叠只读小票查看窗（无路由，见 §12） |
| `void` | 原单：按同一 ref_id 的非 void 流水取原来源类型，再按上表 | 同原单（查看窗里显示已作废） |
| `opening` / `express_sync` / `serial_opening` / 其它 | 不可点 | — |

- 盘点本身（ERP Stock Count 整页）没有流水直接指向它；盘点的流水指向它生成的调整单，打开调整单是「动了库存的那张单」。（§12 第 2 问）
- Express / CC 桌面版：不涉及载荷；不改写入。Cowork / DMS：不涉及（ERP 自有页面）。

## 5. 隔离与权限

- `open` 由服务端给：取这一卡所有候选单据，按 DocType 分组各一次原生 `get_list(name in …)`，没读权限（能力 + 公司 / 仓范围）的单 `open = null`，前端就不挂点击。
- 打开时各自的取单接口（`api_get_stock_entry` / `api_get_sale` / `api_purchase_document` / `api_sales_document`）照旧再判一次权限，直接调接口也绕不过。
- 不会串公司：`card()` 的流水本来就只在当前公司仓里；权限查询再按公司过滤。

## 6. 入口

- 网页桌面与窄屏：三处同一套；窄屏收发存表在 `.table-responsive` 横滑容器里，点行照样生效。
- 手机：同网页（Desk 窄屏）；新标签打开在手机浏览器里也是新标签。LINE、拍照、CC 对话：不涉及（CC 的流水是文字回答，不改）。

## 7. 共用件与连带回归

- `check-impact.py` 命中：`erp.page.stock-card`、`erp.page.stock-adjust`、`erp.detail.stock-in.submitted`、`erp.detail.stock-out.void`、`erp.print.stock-entry`、`erp.stock-in.attach` / `stock-out.attach`、`erp.serials.export`、`erp.products.*` 若干（products.js 整文件命中，实际只改按台记录弹窗一处）。
- 重点回归：出入库四页的列表点开 / 新建 / 提交 / 作废 / 打印 / 附件（因为拆了 `editor`），收发存二级页，库存页弹窗，按台记录。
- 产品地图：新增「库存流水整行点开单据」条目（三处入口）并带测试。

## 8. 存储与成本

- 不涉及：无新数据、无外部调用。`card()` 多几次查询：void 原单类型一次、每类权限一次（≤4 次），均按本卡名单有界。

## 9. 删除、作废、追溯

- 作废冲回行打开原单（原单查看窗本来就显示「已作废」）。草稿没有流水，不会被点开。不涉及删除。

## 10. 文案与官方 UI

- 无新增 / 改动文案。
- 叠开的查看窗是只读模式：不出「作废 / 删除 / 加附件」这类动作（从流水里点开是「看」），保留「打印」与附件列表。（§12 第 3 问）

## 11. 测试与验收

- 单测：`card()` 的 `ref_type` / `open` 映射（10 种来源 + void 回溯 + 无权限置空）。
- 本机实验栈（线上同一份镜像）+ 无头 Chrome：入库、出库、调拨、调整、采购、销售、收银、盘点调整、作废、同步调整逐个点，断言打开的单号与内容；没有采购权限的账号点采购行不打开；四语；手机窄屏。
- 出入库四页回归（拆 `editor` 的连带）。
- 闸门：`check-architecture.py`、`check-unbounded-queries.py`、`check-product-map.py`、`check-copy.py`、相关单测；合入前 code-review medium。

## 12. 要问主会话的点

| # | 问题 | 我的建议 | 不定的影响 |
| --- | --- | --- | --- |
| 1 | 收银小票没有按单号的整页路由，任务书写的「新标签按单号路由」不存在 | 用现成只读小票查看窗叠层打开（销售记录页点 POS 行就是这么开的），不新造路由 | 若要新标签就得给收银记录页新加路由段，和 Express 日汇总那段冲突 |
| 2 | 「盘点」流水指向盘点生成的调整单，不指向盘点本身 | 打开调整单（叠只读查看窗），它就是动库存的那张单 | 若要开盘点整页，需多一跳查 stock_count，且历史 AD 单不一定有 |
| 3 | 叠开的出入库查看窗要不要带「作废」等动作 | 只读：不出作废 / 删除 / 加附件，保留打印 | 带动作的话作废后流水弹窗不会刷新，容易看错 |
| 4 | 按台记录：只有出库单号列，点行打开出库那张单；在库的台不可点 | 照此做 | 若要也能开入库单，需加列，超出本需求 |

## 13. 工作量与排期

1. 服务端 `card()` 加 `ref_type` / `open` + 单测：约 30 分钟。
2. 前端：拆 `editor` 工厂、`p.stock_entry_view`、`p.open_source`，三处接上：约 1 小时。
3. 闸门 + 实验栈逐来源验证（含造数据）：约 1.5 小时机器时间（排队实验栈另计）。
4. code-review、变基、推分支等 CI、合入：约 40 分钟。
