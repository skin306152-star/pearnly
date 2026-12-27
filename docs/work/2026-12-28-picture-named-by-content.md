# 图片按内容起扩展名（D-185）

12-28，分支 `pearnly/receipt-image-ext-1228`，起点 main `b5c3a5987c`。

## 现象

收款凭证是手机当场拍的，「下载收款凭证」压缩包里那张叫 `FRCOL261228-D36E.png`，内容是 JPEG（三星 Chrome，line-2 真机登记）。
手机与多数看图软件按内容打开；按扩展名认格式的软件可能打不开。

## 原因

存的时候名字就错了，不是打包时写错：

- 压缩包里的扩展名照登记的文件名取（`collection/vouchers.py` 的 `_begin`），登记的文件名是上传那一刻交来的名字。
- 交来的名字出自框架自带的上传器。它的「拍照」在手机上是让系统相机拍一张（相机给 JPEG），读成数据地址后固定起名
  `capture_<时间>.png`、类型写 `image/png`（锁定版本的 `file_uploader/FileUploader.vue` 的 `capture_image`，镜像里读过原文）。
- 我们自己缩过的照片（`desk/photo.js`）改名成 `.jpg`，所以长边超过上限、被缩过的那些没有这个问题；没被缩的、和不经缩图的入口有。

## 修法

在收文件的共用层按文件头起名，字节不动：`pearnly_core.desk.heic.true_name(filename, head)`。只管 JPEG、PNG、GIF、WebP 四种
（文件头认得准、浏览器直接显示），只在名字本来就是图片扩展名、又和内容对不上时改；PDF、表格、没有扩展名的原样。

接在三处，所有产品的收文件都经过其中之一：

| 入口 | 位置 |
| --- | --- |
| 交原件层存的（ERP 收款凭证、采购 / 销售 / 库存附件、盘点照片、LINE 收单，Cowork 对账提交） | `originals.registered.put` |
| 框架原生上传的 File（附件侧栏、DMS、没配原件层时存本机的） | `desk.heic.convert_file`（`RegisteredFile.before_insert`） |
| Cowork 原件经服务器上传、对话里转成单据 | `files.service._heic_as_jpeg` |

## 同类核对

| 查过的 | 结论 |
| --- | --- |
| 收款凭证（网页上传、LINE 发来）→ `service.store_voucher` → `registered.put` | 本次一起修 |
| ERP 采购 / 销售识别原件、入库 / 出库 / 调拨 / 调整附件、盘点照片、库存引导 → `registered.put` | 本次一起修 |
| Cowork 对账提交的文件 → `registered.put` | 本次一起修 |
| Cowork 原件经服务器上传、对话附件转单据 → `_heic_as_jpeg` | 本次一起修 |
| 框架原生 File（三个产品的附件、DMS） | 本次一起修 |
| 付款转账凭证 `payments/proof.py` | 已一致：本来就按内容起名 |
| LINE 发来的图片 | 已一致：名字是我们起的 |
| 下载、打包的出口（收款凭证压缩包、「下载原件」跳转） | 不改：都照登记的名字给，名字对了它们就对 |
| Cowork 浏览器直传（`begin_direct` / `finish_direct`） | 没改：服务端手上没有字节，改名要从存放处读回文件头，名字还在幂等核对里；直传走的是 Cowork 自己的上传页，照片先经缩图改成 `.jpg`，没经缩图的原名照旧。留作后续评估 |
| CC 对话附件（`assistant/files.py`） | 没改：这里的名字只给对话用，不进下载打包 |
| 写着 `.heic` 的 JPEG | 有意不同：照旧不动（`heic.py` 开头的口径，已有用例守着） |
| 已经存下的旧记录 | 不迁：登记的名字不回改，旧凭证下载出来仍是原名 |

## 验证

- 先红后绿：`tests/test_heic_uploads.py` 新加两条，修之前 1 失败 1 报错，修之后 16 条过。
- 生产镜像里挂本分支源码逐份跑：`test_originals_registered`（24）、`test_cowork_originals_edge`（7）、`test_cowork_direct_upload`（25）、
  `test_erp_collection_slips`（23）、`test_originals_store`（5）、`test_recon_originals`（9）、`test_multipage_tiff`（21）、
  `test_cowork_into_document`（4）、`test_upload_files_on_disk`（6）、`test_erp_collection`（138）、`test_cowork_stocktake_upload`（6）、
  `test_cowork_upload_deferred`（2）、`test_cowork_line_intake`（98）、`test_assistant`（284）：全过。
- 真机：没测到（夜里只做了离线；要在手机上从框架上传器「拍照」传一张没被缩的照片，再下载凭证看扩展名）。
