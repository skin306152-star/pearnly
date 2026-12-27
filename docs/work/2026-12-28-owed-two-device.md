# 欠账二的 LINE 真机（12-28，line-2）

测试租户，写进 MR.ERP 的测试账套。被测头之后又叠了几笔：拍照草稿点一下就存（D-183，另在新头上真机过）、多人同时答题撞死锁自己重来（D-184，动了 LINE 答题，所以两行答题在它之后的头上重点过）。原始记录在开发机 `1228/状态-line-2.md`。

真机记录 | erp.line.postback.erp_save | 2026-12-28 | a547e0015087cf10fc03f58f157e05f1b045a544 | 三星 SM-A146P · ERP-TEST | 通过 | LP-6912-02 采购、LQ-6912-01 销售：保存时顶号 → 「失败 · 账号已在别处登录」→ 原卡片再点「保存」→ 成功 PG691225-912236、SI691225-430475，MR.ERP 里各一张

真机记录 | erp.line.postback.erp_cancel | 2026-12-28 | a547e0015087cf10fc03f58f157e05f1b045a544 | 三星 SM-A146P · ERP-TEST | 通过 | LP-6912-02 失败后点「取消」→ 只回此刻的结果，没有重写；之后再点「保存」才写

真机记录 | erp.line.postback.erp_save | 2026-12-28 | fdb7b804d1e80f77b61681b52cd293c4c414f10f | 三星 SM-A146P · ERP-TEST | 通过 | 最终头上再走一遍：LX-6912-01 保存时顶号失败 → 原卡片再点「保存」→ 重发写成 PG691225-135511

真机记录 | erp.line.postback.erp_cancel | 2026-12-28 | fdb7b804d1e80f77b61681b52cd293c4c414f10f | 三星 SM-A146P · ERP-TEST | 通过 | 最终头上再走一遍：LX-6912-01 写成后点「取消」→ 只回「成功 · PG691225-135511」，单据不变

真机记录 | cowork.line.postback.precheck | 2026-12-28 | a547e0015087cf10fc03f58f157e05f1b045a544 | 三星 SM-A146P · Cowork-test | 通过 | LS-6912-01 保存后停在题上 → LINE 里答完 → 成功 PG691225-936647；LS-6912-02 录入中从网页撤回 → 回「已撤回。」和【编辑】，没再推

真机记录 | erp.line.postback.precheck | 2026-12-28 | 4d06278ca328acedbb19919f0c034736fe07904f | 三星 SM-A146P · ERP-TEST | 通过 | LJ-6912-01 销售：LINE 里答应收科目、银行收款科目、仓库 → 出卡 → 保存 → 成功 SI691225-266973

真机记录 | erp.line.postback.precheck | 2026-12-28 | fdb7b804d1e80f77b61681b52cd293c4c414f10f | 三星 SM-A146P · ERP-TEST | 通过 | LX-6912-01 保存后停在题上 → 答「zz99」回「没有找到「zz99」」并重问同一题 → 答对 → 成功 PG691225-135511

真机记录 | cowork.line.postback.precheck | 2026-12-28 | fdb7b804d1e80f77b61681b52cd293c4c414f10f | 三星 SM-A146P · Cowork-test | 通过 | LY-6912-01 推送后停在题上 → 答「zz99」同样重问 → 答对 → 成功 PG691225-051792

没测到：接 Express 的那行、D-168、D-169（夜里没有 Express），留白班。

## 盘点扫码（D-180 改了共用的读码器，重点一遍）

真机记录 | erp.scan.line.stocktake.liff-camera | 2026-12-28 | fdb7b804d1e80f77b61681b52cd293c4c414f10f | 三星 SM-A146P · ERP-TEST，对着测试电脑屏幕 | 通过 | 菜单「盘点」→ 免密进页 → 开始盘点 → 扫描 → 相机授权「仅允许本次」→ 认出 PN00040 → 存 14、库里读回 14（STC-ENTRY-241564）。第一次点「不允许」：停在「去设置打开」的提示，等 6 秒多不再弹授权

真机记录 | cowork.scan.line.stocktake.liff-camera | 2026-12-28 | fdb7b804d1e80f77b61681b52cd293c4c414f10f | 三星 SM-A146P · Cowork-test，对着测试电脑屏幕 | 通过 | 同样步骤，存 13、库里读回 13（c266ded9-f392-4c28-ae5c-b4a4f498146c）。第一次点「不允许」：同样停住，8 秒不再弹授权

这个头上没重点：去设置打开后切回自动重开、永久拒绝（5a18dd266f 上过）。
