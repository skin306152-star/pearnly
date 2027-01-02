# 点开图片在 LINE 里是空白页（D-303，2027-01-02）

来由：线上三星实测，LINE 里点开入库单详情的库存卡，跳进内置浏览器是空白页。原因：那里用新页面打开原件地址，存放处对原件回的是下载（有意如此），LINE 内置浏览器不接。库存页用共用看图件，所以正常。

改法：缩略图一律用共用小件 `p.photo_link`（`card-grid.js`），点开在本页看大图。存放处不动。

| 同类入口 | 结论 |
| --- | --- |
| 四种库存单详情的库存卡；ERP、Cowork 盘点记录的照片 | 改 |
| 库存单「附件」列表里的图片 | 改；PDF 仍是下载，LINE 里没测 |
| 物料弹窗的库存卡、库存页 | 本来就对 |
| 采购、销售原件 | 有自己的预览框，不动 |
| 任务附件 | 仍另开页面：文件存本机，不经存放处；LINE 里没测 |

守住它的检查：`tests/test-desk-card-grid.cjs`（缩略图写成另开页面就红）、流程 `erp.stocktake.photo-view`、`cowork.stocktake.photo-view`、`erp.stock-entry.stock-card`。

测试环境的图存在本机、没接甲骨文，所以真机上验到的是「点图留在本页出大图」；接甲骨文的那一半，上线后在线上测试租户再点一次。

真机记录 | erp.desk.pearnly-stock-in | 2027-01-02 | 454ab85a21b9a3c1dd9e1ad193a11ac7b6253893 | 三星 SM-A146P · ERP-TEST · 测试机 1 | 通过 | LINE 富菜单进网页 → 入库 → 点开已提交的单 → 点库存卡、点附件图片：都在本页出大图，关掉后单据还开着
真机记录 | erp.desk.pearnly-stock-count | 2027-01-02 | 454ab85a21b9a3c1dd9e1ad193a11ac7b6253893 | 三星 SM-A146P · ERP-TEST · 测试机 1 | 通过 | LINE 富菜单「盘点」→ 点开盘点 → 点一件的记录 → 点照片：本页出大图，关掉后记录弹窗还开着
真机记录 | cowork.desk.pearnly-stocktake | 2027-01-02 | 454ab85a21b9a3c1dd9e1ad193a11ac7b6253893 | 三星 SM-A146P · Cowork-test · 测试机 1 | 通过 | LINE 菜单卡「库存盘点」→ 点开盘点 → 点一件的记录 → 点照片：本页出大图
真机记录 | erp.scan.line.stocktake.liff-camera | 2027-01-02 | 4166ace9c44ec138e0b001588a1574bc1b9cac08 | 三星 SM-A146P · ERP-TEST · 测试机 1 | 通过 | LINE 富菜单「盘点」→ 开始盘点 → 扫码图标 → LINE 弹原生相机授权，允许本次 → 真相机对着测试机屏幕的 EAN-13，4 秒内读出并带出物料，光标在数量
真机记录 | cowork.scan.line.stocktake.liff-camera | 2027-01-02 | 4166ace9c44ec138e0b001588a1574bc1b9cac08 | 三星 SM-A146P · Cowork-test · 测试机 1 | 通过 | LINE 富菜单「库存盘点」→ 开始盘点 → 扫码图标 → LINE 弹原生相机授权，允许本次 → 同一张码，4 秒内读出并带出物料与仓位
