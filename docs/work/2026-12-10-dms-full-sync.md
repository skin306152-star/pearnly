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

### 2.2 生产年份为空不推送

- `masters/master_rows.py`：`car_manuyear(row)`（车型下拉行第 13 列，即 extra 第 10 项）。
- `masters/master_contract.py::reconcile`：所选车型没有生产年份 → 按「主档对不上」退回重选车型
  （`ERR_DMS_MASTER_UNMATCHED`，`car_search`），沿用现有文案。
- `booking/conversation/booking_qa.py`：车型搜索不列出没有生产年份的车（否则重选还会选到同一台）。
- `client/client_ops.py`：填订车单时再兜一道，生产年份为空不发给 DMS。

### 2.3 检查

- `python3 scripts/check-architecture.py`：PASS。
- `python3 scripts/check-dms-offline.py`：全部 PASS。
- 定向：`tests/test_dms_manual_busy_retry.py`（新增 7 条可见性用例）、`tests/test_dms_geo_list_reader.py`、
  `tests/test_dms_grouped_snapshots.py`（生产镜像里跑）、`tests/test_dms_recording_fixes.py`（生产年份 2 条）、
  `scripts/sample-verify-dms-client.py`（推送前兜底 2 条）。
- `check-impact.py`：受影响入口 `dms.line.chat`（订车逐问）、`dms.execution`（实时同步）两条要在测试环境实测。

## 3. 测试环境实测

（施工后补）

## 4. 上线后核对（随下一批部署后执行）

1. ris：等当晚 3:00 的回读，或在管理页对客户组、地址组各手动刷新一次。
2. 只读核对：客户组、地址组 `last_error` 为空、`source_started_at` 是当晚；缓存客户数等于 DMS 原生计数；
   10-22 以后编号段（15650 起）补齐（只剩 DMS 本身删除的空号）；客户索引同代更新。
3. 其他 DMS 生产站点：四组最后成功时间都在 24 小时内，有失败的看 Error Log 里的原因。
4. Error Log 里没有新的「DMS 整组读取失败」记录；之后若再失败，能直接看到组名和原因。
5. LINE 查重：抽 3 个之前缺的编号（如 16063、16042）用证号查重，能查到。
