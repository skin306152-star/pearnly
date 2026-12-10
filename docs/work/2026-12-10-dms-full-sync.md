# DMS 全量回读静默失败（ris 客户 / 地址）

- 分支：`pearnly/dms-ris-full-sync-bea8a8`；基线 `b9f2ee10b`（origin/main，12-10）。
- 工作树：`/Users/skin/pearnly/.claude/worktrees/write-while-open-integration-e38558`（应用复用了旧的照写工作树目录名，
  与照写无关；照写的原内容已在远端和 main）。
- 线上：release-20261205-1637（`cacad2667`），镜像 `ghcr.io/skin306152-star/pearnly/frappe@sha256:9633e159…`。
- 评估：[2026-12-10-dms-full-sync-评估.md](2026-12-10-dms-full-sync-评估.md)
- 来源：窗口「DMS 数据同步异常检查」（local_00f9080b）的排查结论。

## 1. 生产只读定因（12-10，主会话批准 a、b）

做法：一次 SSH，经甲骨文中转（`pearnly-prod-via-oracle`）；日志用 `docker logs` 读 `pearnly-production-dms-sync-worker-1`；
数据用同镜像一次性容器（`docker run --rm --network container:<worker> --volumes-from <worker>`）跑只读脚本，结束 `rollback`，脚本文件随后删除。没有 exec 进 mariadb，没有循环。

结果（站点 `ris.pearnly.com`，连接 `EP-00001`）：

| 组 | 最后一次成功（开始时间，泰国时间） | 现状 |
| --- | --- | --- |
| 车型 | 12-10 03:02 | 正常 |
| 公司 | 12-10 03:02 | 正常 |
| 客户 | 10-22 03:01 | 每晚 `step 2` 失败，`processed=0`，错误码 `ERR_DMS_SNAPSHOT_INCOMPLETE` |
| 客户索引 | 10-22 03:01 | 跟着客户组停住 |
| 地址 | 10-22 03:02 | 每晚 `step 1` 失败，`processed=0`，同一错误码；**不写任何日志** |

- 客户组：第 1 步是基础目录（49 个请求，读完）；第 2 步开始读客户（计数 + 列表页）立刻失败。日志里的 `phase=done seconds=4.x`
  是基础目录树的数，不是客户树的，原排查据此判断「5 秒内失败」不成立，只能说明失败发生在客户读取的第一步内。
- 不是数据太大：客户快照未压缩 22,347,895 字节（上限 24MB），检查点为空。
- 不是「被删客户毒住」：补改过的客户 140 个，编号都合法，都在快照里。
- 失败原因（`_fail` 的具体短语）在采集结果的 `raw_error` 里，但 `snapshot_sync` 只记错误码；地址组完全不记；`manual.execute` 异常只记类名；
  `change_sync` 补读失败也不带原因。所以生产上已无从得知具体原因。
- 两组同一晚开始失败、都坏在「计数 / 列表」读取，指向 DMS 10-22 起这两类列表返回有变化，或各有一条新数据被严格校验拒收。待只读复现确认。
- 同一库里还有一套旧账号范围的快照（10-06 之前，换读档账号后不再使用），不影响。

### 1.1 全站点状态（用户 12-10 要求按产品通用查，主会话批准）

生产只有两个 DMS 站点。

| 站点 | 每晚失败的组 | 起始 |
| --- | --- | --- |
| ris.pearnly.com | 客户、地址 | 10-22 03:01 那轮之后 |
| testdms.pearnly.com | 地址 | 同上（之前没人发现） |

两站车型、公司组每晚正常；testdms 客户组正常（客户少）。

### 1.2a 更正与决定性实验（12-10 晚）

- 「每页超过 100 会提前变短」不对：只有一种现象——某些页对方输出到一半停止（同一页长同一页固定）；100 也会断，25 在 ris 客户整表与
  DMS-TEST 都完整。详见评估「附：整体方案对比」C 节。
- 是谁变了：10-21/22 两晚成功的旧镜像今天读 DMS-TEST 得到逐字节相同的截断；普通 HTTP 读法同样；对方 nginx 以完整长度发出半截内容。
  是 DMS 那边变了。详见评估 F 节。

### 1.2 根因（对外部 DMS 的只读复现，用户 12-10 批准「你可以去复现」）

DMS 从 10-22 起列表接口（`<模块>/component/showdata.php`）出现两种截断，ris 与 DMS-TEST 同一天开始（更正：两者是同一台 DMS 服务器上的不同账号 / 数据库，不是两套系统），
是对方系统的变化（证据见评估 F 节旧镜像实验），我们这边当天没有改同步代码：

1. **大页长翻页提前变短**（地址组失败的原因）：DMS-TEST「区」表原生 7,364 行，每页 500 / 300 / 250 / 200 行分别只拿到
   903 / 2,078 / 3,241 / 4,304 行；每页 100 行 74 页一条不少、无重复。地址读取器固定每页 500。
2. **某些页渲染到一半断掉**（ris 客户组失败的原因，ris 地址也有）：ris 客户列表 15,911 个，每页 100 行时第 10、14、16、29、54、59、60
   页只回 24 行、HTML 不闭合，共少 532 个；ris 邮编表每页 100 行第 21 页最后一行只剩半截。同一段按每页 25 行读，
   4 页都完整；整表按「100 行读、截断页拆 4 个 25 行重读」凑齐 15,911 个，无重复。

请求量：ris 客户列表约 190 个只读请求、地址约 160 个；testdms 地址若干轮。只打印计数、页码、行数、编号范围和屏蔽后的结构，
没有打印客户字段，没有写 DMS。正常页的 `<div>` 开闭是平衡的（ris / testdms 的客户、员工、销售列表第一页实测）。

## 2. 修复

主会话 12-10 审定「可见性 + 生产年份」先施工；根因修复等对外部 DMS 的只读复现（c）。

### 2.1 失败可见（按类：四组整组读取 + 白天补读）

- `snapshots/manual.py`：四组（车型 / 公司 / 客户 / 地址，`reader=authority`）终态失败一律 `frappe.log_error`，
  标题 `DMS <组> read failed`，正文 `endpoint / dataset / code / reason`；原因是采集器 `_fail` 的固定短语，
  其它异常只记类名；不记客户字段、响应正文。可续读的失败（`ERR_DMS_SNAPSHOT_RETRY`）不算终态、不记。
  菜单 5 查询（`reader=sales`）有自己的失败通知，不记。异常分支日志也补上原因。
- `adapter/snapshot_sync.py`：失败日志带 `reason`，并分开打印基础目录树（`catalogue_*`）和客户这一步开始时的
  进度（`customers_phase / count / listed / detailed`）。
- `adapter/geo_sync.py`：失败补一行日志（原来一行都没有）。
- `adapter/change_sync.py`：白天补读某客户失败带原因短语。

### 2.2 生产年份：已从本分支撤出（12-10）

曾在本分支加过「车型主档没年份就搜车不列出 / 旧卡片退回 / 确认时退回重选 / 推送前拦」及相关夹具，**已全部撤出**，代码恢复 main 原样。
撤出原因：只读打开 DMS-TEST 订车新建表单确认，ปีที่ผลิต 是员工可填的文本框（4 位数字），DMS 网页上没年份的车型员工手工填年份就能建单；
现做法会拦下正当建单，方向不对（评估 H 节）。改成「LINE 上没年份时问员工一次年份」的方案由主会话交用户定，定了另开提交或分支做。
真实数据（2.4 节）照留，供新方案用。

### 2.3 DMS 列表断页（根因修复，用户 12-10 定方案 B）

用户 12-10「按 B 修」：保持原页长，只对断掉的那一段拆 25 行重读，原生计数对账，小页也断才整代失败；白天路径一律不动。

- `contracts/native_list.py`（新）：只放 `REFILL_PAGE_SIZE = 25`，夜间整组读取专用。
- 夜间整组读取三处，页长不变：
  - 客户列表（`snapshot_reader`，每页 100）：某页对不上原生计数 / 标签不闭合 / 行数不符 → 同一段拆 4 个 25 行重读；列表与核对两遍同一读法。
  - 地址表（`geo_list_reader`，每页 500）：某页行形状不对或行数少于该页应有 → 同一段拆 20 个 25 行重读；请求上限 200 → 800（全部页都断也够）。
  - 基础目录（`catalogue_reader`，每页 100）：同客户列表。
  - 小页仍不完整 → 整代失败，错误原因 `... truncated by DMS`，进 Error Log。
- 白天路径全部恢复 main 原样：菜单 5 销售查询、员工名册、车型 / 银行启用状态、订车号扫描、白天增量、LINE 查重 / 建单搜索。
  前面几版曾改过其中 4 处（a3cbf16e…e70edc4b），已撤回。
- 离线夹具用真实截断形状（脱敏）：`scripts/test-dms-snapshot-reader.py`、`tests/test_dms_geo_list_reader.py`、`tests/test_dms_catalogue_reader.py`。

预计夜间耗时（实测换算）：ris 地址 +0 秒（ris 邮编 500 不断）、DMS-TEST 地址 +约 12 秒；客户列表 +约 5 秒；整轮仍约 61 分钟。

### 2.4 生产年份口径核实（12-10，ris 本地库只读）

- ris 车型 550 个，85 个没填生产年份（旧车型居多）。
- 10-01 以来有车型的订车推送 85 次：成功 82 次全部是有年份的车；用没年份车型的 3 次全部被 DMS 以 `manuyear` 拒绝。
- BKPD26001843：前 3 次用的车型没有年份被拒，10:59 第 4 次换成车型 482（有年份）才成功。
- 近 30 天（截至 12-10）：订车推送 60 次、用到 27 个车型；只有 1 个车型 RNE10 没年份，它的 3 次推送全部被 DMS 拒绝；
  有年份的 57 次全部成功。testdms：车型 6 个、3 个没年份，近 30 天无推送，验收脚本用的车型 2 有年份。
- 当时的结论（后被评估 H 节推翻、规则已撤出）：没年份的车型经我们的推送下不了单；但 DMS 网页可以手填年份。代价：员工搜这类旧车型显示找不到，DMS 车型主档补上年份后自动恢复；
  用户会转告车行在 DMS 给 RNE10 等没年份的车型补年份。

### 2.5 代码审查（code-review medium，12-10；其中生产年份相关两条随规则撤出）

8 条：改 4 条（菜单 5 截断改为报错不补读——后随方案 B 撤回，菜单 5 恢复原样；旧卡片选到没年份车型也退回；客户组失败日志字段改名
`customers_step_start_*`；补读失败日志不再打印 LookupError 原文）；核实无需改 1 条（生产年份口径，见 2.4）；
登记不改 3 条：员工 / 销售列表在两行之间整齐截断（标签平衡）时仍会被当成最后一页（原有问题，无原生计数可核对）；
「找不到车型」对只差年份的车同样回「找不到」（文案规矩不加说明）；Error Log 每晚每组最多两条、不去重（量可忽略）。

### 2.6 检查

- `python3 scripts/check-architecture.py`：PASS。
- `python3 scripts/check-dms-offline.py`：全部 PASS（新增 `tests/test_dms_native_list.py` 登记在内）。
- 生产镜像里跑：`tests/test_dms_grouped_snapshots.py`、`scripts/test-dms-line-runtime.py`、`scripts/test-dms-query-snapshots.py`、
  `scripts/test-dms-query-output.py`、`tests/test_dms_query_push.py`、`scripts/test-dms-session-reuse.py`、`scripts/test-dms-first-read.py`：全部 OK。
- 定向：`tests/test_dms_manual_busy_retry.py`（新增 7 条可见性用例）、`tests/test_dms_geo_list_reader.py`、
  `tests/test_dms_grouped_snapshots.py`（生产镜像里跑）。
- `check-impact.py`：受影响入口 `dms.execution`（同步）要在测试环境实测；生产年份撤出后不再动订车逐问。
- testdms 实测项（主会话 12-10）：地址读全、客户组、Error Log 三项。

## 3. 测试环境实测（12-10 16:19–16:24，测试机1，testdms）

源码：同步修复 + 问年份两条分支合并（本机工作树 `dms-lab-combined`，只供实测）；镜像为现生产 `9633e159`。只读 DMS-TEST。

| 项 | 结果 |
| --- | --- |
| 地址组 | 四表 77 / 928 / 7,364 / 7,360 读全，`last_error` 空 |
| 客户组 | 同步成功，51 个客户，`last_error` 空 |
| Error Log | 进程内模拟「被 DMS 截断」走真实 `manual.execute` → 新增 1 条「DMS geo read failed」，内容 `code=ERR_DMS_SNAPSHOT_INCOMPLETE reason=DMS address catalogue incomplete: address page truncated by DMS`；再正常读一次 `last_error` 清掉 |

收尾：`lab-stop dms`，testdms 解析回生产、ping 200、线上定时任务恢复、测试栈停（卷保留）。
附带发现（原有）：小租户客户组一步读完时客户索引不单独发布，读取方用完整客户组，不影响查重。

## 4. 上线后核对（随下一批部署后执行，全部 DMS 站点）

对生产上每个装了 DMS 的站点（现在是 ris、testdms；以后新开的同样）：

1. 部署后在管理页对客户组、地址组各手动刷新一次（或等当晚 3:00 的回读）。
2. 一次只读核对（一次性客户端容器，不 exec 数据库）：四组 `last_error` 为空、`source_started_at` 是部署后；
   地址组四张表数量等于 DMS 原生计数（ris / testdms 当前 77 / 928 / 7,370 或 7,364 / 7,366 或 7,360）；
   客户组客户数等于 DMS 原生计数（ris 12-10 为 15,911），客户索引同代更新。
3. ris：10-22 以后的编号段（15650 起）补齐，只剩 DMS 本身删除的空号；之前缺的 16042、16063 等在缓存里。
4. Error Log 里没有新的「DMS <组> read failed」；之后再失败，能直接看到组名和原因。
5. 同步日志里看客户组和地址组是否出现过小页重读（`customers_*` 进度正常推进、没有 `truncated by DMS`）。
6. LINE 查重：抽 3 个之前缺的编号，用证号查重能查到（只读，测试操作员）。

### 12-11 03:45 核对结果（release-20261210-1248 上线后第一晚，一次性只读容器）

| 站点 | 地址组 | 客户组 | 公司组 | Error Log（近 10 小时） |
|---|---|---|---|---|
| ris | 成功，03:02；77 / 928 / 7,370 / 7,366 | 成功，03:01–03:17；客户 15,919，索引 15,919（同代） | 成功 | 0 |
| testdms | 成功，03:03；77 / 928 / 7,364 / 7,360 | 成功，03:02–03:05；客户 51（索引 0，与上线前相同） | 成功 | 0 |

- 四组 `last_error` 均为空，开始时间均在部署之后；10-22 起停在失败状态的地址组和客户组已恢复。
- ris 编号段：最小 201、最大 16164，15650 起没有缺号；16042、16063 在缓存里。
- 第 5 项（同步日志里的小页重读）和第 6 项（LINE 证号查重抽查）没有核对。
- testdms 客户索引为 0 属正常：索引只在客户读取跨多步、列表读完而详情未读完时提前发布（`adapter/snapshot_sync.py` `_ready_index`），供 LINE 查重先用；testdms 只有 51 个客户，一步读完直接发布完整客户组，不发索引。读取方优先用完整客户组（`snapshots/directory.py` `_customers`），LINE 按客户查重 / 搜索不受影响。
- 核对脚本里 `directory` 显示 `n/a:ValueError` 是脚本问题：`directory` 不是可单独请求的数据组（钩子只登记 vehicles / company / customers / geo），`manual.status` 对它按设计报 `Unknown manual DMS dataset`。补查车型组：ris 03:01–03:09、testdms 03:02–03:05 均成功，`last_error` 为空。

## 5. 上线安排（用户 12-10「测完当晚单独上线吧」，主会话审定计划）

- testdms 实测通过后，同步修复与问一次生产年份（`pearnly/dms-ask-manuyear`）依次合入 main（一次一个，后合的先变基重跑）。
- 合入按原子锁 `~/pearnly-devtools/merge.lock`（`mkdir` 成功才算占到，写 owner，合完删）与 `merge.next` 排队；CC 1.12.27 也可能同晚合入，谁后合谁变基重跑。
- 部署走标准 `scripts/production/deploy.sh`（方案 A，所有闸照走）：先 `--dry-run`；ERP / Cowork 同镜像各进 2–3 分钟维护（主会话同意）。
  部署前确认 main 上除这两条与 `b9f2ee10b` 外没有别的未部署应用改动（1.12.27 若先合，只动 `companion/`，deploy 不发 CC，照常走并写进发布记录）。
  维护期间真实租户若有 CC 写入在跑，照 deploy.sh 自身的等待规矩，不强切。
- 上线后回读与当晚 03:00 后一次只读核对见第 4 节。
