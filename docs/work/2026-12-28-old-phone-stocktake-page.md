# 删掉旧的 LINE 手机盘点页（D-203）

分支 `pearnly/stocktake-old-page-1228`，基线 H4c `8ff37193ee`。用户 12-28：「旧页直接删掉，继续推进」。

## 事实

- `/stocktake` 是 09-22 单独手写的一页，不走统一组件。ERP 的 LINE 菜单「盘点」从 09-26（e4e56a4129）起就进产品的盘点页 `/desk/pearnly-stock-count`，
  全仓没有指向旧页的链接；12-26 部署回读，9 个 ERP 站的 LIFF 落点都是站点根。
- 用户 12-28 看到它，是真机清单按共用件登记 `erp.line.stocktake.camera` 点名去测，用命令直接打开的。

## 只有它在用、删掉的

| 项 | 证明 |
| --- | --- |
| `www/stocktake.html`、`inventory/line_mobile.py`（9 个免登录接口） | 全仓调用方只有旧页、它的测试与流程、一个实验室核对脚本 |
| `inventory/count.py` 的 `rows_of_product`、`count_products` 的 `product` 参数 | 调用方只有 `line_mobile.py`（核对脚本改用 `list_items`） |
| 词条 `stock.mobile.*` 12 条（留 `newProduct`，CC 盘点引导在用）、`stock.count.back`、`stock.count.entryVoidedNotice`、两句「从 LINE 打开 / 未绑定」提示 | 全仓产品代码搜不到别的引用 |
| 流程 `erp.line.stocktake`、`erp.line.stocktake.phone`、`erp.keyboard.line-stocktake`；产品地图 2 行；共用件登记 4 个入口；两份单测 | 只测旧页 |

删 `stock.mobile.open` 带出一处：生成脚本会给「Open」补一行「开班中」，盖掉框架的 Open。`scripts/i18n-build.py` 加了豁免（`OWN_MEANING`），翻译包只减不增。

## 旧地址

`hooks.py` 的 `website_redirects`：`/stocktake` 302 到 LINE 链接共用入口，再到盘点页；没登录的先去登录再回来。
Frappe 会缓存「这个地址不跳转」，部署时每站跑 `migrate` 会清掉。

## 功能有没有少

旧页有的，盘点页都有。唯一不同：只有一份进行中的盘点时，旧页直接打开，盘点页要在列表里点一下（已告知，用户仍定删；Cowork 也是这样）。
旧流程断言过、盘点页没有流程测的「撤销一笔」，补了 `erp.stocktake.undo`；旧地址补了 `erp.stocktake.old-address`；
旧单测里测共用读码器自带识别器的那几条，移到 `tests/test-stocktake-scanner.cjs`。

## 没改的

相机 / 扫码共用件（`scan/reader.js`、`desk/scan.js`）、`line/sign-in.js`、`desk/errors.js`、LINE 菜单、盘点页脚本、Cowork：一个字没动。
因此这几个文件的注释里还提到旧页，`sign-in.js` 的 `session` 选项也没有调用方了，下次改到它们时一起清。

## 同类核对

| 产品 | 结论 |
| --- | --- |
| ERP | 旧页删除，只剩一种盘点页 |
| Cowork | 从 LINE 进的就是网页盘点页，没有旧页 |
| DMS | 没有盘点。LINE 独立页是有意的：使用者没有 Pearnly DMS 账户（用户 12-28） |

## 防再犯（主会话 12-28 定）

`scripts/check-standalone-pages.py`：不在 Desk 里、自己出整页的（网址页、前端单页与路由、代码里拼的整页、整页模板）都要在
`scripts/standalone-pages.toml` 写明做法与谁哪天同意，没登记的、登记不全的、登记了却不在的都拦。初值是 12-28 的清查，共 23 条；
没单独给负责人看过的两张（导出下载、改密码）照实写「存量」。进 Development 检查与本地闸门。

## 验证

| 层 | 内容 | 结果 |
| --- | --- | --- |
| 单测（本机） | 读码器、LINE 登录过期、照片压缩、页面报错、报错回传、免登录接口清单、产品地图、影响清单 | 通过 |
| 单测（产品镜像） | 盘点搜索、物料字段、按公司认码、CC 盘点、盘点引导、盘点照片、库存引导 | 通过 |
| 流程（回归实验栈，新开户与老数据两套） | 新加 `erp.stocktake.old-address` 2 格、`erp.stocktake.undo` 4 格；受影响 20 条 64 格 | 全部通过 |
| 静态 | 架构、文案（拦截 0）、影响清单、流程覆盖、公开扫描（拦截 0）；产品地图与 H4c 比一致 | 通过 |
| 代码审查 | medium | 没有重要问题 |
| 没测到 | 真 LINE 里打开旧地址（登录后回到盘点页）；相机没改，不需要重测 | 留给真机 |
