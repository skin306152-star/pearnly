# 共用选择框不出内部编号（D-83 尾巴，12-24 夜接手）

底：d82d82350（`origin/pearnly/integ-web3-1224`，网页批三头）。分支 `pearnly/picker-no-ids-1224`。原在 erp-small 窗口，改法与定因见 [ERP 小件](2026-12-24-erp-small-three.md) 第 3 节。

## 这次做了什么

- 搬来 erp-small 的 92f7e534e（共用选择框 `link.js` 去掉下拉第二行的记录号、「筛选条件」那行写名称；两份盘点录入框原来自己去编号的那段并进共用层；采购 / 销售单对方与物料框没有编号税号时不再拿记录号顶）。
- 补回挪出去的部门流程编号断言、流程登记标题与 covers、任务记录小节。
- 同类多找到一处，一起修：车辆按台的「选择车辆」下拉（`ERP Serial No`）没开显示名称，下拉第一行和选中后框里都是 `SRL-2026-00001`。开了显示名称（标题字段本来就是车架号），由共用选择框去掉编号；只改主档设置，迁移时随 DocType 同步，没有数据补丁。
- 审查（code-review medium）提的两处已修：名称取不到（没权限、网断）时「筛选条件」照旧写记录号，不让整个下拉出错，空值不去取；打记录号回车时自己转小写再比，框架方法用可选调用。
- 部门流程「原生接口」那步原来用 `frappe.call`，403 后的全局处理会把页面带走，后面的步骤读不到（旧提交 21bcc5c8e、3d9588da9 上就红过）；改成直接 `fetch` 原生接口，断言的仍是服务端拒不拒。
- 流程加强：部门、仓库、客户、供应商、物料、物料分类、采购分类、收银台、公司、车辆十种下拉都断言不出编号（含「标题就是记录号」这种）；按记录号打字找得到、选中后框里是名称、值是那条记录。

## 逐入口实测（本机回归实验栈 `pearnly-picker-lab`，头 a196d0b43 / 493020fb0，12-24 23:0x–23:5x）

证据：`~/pearnly-devtools/1224/picker/`（`flows.json`、`dept.json`、`smoke.md`、`probe-1.json`、`probe-serial.jsonl`、截图目录 `shots*`）。

选择框探针（只读，三产品真页面，电脑与手机 UA 各一遍）：ERP 新旧两套数据 10 种主档、Cowork 盘点物料、三产品的用户框——下拉里没有内部编号；按记录号（大写）打字找得到、回车认得到、选中后框里是名称、值是那条记录。车辆另造一台走真入口的 `search_units` 查询：第一行车架号、第二行空、选中后框里是车架号。页面日志只有实验栈没有实时推送的 socket.io 报错。DMS 页面没有选择框，只核了共用控件在 DMS 加载正常（用户框）。

| 入口 | 产品 | 结果 | 依据 |
|---|---|---|---|
| `erp.page.*`（home、products、inventory、stock-in、stock-out、stock-transfer、stock-adjust、stock-card、stock-count、cashier、company、warehouses、team、purchase、suppliers、departments、sales、pos-receipts、pos-shifts、clients、tasks，21 个） | ERP | 通过 | 冒烟 `smoke.md` |
| `cowork.page.intake`、`cowork.page.stocktake` | Cowork | 通过 | 冒烟 |
| `erp.detail.sales.*`、`erp.detail.purchase.*`（草稿 / 已提交 / 已作废，6 个） | ERP | 通过 | 冒烟 |
| `erp.stock-in.item-scan`、`erp.stock-out.item-scan` | ERP | 通过 | 流程 erp.stock-entry.scan 四格 |
| `erp.inventory.opening.item-scan` | ERP | 通过 | 流程 erp.stock-opening.scan |
| `erp.purchase.item-scan` | ERP | 通过 | 流程 erp.purchase.create（手机宽度假摄像头扫码） |
| `erp.sales.item-scan` | ERP | 通过 | 流程 erp.sales.scan |
| `erp.entry.choices` | ERP | 通过 | 流程 erp.purchase.create、erp.sales.scan、erp.purchase.actions、erp.sales.actions（库里落的是选中的那件）+ 探针 |
| `erp.stock-count.entry.camera`、`erp.stock-count.code` | ERP | 通过 | 流程 erp.stocktake.scan、erp.stocktake.places、erp.stocktake.gs1 |
| `erp.stock-count.new-product` | ERP | 通过 | 流程 erp.stocktake.new-product |
| `cowork.stocktake.entry.camera` | Cowork | 通过 | 流程 cowork.stocktake.entry |
| `cowork.stocktake.upload` | Cowork | 通过（上传表）；凭证照片没测到 | 流程 cowork.stocktake.actions；凭证照片没有自动流程，本次不碰上传 |
| `erp.stock-count.upload` | ERP | 通过（按台 Excel）；凭证照片没测到 | 流程 erp.stock.excel-units；同上 |
| `erp.serials.dialog`（同类那处） | ERP | 通过 | 流程 erp.stock-in.units、erp.stock-transfer + 车辆探针 |
| `shared.navigation` | 共用 | 通过 | 冒烟三产品页面都开得出；本次不改菜单 |
| `erp.scan.pick-product` | ERP | 没测到 | 没有自动流程，要造撞码存量；读代码：本次不碰扫码与候选弹窗 |
| `erp.line.stocktake.liff-camera`、`cowork.line.stocktake.liff-camera` | ERP、Cowork | 通过 | 真机，见下节 |

流程：28 条，两套数据 × 电脑 / 手机，104/105 过（`flows.json`，头 a196d0b43）；唯一红是部门流程 new / mobile「原生接口」步页面被 403 带走（旧红，见上），改后部门流程 4/4（`dept.json`）。

## 同类核对

| 查过的 | 结论 |
|---|---|
| 所有开了显示名称的主档（公司、部门、仓库、客户、供应商、物料、物料分类、采购分类、收银台、Cowork 盘点物料） | 同一个共用选择框，本次一起生效，探针与流程逐种测过 |
| 前端页面里所有 Link 选择框指向的主档（仓库 12 处、物料 5、物料分类 2、部门 1、车辆 1、Cowork 盘点物料 1） | 只有车辆没开显示名称，本次一起修 |
| 用户框 | 记录号就是登录邮箱，同名的人靠它分，有意保留 |
| 采购 / 销售单对方与物料框（`entry-choice.js`，另一个控件） | 本次一起修（没有编号税号不拿记录号顶） |
| 收款新建、Cowork 收单推送、公司切换菜单的下拉 | 显示的是 Express 名称 / 编码或公司名，不是内部编号，已一致 |
| 单据明细只读格（`transactions.js` 物料名为空时退到记录号） | 物料名必填，实际不出现；不改 |
| 没开显示名称、用随机号 / 流水号的 Cowork、ERP 任务看板、控制面主档 | 产品页面里没有对它们的原生选择框（看板是自己的页面，控制面只在本机后台），不属这一类 |
| LINE、LIFF 票据编辑器、CC 卡片 | 不走这个共用选择框，本次不动；有没有露编号没核（不在这条共用路径上） |
| DMS | 页面里没有原生选择框，共用控件加载正常 |

## 真机

- 真机记录 | erp.scan.line.stocktake.liff-camera | 2026-12-25 | a0b8690d3d93d3c57a9938f7a9d2331cdee55dbc | 三星 SM-A146P · ERP-TEST，对着测试机 1 屏幕 | 通过 | 菜单「盘点」→ 小窗打开盘点页 → 进行中的盘点 → 开始盘点。打字找出两件同名物料，第二行是商家编号（PN00040、P-000024），没有内部编号；选第一件填 7，落到 PN00040、数量 7。点扫码弹相机授权，选「仅允许本次」→ 读到二维码 PN00090，填 8，落到 PN00090、数量 8。没填时的下拉列表也只有名称、编码、条码
- 真机记录 | cowork.scan.line.stocktake.liff-camera | 2026-12-25 | a0b8690d3d93d3c57a9938f7a9d2331cdee55dbc | 三星 SM-A146P · Cowork-test，对着测试机 1 屏幕 | 通过 | 菜单「库存盘点」→ 小窗打开盘点页 → 进行中的盘点 → 开始盘点。打「P-001」，下拉只有名称、编码、条码，没有内部编号；选 P-0015 填 4，落到 P-0015、数量 4。点扫码弹相机授权，选「仅允许本次」→ 读到 P-0017 的条码（做成二维码），填 5，落到 P-0017、数量 5
