# 限制核查附录：frontend（子代理原始结果）

只读核查，2026-12-14，基线 a70570e4a。高、中两级已在总表 [2026-12-14-limits-audit.md](../2026-12-14-limits-audit.md) 复核去重；本附录低级条目为子代理初判，未逐条复核。

文中路径都相对仓库根目录 仓库根目录；以 `assistant/`、`originals/` 开头的都在 `apps/pearnly_core/pearnly_core/` 下。

```markdown
# 前端模块限制核查（frontend）

| 严重 | 值 | 文件:行 | 影响入口 | 依据 | 超出行为(A/B/C/D+说明) | 真实会碰到? | 判断与建议 | 多处重复 |
|---|---|---|---|---|---|---|---|---|
| 高 | 导出每张表 5000 行 | apps/pearnly_core/pearnly_core/billing_www.py:189-191（`limit=5000`，`_ocr_rows(...,5000)`）；控制站 apps/pearnly_control/pearnly_control/billing_api.py:224 也钳到 5000 | ERP/Cowork/DMS 网页「订阅与充值 · 记录明细」导出（public/desk/home.js 调 `billing_www.export_records`） | f6f954f68 自定，无注释 | A：扣费、充值、识别三张表各按新到旧取 5000 行，更早的悄悄丢掉。数行函数只数到阈值+1，页面和文件里都没有提示 | 会。一个事务所 42 本×每月约 300 张≈1.26 万条识别记录，导一个月就超 | 不合理。导出应分批取全量；确要设上限就在文件里写明“只导出了最近 N 行” | 5000 在 core 与 control 各写一份 |
| 中 | 一次附件张数前端不限、不排队；附件说明拼进消息正文，正文上限 20000 字 | frontend/assistant/src/components/assistant-ui/attachment.tsx:493-501；frontend/assistant/src/lib/desktop.ts:185；frontend/assistant/src/lib/managed-agents/events.ts:228-236；服务端 assistant/contracts.py:25、82 | CC 对话（网页 / CC 桌面版）点「+」多选或拖入 | 9581ebc60 自定 | D：每份附件在正文里约占 63+2×文件名长度个字，约 140–230 份就超 20000。发送被拒，回英文原句 “message too long”（没有词条键），用户看不出是附件太多。另外所有文件选中即同时上传；web/multipart.py 注释记过 15 份同时传就让网页容器撞上限 | 会。一次拖入一个月约 300 张油票照片 | 不合理。前端按服务端同一个数先拦，并说清“一次最多约 N 份”；上传排队、限并发（如 3）；附件说明不要计入用户正文长度 | TEXT_MAX 在 contracts.py 与 local_messages.py:15、stopped.py:16 各写一份 |
| 中 | 上传单份 40MB | originals/rules.py:30；assistant/contracts.py:32（复写一份）；页面读 www/assistant.py:31 → frontend/assistant/src/lib/frappe.ts:143-165、attachments.ts:157-159；Desk 读 desk/upload.py:21 | 全部网页上传、CC 对话、LINE、CC 桌面版文件夹 | ef46a95a0：密扫 50 页约 28MB，留 8% 余量；租户 nginx 模板 41m | B：选中时当场拒收并说明“文件超过 40 MB”；413 也说同一句。前后端一致 | 会贴线。70 页密扫约 39MB | 值合理，提示准确。建议超限时引导用户拆分 PDF；考虑放宽到 60MB（预览已读 60MB，见 assistant/files.py:647） | 3 处（rules、contracts 复写、nginx），有测试核对 |
| 中 | 写入计划“跳过”清单只列 50 张 | assistant/write_plan.py:34 `SKIPPED_SHOWN`；frontend/assistant/src/components/tool-uis/write-plan.tsx:100-126 | CC 对话代录 / 写入计划卡 | 33817b8bf 自定 | D：标题显示全部张数（如 300），点「显示更多」只到 50 张，没有“其余 N 张未列出” | 会。整月都被挡（没账套等）时 | 值合理，处理不合理。补一行“另有 N 张未列出”，或给翻页 | 前端 SKIPPED_ROWS=5 是 UI 收起 |
| 中 | 月结台账异常最多 200 条 | apps/pearnly_cowork/pearnly_cowork/companies/ledger.py:31 `LIMIT_MAX`；frontend/assistant/src/lib/month.ts:81、115；frontend/assistant/src/components/month-ledger.tsx:243 | CC 侧栏「本月台账」卡 | 509230aab 自定 | B/D：显示“另有 N 条未列出”，但没有入口查看其余 | 会。300 张/月、异常多的客户 | 给“查看全部”翻页，或跳到待处理列表 | 单据数另有 LEDGER_MAX=5000（显示“仅统计部分单据”） |
| 中 | 引导卡等待自动重取：12 次（约 4.3 分钟）/ 复核等读账套 40 次（约 20 分钟） | frontend/assistant/src/lib/guide-run.ts:208-215；frontend/assistant/src/components/tool-uis/guide-run-card.tsx:388-397 | CC 引导（识别中、等电脑读账套） | 4b2b8dab9、4f3ce2074 自定 | D：次数用完就停转圈、不再自己取，原因句照旧；只有服务端再发新版本事件才刷新，用户以为卡死 | 会。70 页识别、1GB+ 账套读取可能超过（读账套失败部分已在修） | 次数用完后改为低频（如 60 秒）继续取，或显示“仍在等待，点此刷新” | 无 |
| 中 | 列表筛选最多 20 条；不在白名单的字段或运算符直接丢掉 | apps/pearnly_core/pearnly_core/desk/list_filters.py:21、40-58 | ERP/Cowork 网页各列表（筛选按钮） | 4f9e37ee1 自定，docstring 写明“不报错” | A：多出的条件、不认识的条件悄悄不生效，列表比用户以为的范围大 | 少见 | 丢掉时回一个 `ignored` 计数，页面提示“有 N 个条件未生效” | 无 |
| 中 | 提问卡最多 4 题、每题最多 4 个选项 | frontend/assistant/src/components/tool-uis/ask-shared.ts:68、75 | CC 对话提问卡（ask_user） | 照 Claude AskUserQuestion 的外部规格 | A：模型多给的题和选项悄悄丢掉，模型拿到的答案缺题 | 少见 | 截掉时在工具结果里告诉模型“第 5 题起未显示” | 服务端 ask.py 另有 HEADER_MAX/TEXT_MAX |
| 中 | 团队备注 500 字（输入框 maxLength） | frontend/assistant/src/components/company-cards.tsx:72、378 | CC 公司卡备注 | 注释写“同服务端” | A：粘贴超长文字时浏览器悄悄截断 | 少见 | 改成超了显示计数并拦下，不要静默截断 | team_notes.py:17 TEXT_MAX=500 |
| 低 | 充值凭证 10MB | apps/pearnly_core/pearnly_core/public/desk/home.js:263；apps/pearnly_core/pearnly_core/payments/proof.py:8 | 网页充值上传凭证 | 14f0bb600 | B：上传框按 10MB 拒收 | 不会 | 合理；前端改读服务端注入的值 | 两处各写 10MB |
| 低 | 浏览器上传前把照片长边缩到 2400 | apps/pearnly_core/pearnly_core/desk/upload.py:10；apps/pearnly_core/pearnly_core/public/desk/product.js:379-412 | Cowork 录入、ERP 采购/销售/库存录入 | 73ac925cb；与识别 OCR_IMG_MAX_LONG_EDGE 对齐 | A（有文档说明）：原件永久变成缩小版；识别那边的值可用环境变量调，这里写死 | 一页多张票时每张像素少，但识别本来也缩到 2400 | 改读识别同一个配置，以免运维调大后前端仍按 2400 缩 | 两处（识别那份可配置） |
| 低 | 手机 PDF 逐页最多显示 100 页 | frontend/assistant/src/components/results-panel.tsx:263、286-306 | CC 对话结果面板（触屏设备） | 72052bb18 | D：超过 100 页只多一个下载按钮，没写“仅显示前 100 页” | 不会（70 页） | 加一句提示 | 服务端 PAGE_MAX=500 |
| 低 | 导出：1000 行以内当场给文件；后台任务限时 25 分钟；文件留 1 小时 | apps/pearnly_core/pearnly_core/exports/service.py:33、35-36 | 三个产品的所有导出 | 263786d3f | C：超 1000 行自动转后台并推送。超时为 B，但只回通用句“The export could not be created.”，不说是超时；过期提示准确 | 少见 | 超时单独给一句；前端等待不设放弃（product.js:451-473），但刷新页面后找不回任务 | 无 |
| 低 | 引导卡取卡重试 5 次×800ms | frontend/assistant/src/components/tool-uis/guide-card.tsx:268-297 | CC 引导卡 | 自定 | D：约 4 秒仍取不到就按空卡显示 | 少见 | 改为退避重试，或显示“加载中”加重试按钮 | 无 |
| 低 | 引导卡附件逐份上传，一份失败后面的全停 | frontend/assistant/src/components/tool-uis/guide-inputs.tsx:317-336 | CC 引导的文件题 | 自定 | D：只显示最后一个错误，不说哪几份没传；有多份被拒时也只显示最后一个原因 | 少见 | 逐份记结果，失败的继续传下一份，最后汇总 | 无 |
| 低 | 定时任务读账套目录 330 秒放弃 | frontend/assistant/src/components/scheduled-tasks.tsx:665、793 | CC「定时任务」设置 | 8c0c69e6f | B：报 ERR_TIMEOUT | 少见 | 合理 | 无 |
| 低 | 提醒时间最多 3 个 | frontend/assistant/src/components/scheduled-tasks.tsx:180 | CC 定时任务 | 同服务端 | B：按钮不再出现 | 不会 | 合理 | apps/pearnly_cowork/pearnly_cowork/folder_intake/contracts.py:685 另写一份 |
| 低 | 电脑连接列表 `limit=100`（4 处） | frontend/assistant/src/lib/companies.ts:237；frontend/assistant/src/components/settings.tsx:940；scheduled-tasks.tsx:151、1293；mrerp-connect.tsx:59 | CC 设置、定时任务、刷新账套 | 服务端钳到 100（connections/service.py:343），且先 LIMIT 后按权限过滤 | A：超 100 条的悄悄不列 | 不会（4 台电脑） | 合理；按权限过滤应放进 SQL | 4 处各写 100 |
| 低 | DMS 编辑器付款最多 6 笔 | frontend/src/lib/dms-editor.ts:286 | LINE 编辑器 | 972505223，等于付款渠道数 | B：按钮置灰 | 不会 | 合理 | 服务端 PAYMENTS_MAX=20 |
| 低 | 改动预览 5 行、单号显示 3 个 | frontend/assistant/src/components/tool-uis/approval-bar.tsx:42；ask-shared.ts:217 | CC 确认卡 | e70d08b5a | D：写“还有 N 项”，但不能展开 | 少见 | 可加展开 | ask-shared 注释说同服务端 shown_label |
| 低 | 旧 Vue 采购/收单页 `limit:50` | frontend/src/pages/cowork/IntakePage.vue:148；frontend/src/pages/purchase/PurchasePage.vue:98 | 无（router.ts 已不路由，死代码） | README 写明仅作迁移对照 | A | 不会 | 删除 | 无 |
| 低 | 有翻页或「显示更多」的 UI 分页 | ROWS_SHOWN/SKIPPED_ROWS/FIRST_ROWS=5、GROUP_SHOWN=8、FIRST_SHOWN=5、CHOICES_PAGE=50、SEARCH_PAGE=20、operator PAGE=50、CLIP_LINES 12/1500 字、Desk 列表 20/100/500/2500 | CC 各卡片、Desk 列表 | — | C | — | 合理 | SEARCH_PAGE 在 guide-run.ts 与 ask-shared.ts 各写一份 |

纯内部细节（不展开）：client_errors.py 限流 30/300/10/100；warmup.py USER_LIMIT=200、BUDGET 180s；boot_messages MAX_AGE；web/multipart.py SPOOL 1MB；exports.sweep 每次 500 条；侧栏排序 SYNC_LIMIT=300、GROUP_LIMIT=60、LIST_BYTES 7K；STARRED_MAX=100（同 sessions.LIST_LIMIT）；TITLE_MAX=60；step-subject 40 字；通知摘要 120 字；reducer snippet 400；stall-report 截断；草稿留 7 天；STALL_MS 30s；补拉间隔 1.2s/6s/8s/30s；OPEN_GATE_MS 30s；push 就绪 15s；导出前端兜底轮询 20s/5s；viewer 页图重试 3 次；进度轮询 1.5s。
```

高、中两级摘要：

**高**
- 账户中心「记录明细」导出：扣费、充值、识别每张表只取最新 5000 行，更早的悄悄丢掉，没有任何提示（`billing_www.py:189`）。按 42 本、每月约 300 张算，导一个月就超。

**中**
- CC 对话一次拖入或多选附件：前端不限张数、全部同时上传；附件说明计入 2 万字正文上限，约 140–230 份时发送失败，只回英文 “message too long”。
- 上传单份 40MB：前后端一致、提示准确，但 70 页密扫约 39MB，贴着上限；这个数在 `contracts.py` 里还复写了一份。
- 写入计划的“跳过”清单服务端只列 50 张，「显示更多」到 50 就停，不说其余还有多少张没列出。
- 月结台账异常最多 200 条，只写“另有 N 条未列出”，没有入口查看其余。
- 引导卡等待自动重取：约 4.3 分钟 / 20 分钟后停转圈、不再自己刷新，大文件识别、大账套读取会碰到。
- 列表筛选超过 20 条或字段不在白名单时，条件悄悄不生效，列表范围比用户以为的大。
- 提问卡多于 4 题或 4 个选项时悄悄截掉，模型拿到的答案缺题。
- 团队备注输入框 500 字上限，粘贴超长文字时被浏览器静默截断。
