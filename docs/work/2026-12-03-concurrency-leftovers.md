# 并发 / 队列三条既有缺陷（窗口 11，12-03；窗口 6 清单 #9–#11）

- 评估（主会话 12-03 审定）：共享笔记 `窗口11-评估-并发队列既有缺陷9-11-1203.md`；来源：共享笔记「已知问题与结论.md」11-28、11-30 三条。
- 分支 `pearnly/concurrency-leftovers`，基线 origin/main = 5409d7603。与 `pearnly/series-lock` 不改同一文件。

## #9 按任务名去重排队撞上刚过期的旧任务

- 根因（锁定版本源码核过，Frappe 16.33.0 / RQ 2.6.1）：`frappe.enqueue(deduplicate=True)` 在调用当下 `get_job` → 旧任务已结束就 `job.delete()`；
  `Job.delete` 重读状态键，哈希刚好过期读回空，抛 `InvalidJobOperation`，这次没排上（异常同步抛给调用方）。
- 改：共用层 `pearnly_core/transaction/queue.enqueue_once`：只接这一个异常、不带去重补排一次（旧任务已不在，不会多出一件）。
  会撞上的 5 处改用它：代录回执刷新 `express_operator/feed.receipt`、AI 用量 `assistant/usage.request`、ERP 点读 MR.ERP 菜单 `mrerp/choices.request_read`、
  ERP 重读 MR.ERP 目录 `mrerp/catalog.refresh`、Cowork 点读 MR.ERP 菜单 `connections/mrerp_menu_reader.dispatch`；`express/live.touch` 删掉自写那段改用它。
- 其余 36 处（任务名每次不同撞不上，或有每分钟 / 每小时兜底，逐处分类见已知问题 11-28 条）不动；`scripts/check-enqueue-dedupe.py` + 基线
  `scripts/enqueue-dedupe-baseline.json`：新写 `deduplicate=True` 拦，只许减少。接进 Development checks。
- 测试：`tests/test_enqueue_once.py`（补排、别的异常照抛、5 处 + touch 都经它、闸门）；`tests/test_ledger_instant_sync.py` TouchQueued 照旧过。

## #10 收款占用只读前 10000 行明细

- 根因：`collection/service.reserved` 先按单号读 `MAX_INVOICES * 200` 行明细（所有账套、所有状态，发票号每年每家都重复），再在内存里按账套过滤；超出的静默截断，占用少算。
- 改：`_reserving_lines` 明细按页读完（每页 1000，读到不满一页为止），所属收款记录按批过滤本账套 + 占用中 / 已写入；结果口径不变。
- 测试：`tests/test_erp_collection.py` `test_same_numbers_in_other_books_do_not_crowd_out_this_books_reservation`（每页压到 2 行、别家同号明细排在前面）。

## #11 先查再插

- ERP 默认收银台 / 默认公司：两个 DocType 加隐藏唯一列 `default_key`（默认台 = 公司名、默认公司 = `default`，其余空；唯一索引允许多个空）。
  控制器 `validate` 随 `is_default` 同步写它，取消别的默认时一起清；`ensure_default` 在保存点里插 / 设默认，撞 `DuplicateEntryError` 回保存点、
  加锁读先到的那行（加锁读看得到别人刚提交的行）。`create_terminal` 取消旧默认时一起清键。
- 补丁 `v1_36_default_keys`（post_model_sync）：存量每家公司最早那台默认台、最早那家默认公司填键；并发留下的多余默认**只取消默认标记、不删行**，记一条错误日志。可重复执行。
- DMS `connections/api._set_read_account`：外部试号之后、写之前锁住本站连接行，锁里重读当前读档账号再删旧插新。存量重复行不动（删生产数据要用户授权，主会话 12-03）。
- `check-unlocked-overwrite` 存量基线删掉这三行，写回那一行标 `overwrite-ok`（由唯一键 / 行锁兜住）。
- 测试：`tests/test_default_keys.py`（列定义、控制器、保存点回退、DMS 锁序、补丁 plan：最早那条留键、多余的只取消标记、第二次不改）。

## code-review（medium）处理

- 撞唯一列时锁定版本 Frappe 抛 `UniqueValidationError`（先 msgprint）、`set_value` 抛数据库 1062，不是 `DuplicateEntryError`：改为 `masters.company.unique_clash` 统一认、清掉弹出的提示再回保存点。
- 回退读按默认标记（公司改名后 `default_key` 里还是旧名，不按键找）。
- 没有公司的旧收银台不写空串键、补丁不动它。
- 不改（原有）：全新 DMS 站点第一次登记时还没有连接行可锁，两位管理员同一刻首次登记仍可能留两行；首次登记只在开通时一次，记在这里。

## 实验栈实测（12-03 16:xx，本机 pearnly-lock-erp，线上镜像 eeaa9170 + 本分支 30ee9aaf0 实时源码）

脚本 `scripts/regression/concurrency_leftovers_lab.py`，结果 `~/pearnly-devtools/handoff-1202/concurrency-lab-run1.txt`，`RESULT PASS`：

- #11 默认收银台：新公司 10 线程同时 `ensure_default`，5 轮都只建 1 台、10 个线程拿到同一台（单号跳号 = 撞唯一键回滚的那几次插入）。
- #11 默认公司：取消现有默认后 10 线程同时取 → 只有 1 家默认；两线程同时插入默认公司 → 库里只有 1 家默认；跑完还原。
- #9：让 RQ `Job.delete` 先删旧任务状态哈希，原生 `frappe.enqueue(deduplicate=True)` 抛 `InvalidJobOperation`（复现）；`enqueue_once` 补排上（queued）。
- #10：本账套 1 笔占用 600 + 别家账套 12000 行同号明细（建得更晚）：旧读法算 0（复现），新读法 600，别家 12000。
- 迁移后：两张表 `default_key` 唯一索引在（Non_unique = 0），补丁 `v1_36_default_keys` 已记、存量默认公司填上 `default`。
- 收尾：`maclab.sh reset erp --yes`，容器 / 卷 / 网络回读 0；`~/.config/pearnly-lock`、`~/.pearnly-lock` 已删。
- 没测到：DMS 换读档账号（没有 DMS 实验栈，只有离线断言 `tests/test_default_keys.py`）。

## 生产只读（12-03 17:03，与窗口 7 合一次 SSH，只进 web 容器、只读事务、临时文件已删）

- 10 个 ERP 站点：默认收银台没有重复，也没有「有台无默认」的公司；默认公司各 1 家。2 个 DMS 站点：读档账号各 1 行。
- 所以补丁 `v1_36_default_keys` 上生产只填键、不取消任何默认；不删数据。

## ERP 拼车（窗口 5，12-03，testerp 测试环境、三星 ERP-TEST；截图 `~/pearnly-devtools/train-1203/erp/`）

- 迁移读回：通过。补丁 `v1_36_default_keys` 已跑，两张表都有 `default_key`，每家公司 1 台默认台、默认公司 1 家。
- 代录回执后刷新任务状态（#9 `express_operator/feed`）：通过。代录交单后任务从 queued 变成 finished，两张单 saved、单号回写（HP0000169 / 170），对话显示已录入。
- 没测到：收银台开班、公司资料改字段与切默认、网页收款新建、MR.ERP 读菜单的界面（两家测试公司没开收银，时间不够）。这几处已由离线测试和实验栈并发实测覆盖（见上）；产品地图没有要真机记录的行。

## 还没做

- 合入：等主会话回「可以合」。
