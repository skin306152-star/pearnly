# 需求影响评估：识别上传限制统一放宽（主线总表第 17 条）

基线：origin/main 8cc7980d0；分支 pearnly/determined-mcnulty-7ea5e4（窗口 8）。

## 0. 需求原文与理解

- 用户 12-03 批（「好，就按这个做」）：我们自己加的识别限制不得无故比引擎严；各入口大小 / 页数 / 格式读共用层同一份定义。
  五项：① ERP 网页一页多票每张都录；② ERP 网页 20MB→40MB；③ ERP 识别与 CC 附件收 TIFF/BMP，CC 桌面版文件夹收 TIFF/WebP；
  ④ PDF 50 页→分段上限；⑤ Cowork 413 提示写 100MiB、实际 41MB。底稿：共享笔记 `Claude引擎官方限制-1203.md`。
- 不在范围：DMS 身份证 15MB / 只读首页（保留）；服务器 40MB 与排队上限（保护用，保留）；送引擎前缩到长边 2000（另评测）；
  Cowork 远程识别请求内联 20MiB（`ocr/remote/contract.MAX_CONTENT_BYTES`，大的走原件桶引用，不是用户可见限制）。

## 1. 现有同类与复用（盘点结果）

| 项 | 现在写在哪 | 改法 |
|---|---|---|
| 一份最大 40MB | `pearnly_core/originals/rules.UPLOAD_MAX_BYTES`（已是共用；CC 附件、代录资料区、ERP LINE/CC 收单都读它） | ERP 网页 3 个上传框（purchase/sales/stock-entry.js 写死 20MB）与 `recognition/originals.MAX_BYTES`（20MB）改读共用值；页面值由服务端写进 boot（同 CC 的 `upload_max_bytes`） |
| 识别收哪些图片 | `rules.IMAGE_EXTENSIONS` 已含 tif/tiff/bmp/webp/gif；但 CC 附件 `assistant/contracts.UPLOAD_EXTENSIONS`、Cowork 文件夹 `folder_intake/contracts.EXTENSIONS`、CC 桌面版 `folder_plan.EXTENSIONS`、`folder_fetch.FETCH_EXTENSIONS` 各写一份且没有 tif/bmp | 共用层加一份「识别收的格式」，CC 附件读它；零依赖的两处（folder_intake 契约、companion）照抄字面值，由测试锁成相等 |
| ERP 网页格式 | 上传框 `image/*`（浏览器层面收 tif/bmp）；服务端 `recognition/originals.KINDS` 用 `IMAGE_EXTENSIONS` 已收 | 服务端已收；`claude_ocr/pages.jpeg` 送引擎前统一转 JPEG，不用改，实测走通即可 |
| PDF 页数 | `rules.MAX_PDF_PAGES = 50`，原件检查 `checks.inspect`、ERP `recognition/inputs`、Cowork 提示「1–50 页」都读它 | 改成分段上限，见第 10 栏问题 1 |
| Cowork 413 | `post-file.js`、`intake-upload.js` 413 时写死「100 MiB」；实际卡在请求体 41MB | 413 改用共用词条 `upload.tooLarge`（已有、已批、带 MB 数，ERP/CC 在用），不新增文案 |
| ERP 网页一页多票 | `purchasing/recognition.py`、`sales/recognition.py` 把其余单放进 `additional`；网页只填第一张并弹「其余请分别上传」；LINE 每张出一张卡 | 见第 10 栏问题 2 |

结论：全部扩展现有；不新建模块。

## 2. Frappe 原生能力

上传框继续用原生 `FileUploader` 的 `restrictions.max_file_size`，只是数值来自服务端；提示用原生 msgprint。不涉及自定义 UI。

## 3. 按类通用

类别：「所有交识别的文件入口」。覆盖 ERP 网页（采购 / 销售 / 库存单附件 / 盘点照片共用 `recognition/originals`）、ERP LINE、ERP/Cowork CC 附件、
Cowork 网页上传、CC 桌面版文件夹。不覆盖：DMS（身份证口径保留）、POS 导出表格、付款凭证（`payments/proof` 10MB，非识别）、
ERP 收款凭证（`collection/api` 已用 `originals.MAX_BYTES`，随之变 40MB）。

## 4. 上下游数据

- ERP 单据流：多票另建的单都是草稿（见问题 2），不写账、不动库存，人确认后照常入账。
- Express：不涉及（只改收件口径）。
- CC 桌面版：文件夹扩展名由云端按任务下发（`rules[].extensions`），本机只认 `KNOWN_EXTENSIONS` 里的——所以 companion 必须加 tif/tiff/webp/bmp 并发正式版，
  否则云端下发了本机也不认。新加的扩展名走已有「新收扩展名先拍底」机制（`taken_extensions`），不会把文件夹里旧的 TIFF 补传。载荷形状不变，不升载荷版本。
- Cowork / DMS：Cowork 同受益；DMS 不动。

## 5. 隔离与权限

不涉及新权限；另建草稿用发起人身份、同一公司、同一开单能力（服务端 `guard.require`），与本单一致。

## 6. 入口

网页（桌面 / 窄屏同一上传框）、LINE、CC 对话附件、CC 桌面版文件夹逐个实测（任务书：25MB、60 页 PDF、一张 TIFF、一页多票，各走到识别结果）。拍照不涉及。

## 7. 共用件与连带回归

改到 `originals/rules.py`（`checks.py` 读它，原件服务、Cloud Run 核对共用）、`claude_ocr/segments.py`（若段数改）。施工时贴 `check-impact.py` 输出并逐入口实测。
**部署注意**：`checks.inspect` 也跑在甲骨文原件服务和 Cloud Run 上——只换生产镜像，浏览器直传的 60 页 PDF 仍会被甲骨文 / Cloud Run 按 50 页拒。上线要同批更新甲骨文 claude-ocr / 原件服务（deploy.sh）和 Cloud Run cowork-ocr（按修订版名切流量）。

**部署步骤（同一批，缺一不可）**：
1. 生产镜像：`scripts/production/deploy.sh`（先 `--dry-run`），ERP 迁移带 `ERP LINE Intake` 来源选项 `web`。
2. 甲骨文 claude-ocr（同进程带原件服务，镜像 `infrastructure/claude-ocr`，打进 `pearnly_core.originals`、`claude_ocr`）：用 deploy.sh 更新；换生产镜像不会自动更新它。带上 `rules.MAX_PDF_PAGES` 128、`segments.MAX_SEGMENTS` 24。
3. Cloud Run cowork-ocr（`infrastructure/cloud-run/cowork-ocr.Dockerfile` 打进 `originals/rules.py`、`checks.py`）：发新修订版后**按修订版名**切流量，不用 `--to-latest`，切完回读环境变量。
4. 上线后线上复验：Cowork 网页直传 60 页 PDF 不被拒、识别走完（测试环境挂源码换不到这两处，拼车 #8 记「没测到」）；ERP 网页 60 页同查。

## 8. 存储与成本

无新增固定月费。单份最大仍 40MB；页数上限提高后单份最多扣 128 页识别费（按页计费，用户上传多少扣多少，口径不变）。
时间：128 页约 16–19 段，每段几十秒到一分多钟，ERP 网页后台任务 `JOB_TIMEOUT = 1800` 秒可能不够，见问题 1。

## 9. 删除、作废、追溯

另建的草稿与手工新建草稿相同：可删、可作废；共用同一原件登记 File（多张单挂同一原件，删一张不删原件）。

## 10. 要主会话定的事

1. **页数上限取多少**：分段读每段不是净推进 8 页（下一段从本段最后一张单的起始页重读）。一页一票时净推进 7 页，16 段只保证读完 113 页；
   超出的页 ERP 整份拒收、Cowork 标「读不出」。建议：`MAX_PDF_PAGES = 128`，`MAX_SEGMENTS` 16→24（净推进 ≥6 页都能读完），
   ERP 网页任务超时 1800→3600 秒。备选：不动段数，页数上限写 112。
2. **ERP 网页一页多票怎么「每张都录」**：建议服务端在识别完成时把第 2 张起各建一张**草稿**（同公司、同原件附件、识别结果预填、来源 OCR），
   当前页照旧填第一张；页面提示改成「另建了 N 张草稿」并列出链接（新文案，四语）。旧词条「仅填入第一张，其余请分别上传」删除（改已有文案，按规矩登记 copy-approved）。
   备选：不另建，只提示——不满足用户口径，不建议。
3. （无需定，告知）TIFF/BMP 送 Claude 前本来就统一转 JPEG（`claude_ocr/pages.jpeg`）；多帧 TIFF 只读第一帧，与现在「图片算一页」口径一致，不另做多帧拆页。

## 11. 验收

逐入口：ERP 网页采购 / 销售、ERP LINE、ERP CC 附件、Cowork 网页、Cowork CC 附件、CC 桌面版文件夹 × {25MB 文件、60 页 PDF、TIFF、一页多票}，
走到识别结果并读回（ERP 读回草稿张数与金额；Cowork 读回识别行）。Cowork 41MB 以上文件读回提示为「超过 40 MB」。
需借：testerp/testcowork（testenv live）、CC 桌面版测试机（发 staging 包），排队问主会话。

## 12-03 主会话审定（按建议）与施工记录

审定：页数 128、段数 16→24、ERP 网页后台识别超时 1800→3600 秒；网页一页多票第 2 张起各建一条待提交记录（同 LINE / CC）；
文案改动由主会话转用户看，确认后再登记 `copy-approved`。上线同批更新甲骨文原件服务与 Cloud Run cowork-ocr（主会话排部署）；
CC 桌面版文件夹扩展名随下一版正式版。

### 改了什么（按入口）

| 入口 | 改动 | 位置 |
|---|---|---|
| 共用层 | `MAX_PDF_PAGES` 50→128；新增 `RECOGNITION_TYPES` / `recognition_type()`（能交识别的类型一份） | `pearnly_core/originals/rules.py` |
| 共用层 | 分段 `MAX_SEGMENTS` 16→24（一页一票净推进 7 页，24 段读得完 128 页） | `pearnly_core/claude_ocr/segments.py` |
| 共用层 | 启动信息加 `pearnly_upload_max_bytes`（= `UPLOAD_MAX_BYTES`，页面读它） | `pearnly_core/desk/upload.py` |
| ERP 网页 | 采购 / 销售 / 库存单附件上传框 20MB→读启动信息（40MB）；服务端 `recognition/originals.MAX_BYTES` 读共用值 | `public/desk/*-entry.js`、`recognition/originals.py` |
| ERP 识别（网页 / LINE / CC 收单） | 收的类型改读 `recognition_type`：新收 TIFF / BMP / GIF（原来只 jpeg/png/webp/heic/pdf） | `purchasing/recognition.py`、`sales/recognition.py` |
| ERP 网页 | 一页多票：第 2 张起各建一条待提交记录（`ERP LINE Intake`，来源新增 `web`），页面弹「另建了 N 张草稿」列链接，新标签页用 LINE 卡片同一个编辑页打开提交；提交来源记「识别」 | `integrations/intake.keep_web`、`recognition/background.run`、`transactions.js more_records`、DocType 来源选项 |
| ERP 网页 | 后台识别超时 1800→3600 秒 | `recognition/background.py` |
| CC 对话附件 | 收 .tif/.tiff/.bmp；收件时按文件头转 JPEG（同 HEIC；对话模型不收这两种，多帧 TIFF 取第一帧） | `assistant/contracts.py`、`assistant/files.py`、`desk/heic.needs_jpeg` |
| CC 桌面版文件夹 | 收 .tif/.tiff/.webp/.bmp（云端契约与小助手同一组）；旧云端不下发 / 1.5 前没记扩展名的底按原来那组（`LEGACY_EXTENSIONS`），新收的几种走「先拍底」，文件夹里原有的不补传；文件夹取进对话也收这几种 | `folder_intake/contracts.py`、`companion/folder_plan.py`、`folder_fetch.py` |
| Cowork 网页 | 413 提示照实说 40MB（共用词条 `upload.tooLarge`，原写 100 MiB）；超页数提示改用现成的「PDF 超过允许的页数上限」（原句写死「1–50 页」） | `public/desk/post-file.js`、`intake-upload.js`、`files/service.py` |
| Cowork 网页直传 | 12-03 主会话定：上限维持原件存储的 100 MiB（直传不经站点请求体，不受 41MB 限制；经服务器的入口才是 40MB）。两个数都从共用层读（`MAX_FILE_BYTES` / `UPLOAD_MAX_BYTES`），提示按实际走的那条路说：直传超限、原件写入超限都改用共用词条 `upload.tooLarge` 带 `MAX_FILE_BYTES` 的 MB 数（原句写死「100 MiB」） | `files/service.py`、`files/guard.py` |

不改：DMS 身份证；服务器 40MB；Cowork 直传上限 100 MiB（数改从共用层读）；Cowork 谷歌路线 `OCR_IMAGE_DIRECT_MAX_PAGES` 50（超过改走 Vision + 文字，不是拒收；生产全走 Claude）。

### 文案变动清单（用户 12-03 在主会话确认，原话「可以」）

| 位置 | 改前 | 改后 | 性质 |
|---|---|---|---|
| ERP 网页采购 / 销售识别完一页多票 | 该文件包含 {0} 张单据，仅填入第一张，其余请分别上传。 | 该文件包含 {0} 张单据，另建了 {1} 张草稿。（下面列出每张的单号 · 对方，点开在新标签页编辑提交） | 改已有文案，登记 copy-approved |
| Cowork 网页上传超过请求上限（413） | 上传文件超过 100 MiB 上限。 | 文件超过 40 MB | 改用已有词条 `upload.tooLarge` |
| Cowork 网页直传超过存储上限 | 上传文件超过 100 MiB 上限。 | 文件超过 100 MB | 改用已有词条 `upload.tooLarge`，数从共用层读（用户 12-03 在主会话确认，原话「可以，就这样改」） |

Cowork 直传那句：代码改引用已有词条 `upload.tooLarge`，词条本身与四语译文都没变；`check-copy.py --approve` 回「没有未登记的改动」，copy-approved.tsv 无需新增（12-03 跑过）。原句「上传文件超过 100 MiB 上限。」仍留在词典里（`files` 以外无引用时随下次词典清理）。
| Cowork 上传 PDF 超页数 | PDF 必须为 1 至 50 页。 | PDF 超过允许的页数上限。 | 改用已有词条（`ocr.too_many_pages` 那句） |

ERP 那句四语（同一意思）：
- en：This file holds {0} documents; {1} more drafts created.
- zh：该文件包含 {0} 张单据，另建了 {1} 张草稿。
- th：ไฟล์นี้มีเอกสาร {0} ฉบับ สร้างฉบับร่างเพิ่มอีก {1} ฉบับ
- ja：このファイルには {0} 件の書類があります。下書きを {1} 件追加で作成しました。

另建出错时不再兜底说「仅填入第一张」：整次识别撤回（识别费不记），页面说识别失败、可重试。

### 实测计划与未测（主会话 12-03 排定）

- testenv（testerp / testcowork）排队中，主会话通知后再起。识别费上限 3 美元，记进 round12/ocr-spend.md。
- 60 页 PDF 只在 ERP 网页、Cowork 网页各一份（页数上限是共用的一处）；其余入口（ERP LINE、ERP / Cowork CC 附件）用小文件验 25MB、TIFF、一页多票。
- **未测：CC 桌面版文件夹收 TIFF / WebP / BMP**——放到发正式版前，与 D、write-needs-ledger、precheck-vat-history 同一轮在测试机上测（装本分支打的包；验：新任务收 TIFF 走到识别结果；老任务文件夹里原有的 TIFF 不补传、之后放进来的照常收）。

### 代码审查（code-review medium，12-03）

- 已修：BM 开头的文本附件（如 BMW 开头的 CSV）会被当成 BMP 转 JPEG 而被拒 → BMP 再核文件头保留字段（2e4b973b8）。
- 已知、不改：谷歌路线（Document AI 逐页读）放到 128 页后，LINE / CC 收单的识别任务可能超出执行器 600 秒时限、靠检查点续读。生产全部租户走 Claude（分段有检查点），不受影响；只有仍在谷歌路线的租户可能遇到。

## 真机记录（拼车 Cowork 车，窗口 5，testcowork，车头 7da006c34 含 995d66476）

| # | 入口 | 结果 | 证据 |
|---|---|---|---|
| 9 | Cowork 网页录入工作台，45MB .heic（经服务器） | 通过 | begin_upload 回 direct 0 → files.api.upload 413 → 行内「失败 · 文件超过 40 MB」 |
| 10 | Cowork CC 对话附 TIFF | 通过 | 显示为 .jpg 并识别 |
| 11 | Cowork 网页录入工作台传 TIFF | 通过 | 识别出单 A261205-00101（税务发票） |
| 8 | Cowork 网页直传 60 页 PDF | 没测到 | 直传页数在甲骨文原件服务 / Cloud Run 上核，测试环境挂源码换不到；部署后线上验 |
| 1–7 | ERP 七项 | 见下表 | ERP 车 |

第一次 #9 用 54MB PDF 走了直传、未被拦：直传按原件存储上限 100 MiB 收（主会话 12-03 定维持），属清单写错；同时把直传那句改成从共用层读数（见上）。

## 真机记录（拼车 ERP 车，窗口5 接手，testerp 网页 + 内置浏览器，车头 efcbb8544 含 e0e8f419c，2026-12-03 22:53–23:05）

| # | 入口 | 结果 | 证据 |
|---|---|---|---|
| 1 | 采购 → 上传 F1（4 页 23.12M） | 通过 | 收下、不再报「存档文件必须包含文件指纹」；拆 2 张（4 页是两票各重复一次），PE2569-000038 / 000039 都提交，两张共用指纹 |
| 3 | 销售 → 上传 F3（TIFF） | 通过 | 识别出单、字段带出；右侧预览显示票面图（ea6679f0b，服务端绘制） |
| 4 | 销售 → 上传 F4（一页两票），两种提交顺序 | 通过 | 先交第一张：SI2569-000021 / 000022；先交草稿：SI2569-000023 / 000024；不再报「单据已存在」，草稿预览单号不再与第一张同号 |
| 2 | 60 页 PDF | 没测到 | 页数在原件服务（甲骨文 / Cloud Run）上判，测试环境换不到；部署后线上验 |
| 5 | 采购 → 上传 >41MB | 没测到 | 测试副本无此文件；同一共用上限已在 Cowork #9（45MB .heic →「文件超过 40 MB」）验过 |
| 6 | ERP LINE 发 TIFF / 一页两票 | 没测到 | 本轮未上机 |
| 7 | ERP CC 对话附 TIFF / CSV | 没测到 | 本轮未上机 |

前几轮不通过的已修：F1 / F4 缺 `file_hash`（89cecf14e）、F4 兄弟单互判重复（5a42a4170）、TIFF 无法预览（ea6679f0b）。
留下的测试数据（testerp，Pearnly，均未写 Express）：SD-231250 / 231252 / 231255 / 231257、PUR-2026-231260 / 231262。
