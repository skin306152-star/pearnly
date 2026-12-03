# LINE 收款选发票打字、结果太多列候选、网页按发票号找客户（窗口 11，12-03；NLT 上线问题 #10–#13）

- 来源：共享笔记「NLT上线问题-1203.md」#10–#13；评估「窗口11-评估-收款选发票与按发票号找客户-1203.md」，主会话 12-03 审定
  （接在窗口 6 `pearnly/small-line-pick-number` c09da6b9f 后面做，它合入后变基；部分单号门槛 4 个字）。
- 分支 `pearnly/line-collection-typing`。文案：全部沿用已有词条，不改、不新增。

## #10 选发票那步打字

- 原因：`line_collection.text` 停在「发票」这步的文字一律走 `_repeat`，原样重发发票卡。
- 改：`_type_on_invoices`：打列表里的单号（不分大小写）＝点这一行；否则同选客户那步找客户（编号、名称、税号、发票号）——
  还是这位客户，勾的不动；对上一位别的客户（编号或发票号）直接换过去出他的发票；对上几位回到选客户列出来点；都对不上，卡上面一行「找不到 “…”」。
- 同类：其余按钮步（收款方式、再加一种、尾差归哪张等）打了对不上的字，先回「找不到 “…”」再照这一步问（原来不说就重问）。

## #11 结果太多只叫多打字

- 同类 6 处一起改成共用层 `write_precheck.line_ask` 的做法：先列前 12 个（带序号、可点、可打序号），末行保留「结果太多，请再多打几个字」。
  ERP 收款选公司 / 选客户（`line_collection`）、ERP 采购销售选公司 / 对方 / 仓库（`line_flow.search`）、选已有物料 / 仓库
  （`line_items.search`）、Cowork 选账套（`line/flow.search`）、选已有存货（`line/items.search`）。
- 排序沿用各处原有：`line_flow.match` 名称相同 / 开头相同在前；物料、存货、客户按各自服务端查询的顺序。

## #12 选中后按钮字被截成「เลือก…」

- 原因：不是 20 字上限（「เลือกแล้ว」9 个字），发票行的按钮只占一行的 1/3，LINE 按钮字不换行、放不下就截。
- 改：`line_collection_cards._invoice_row` 整行可点（Flex box 自带 postback），右边状态改成能换行的字（选中：收款色底白字；未选：灰底）；
  选中的行整行淡收款色底。按钮字不变（Select / Selected 已有词条）。

## #13 网页新建收款按发票号找客户

- 原因：服务端早就会按发票号认客户（`collection.service._customers_by_invoice`，11-20），但官方 `Autocomplete`
  拿到结果后在浏览器里再按「标签 + 说明 + 值」筛一遍（Frappe 16.33.0 `autocomplete.js` `filter`），按发票号找到的客户标签里没有单号，被筛掉。
- 改：`api_collection_customer_search` 的 `description`（下拉第二行）在税号后带上对上的单号；`_customers_by_invoice`
  整串对不上时打 4 个字以上按「包含」认（只查这家公司的未收发票快照，最多 5 个词、每词一页上限；打的字当字面量）。LINE / CC 共用同一份查询。

## 验证

- 离线：`tests/test_erp_collection.py`（部分单号、字面量、下拉带单号）、`tests/test_erp_collection_line.py`（发票步打字三种、按钮步提示、
  整行可点与状态可换行、客户超过 12 个列 12 个）；镜像内：`test_line_search_and_loading`、`test_cowork_line_intake`、
  `test_cowork_line_ask`、`integrations.test_line_intake`（物料超过 12 个列 12 个）。
- 真机交窗口 5 拼车（三星）：清单见共享笔记「真机清单-窗口11.md」第 3 节。
- 注意（本机跑镜像单测）：线上镜像带的字节码是 unchecked-hash，只挂源码会跑到旧代码；本机跑要加 `-e PYTHONPYCACHEPREFIX=/tmp/pyc`。

## code-review（medium）处理

- 修：选发票那步打单号的一段（4 个字起、列表里只一张有）＝点这一张（原来落到找客户、找回同一位，卡原样重发无提示）。
- 修：从发票步回到选客户时不清空勾过的；点回同一位客户勾过的还在（`_pick_customer` 按新列表留下）。
- 修：下拉第二行的单号去重（同一单号在几本账套的快照里各一行）。
- 补：Cowork 选已有存货结果太多的测试（`tests/test_cowork_line_ask.py`）。
- 不改：部分单号用前后通配的 LIKE。快照只存未收清的发票、按公司过滤，一家公司通常几千行，每次查询有上限（50 行，最多 5 个词）。

## 真机记录（窗口 5 拼车，三星；测后改成实测）

真机记录 | erp.line.postback.precheck | 2026-12-03 | 3518004e9 | 三星 SM-A146P | 没测到：拼车排队中 | ERP 采购选供应商打一个能对上 13 家以上的字 → 列前 12 个 + 末行「结果太多」，打序号或点按钮选上
真机记录 | erp.line.postback.erp_item | 2026-12-03 | 3518004e9 | 三星 SM-A146P | 没测到：拼车排队中 | 逐项选择 →「选已有物料」打能对上 13 件以上的字 → 列前 12 个 + 末行「结果太多」，打序号选上
真机记录 | cowork.line.postback.precheck | 2026-12-03 | 3518004e9 | 三星 SM-A146P | 没测到：拼车排队中 | Cowork 选已有存货打能对上 13 件以上的字 → 列前 12 个 + 末行「结果太多」，打序号选上
