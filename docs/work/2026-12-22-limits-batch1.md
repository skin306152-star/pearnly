# 写死的限制整改 · 第一批（2026-12-22）

分批表：`docs/work/2026-12-14-limits-audit.md`。这一批取「真实规模必碰的 16 条 + 一碰就丢数据的 7 条」里只动服务端与网页的。
分支 `pearnly/limits-batch1-3ec57d`，基线 `f0ca030b1`。口径（用户 12-14）：上限要有必要理由并写在定义处；超出时分批续做或明说，
不许悄悄截断。

## 逐条

| 条 | 原限制 | 新做法 | 理由写在 | 测试 |
|---|---|---|---|---|
| H17 DMS 客户快照 | 压缩前 24MB；放不下报「不完整」，白天写回失败只留日志 | 按落库字节 20MB（一行三格仍在 MariaDB 64MB 包内），读取端放行的 3 万客户放得下；放不下报「数据量超过读取上限」并进站点错误记录（一天一条） | `snapshots/store.py` | `test_dms_snapshot_storage` |
| M6 工具结果 | 5 万字硬切在 JSON 中间 | 整条去掉清单末尾的行，仍是完整 JSON，写明列了几条共几条、怎么取其余 | `assistant/contracts.py` | `test_assistant` |
| M1 账套目录（服务端一半） | 每类 2 万条、科目 3000 条，超出丢掉；满了不并新建行 | 不限行数，总量由请求体上限管 | `wire/report_rules.py` | `test_express_new_item_negallow` |
| H3 ERP 代录收单 | 单据 500、收单 200、再截到 50 | 取全；总量交共用层 1000，超过照实拒 | `express/operator.py` | `test_cc_intake` |
| H4 每分钟补交 | 每类最旧 100 张，要人处理的占位 | 库里只取会自己往下走的，全部看；一轮最多 120 秒，下一轮从停下处接着 | `express/push.py` | `test_erp_express_direct` |
| H5 代录等电脑 | 全站 200 行 | 开着的任务里全部 | `express_operator/tasks.py` | `test_express_operator_tasks` |
| H6 待处理（ERP 一半） | 每类最新 500 张、页面 200、CC 50 | 列表与计数按全部算；页面、引导翻页取全；CC 带 `offset` | `express/pending.py` | `test_erp_cc_chat_push`、`test_assistant_ui` |
| H7 同一原件的票 | 100 张 | 翻页取全 | `intake-upload.js` | `test-intake-push-waiting.cjs` |
| H8 记住的选择 | 每类显示 30、读 200（ERP 50；Express 历史 200 家） | 全部给；卡上一类先露 30 条、「显示更多」、多于 30 条有搜索框；CC 带 `choices_search` | `companies/choices.py` | `test_cowork_companies`、`test_assistant_ui` |
| H9 计费导出 | 每张表 5000 行 | 翻页取全 | `billing_www.py` | `test_exports` |
| H10 LINE 排队的票（含 Cowork M18） | 只存 30 分钟会话，收款会盖掉 | 没出卡的票另存一份名单（共用 `line_ui/waiting.py`），回话末尾「还有 N 张」+【继续】，点了或点旧按钮从头接着问 | `line_ui/waiting.py` | `test_line_intake`、`test_cowork_line_ask` |
| H11 公司说明里的文件夹 | 3 台电脑 | 20 台，多的写还有几台 | `companies/context.py` | `test_cowork_companies` |

开工核对时已在主线修掉的：M2（账套即时同步 50 本，`e69da0452`）、M5（复核卡 200 行，`5db32a690`）、H16（明细去重，`5dcc7d4c6`）。

## M1 的两端约定

旧桌面版（1.12.49 及以前）每类读到 2 万条、科目读到 3000 条就停，不说。服务端按恰好这么多条认作没报全；新桌面版读全，并用
`catalog.truncated`（没报全的表名列表，报全了给空列表）和 `accounts_truncated`（真 / 假）明说。没报全时，没读到不当成账套里没有：不自动定
「新建」，记过的对方档和科目照用，交电脑写入时按账套现状认；物料照问人。定义在 `cc_desktop/wire/report_rules.py`，两端由
`tests/test_companion_contract.py` 的 `CatalogCompleteness` 守住。账套主档存一行的上限四处统一成 32MB（`connections/model.py`）。

H6 的 Cowork 一半：分支 `pearnly/limits-pending-cowork`（基于集成分支），待处理的列表、计数、代录去重、早报、引导清单都按全部算；引导先按月份筛再翻页，不再先截 200 张。2 万张在内存里分类 0.2 秒（不含取数）。

H1、H2 另在 `2026-12-22-guide-split-batches.md`；没进这一批的：H13、H14、H15 归第二批末尾；
H12、M3、M4 与 M1 的桌面一半归第三批。桌面一半没改之前，电脑仍只报前 2 万条。

## 真机

要在测试官方号走：连发 4 张票，答到第 2 张时去点「收款」再取消，回话末尾应有「还有 N 张」+【继续】，点了接着问；另一次停 31 分钟后点旧按钮，应从没出卡的那张重新问。

真机记录 | cowork.line.postback.precheck | 2026-12-22 | cf08d4ba3 | 未上真机 | 没测到：要真 LINE 官方号与三星，等拼车窗口安排
真机记录 | erp.line.postback.erp_item | 2026-12-22 | cf08d4ba3 | 未上真机 | 没测到：要真 LINE 官方号与三星，等拼车窗口安排
真机记录 | erp.line.postback.precheck | 2026-12-22 | cf08d4ba3 | 未上真机 | 没测到：要真 LINE 官方号与三星，等拼车窗口安排
