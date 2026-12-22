# 线上报错四类与 LINE 销售两条缺陷（2026-12-22，第一批）

证据：12-22 生产只读回读（只有计数与堆栈片段）；三星真机在 testerp 的 LINE 上发现两条销售缺陷。

| 现象 | 定因 | 修法 | 守住它的测试 |
| --- | --- | --- | --- |
| ERP 客户站 `$ is not defined`、读 undefined 的 `form` 等 10 条 | 同一次打开页面时断网：`libs`、`desk`、`product.js` 没下载到，整页全白，后面的脚本连环报错。本机拦掉这三个脚本，报错种类、条数、行列与线上逐条一致 | `desk/errors.js`：启动脚本没到就自动重新载入（最多两次），只回传一条真原因 | `tests/test-desk-errors.cjs`、`tests/test_desk_startup_scripts.py`、`tests/test_desk_first_load.py` |
| `createImageBitmap` 读 `imageOrientation` 失败 | `from-image` 取值 Chrome 112 / Firefox 111 / Safari 16 才认；Windows 7 / 8 的 Chrome 停在 109。照片没缩，原图上传 | `desk/photo.js` 一份给 Desk 与手机盘点页，旧浏览器改用 `<img>` 解码 | `tests/test-photo-shrink.cjs`、流程 `shared.upload.shrink-photo` |
| 测试站盘点导出 `a bytes-like object is required, not 'str'` | 手机盘点照片存在原件层，本站 File 只是登记文本；导出直接 `get_content()`，带照片的盘点必失败 | 经 `registered.content` 取；读不出的写明，照片多排后台 | `tests/test_erp_stock_count_export_photos.py` |
| `reading 'hide'`（1 次） | 出入库附件一次选几个文件连着重画，等完后读到还没画好的下一份 | 等哪份就收哪份的分页条（采购、销售、出入库） | 实验栈一次选 3 个文件实测；没有单独的自动测试 |
| LINE 销售答过客户，保存又让人选 | 答案按预排单号记，保存时没有号、号也会被别的单占掉 | 提交前按收单记，提交时转记到单据上 | 流程 `erp.line.sales-several`、`express/test_party_identity.py` |
| LINE 销售选「未付」，编辑页勾着「已付款」 | 销售表单对没有单据名的一律套新单默认「已付」 | 照带来的付款状态 | 流程 `erp.line.sales-several`、`tests/test-sales-form-paid.cjs` |

## 真机记录

没测的只能随第一批集成一起上真机，做完在这里补「通过」的行。

真机记录 | erp.line.postback.erp_save | 2026-12-22 | 743ab595f | 三星 LINE + testerp 线上版 | 不通过：销售同税号两个客户档答过仍存不了（改前的线上版，修好后待复验） | 现场 SL-6912-2201 留着复验，见 device-line 记录
真机记录 | erp.scan.line.stocktake.liff-camera | 2026-12-22 | a51f3b81f | 三星 LINE | 没测到：随第一批集成的真机一起做 | 改到的是盘点导出取照片与手机盘点页的照片压缩；读码与开相机没动
