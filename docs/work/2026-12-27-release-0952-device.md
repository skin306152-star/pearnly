# 12-26 晚上线版本的真机点验（12-27）

线上版本 `4135021d05`（标记 `release-20261226-0952`），测试租户，手机走 LINE。票是虚构票，真识别共 9 张（负责人同意，上限 10 张、1 美元）。写账只写测试账套。

真机记录 | erp.line.menu.manual | 2026-12-27 | 4135021d05ed5ff44d8c59cd2cf2b040427cfd72 | 三星 SM-A146P · ERP-TEST | 通过 | 打 6 → 1 收款录入 → 三个主题；逐个点开是第 9、10、11 集。只看了中文界面，另外三种语言没看
真机记录 | dms.line.menu.manual | 2026-12-27 | 4135021d05ed5ff44d8c59cd2cf2b040427cfd72 | 三星 SM-A146P · DMS-TEST | 通过 | 菜单卡第 6 行、菜单态打 6 都直接出三个主题；逐个点开是第 1、2、3 集。订车中途点手册、10 月旧按钮没测
真机记录 | dms.line.stock-report | 2026-12-27 | 4135021d05ed5ff44d8c59cd2cf2b040427cfd72 | 三星 SM-A146P · DMS-TEST | 没测到：测试操作员没有分店范围，选「全部」回「没有可显示的车辆」，汇总图与下载文件出不来
真机记录 | erp.scan.line.stocktake.liff-camera | 2026-12-27 | 4135021d05ed5ff44d8c59cd2cf2b040427cfd72 | 三星 SM-A146P · ERP-TEST，对着测试电脑屏幕 | 通过 | 菜单「盘点」免登录进页 → 进行中的盘点 → 开始盘点 → 相机授权「仅允许本次」→ 认出 P-000005，没提交
真机记录 | cowork.scan.line.stocktake.liff-camera | 2026-12-27 | 4135021d05ed5ff44d8c59cd2cf2b040427cfd72 | 三星 SM-A146P · Cowork-test，对着测试电脑屏幕 | 通过 | 菜单「库存盘点」→ 开始盘点 → 相机授权 → 按商品条码认出 P-0004，没提交
真机记录 | erp.line.postback.erp_item | 2026-12-27 | 4135021d05ed5ff44d8c59cd2cf2b040427cfd72 | 三星 SM-A146P · ERP-TEST | 通过 | 真识别：已知物料 + 新物料 + 运费三行，只问新物料；逐项选择 → 新建并入库；卡片标「入库 / 新建 · 入库 / 只记账」，与「编辑」页的勾选一致。「选已有物料」没走
真机记录 | erp.line.postback.precheck | 2026-12-27 | 4135021d05ed5ff44d8c59cd2cf2b040427cfd72 | 三星 SM-A146P · ERP-TEST | 通过 | 负库存题乱打一句：同一题重问、不出卡；仓库题答到一半插进第二张：回「排队中」，先出第一张的卡再轮到第二张；销售问出库仓库、同税号多客户、单位。接 MR.ERP 的公司没测到
真机记录 | erp.line.postback.erp_cancel | 2026-12-27 | 4135021d05ed5ff44d8c59cd2cf2b040427cfd72 | 三星 SM-A146P · ERP-TEST | 通过 | 取消 → 已取消；17 秒后点保存仍回已取消；点编辑提示「该单据已不可用」；列表没有新单
真机记录 | erp.line.postback.erp_save | 2026-12-27 | 4135021d05ed5ff44d8c59cd2cf2b040427cfd72 | 三星 SM-A146P · ERP-TEST · CC 1.12.49 | 通过 | 销售写成 IV0000644（200 + 14 = 214，赊销，出库 1），账本读回一致、只多一张；再点一次仍回原单号。采购那张没写成：CC 的账套清单读残缺，一直「录入中 / 电脑离线」（缺陷 D-132，另修）
真机记录 | cowork.line.postback.precheck | 2026-12-27 | 4135021d05ed5ff44d8c59cd2cf2b040427cfd72 | 三星 SM-A146P · Cowork-test | 通过 | 新物料 → 负库存 → 仓库 → 付款逐题问；答到一半插进第二张不串单；题上取消回「已取消」；科目题打找不到的字会说明并重问；同供应商第二张没再问付款
真机记录 | cowork.line.postback.cowork_save | 2026-12-27 | 4135021d05ed5ff44d8c59cd2cf2b040427cfd72 | 三星 SM-A146P · Cowork-test · CC 1.12.49 | 通过 | RR691225-059（180 + 12.60 = 192.60，赊购，新供应商、新物料各一），账本读回一致；再点一次回「此发票已推送成功」。识别后导出的卡点「保存」回「已保存」
真机记录 | cowork.line.postback.cowork_cancel | 2026-12-27 | 4135021d05ed5ff44d8c59cd2cf2b040427cfd72 | 三星 SM-A146P · Cowork-test | 通过 | 取消 → 已取消；20 秒后点保存仍回已取消；账本没有变化

## 上线必验

| 入口 | 结果 |
| --- | --- |
| `erp.line.menu.stocktake`、`erp.line.card-edit`、`erp.line.manual-entry` | 通过 |
| `cowork.line.menu.stocktake`、`cowork.line.menu.work`、`cowork.line.card-edit` | 通过 |
| `erp.line.collection-edit` | 没测到：要读账套，被 D-132 挡住 |
| `erp.cc.action.switch-account`、`cowork.cc.action.switch-account` | 没测到：要负责人本人输密码 |

## 没测到

- 带默认包装的 ERP 代录一张：要读账套，被 D-132 挡住。
- ERP 采购从 LINE 写进账本：同上，那张还排着。
