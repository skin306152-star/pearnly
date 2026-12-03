# 远程取 CC 桌面版日志（NLT #9）· 12-03

基线 `origin/main` 969ac4ca7，分支 `pearnly/cc-remote-logs`。评估全文在共享笔记「窗口8-远程取CC日志-评估-1203.md」，
主会话 12-03 审定：ERP 与 Cowork 两个连接页同一个组件；保留 7 天；公司名与账套路径不抹、只抹密钥；上传下载都在服务端核权限；
下载记审计（谁、什么时候、哪台电脑）。

## 做法

- **复用按需请求**（`cc_desktop/wire/request_contracts.py`，CC 端 `request_worker`），新种类 `companion_logs`：定向给一台电脑
  （`LOG_KINDS` ⊂ `DEVICE_KINDS`，`target_device`），参数只有 `hours`（6 / 24 / 72），结果 ≤ 8MB，租约 300 秒，
  最低 CC 版本 `1.12.27`（**发版时与带它的那一版 VERSION 对齐**）。两条服务端通道都接：
  - 共用机器通道（ERP）：`Pearnly CC Request` 加 `target_device` 字段；`requests.create` 带定向电脑、`lease_next` 先给定向
    这台的件（不看账套、不看在哪台登录过）；
  - Cowork 连接通道：`Cowork Companion Request.kind` 选项加 `companion_logs`；取日志不看连接使用授权、看是不是管理员，
    电脑来领时发起人已不是管理员就按 `actor_not_allowed` 关掉。
- **CC 端**（`companion/log_bundle.py`）：只读 `LOG_DIR` 里 companion / activity / window / stock_diag 四份（含轮转旧文件），
  按每行开头的时间截最近 N 小时，堆栈续行跟着上一行；配对码、Bearer / token、password / secret / key / cookie 等在本机抹成
  `***`，账套路径、公司名照留；zip 超限只留每份最近的部分（附 `TRUNCATED.txt`）；activity.log 记一句「已上传最近 N 小时的日志。」。
- **服务端**（`pearnly_core/cc_desktop/logs.py` 共用：管理员判据、请求号、文件名、审计、下载响应）：
  - 管理员 = System Manager / ERP Admin / Cowork Admin；发起、状态、下载都核，且只认发起人本人的那份；
  - 电脑离线回 `{reason: offline}`、版本太旧回 `{reason: update_needed}`，都不建请求；
  - 下载不删（7 天内可再下），记原生 Activity Log（「CC logs downloaded: <电脑> (<编号>)」+ 请求号，用户与时间自带）；
  - 7 天删：按需请求原有的「建新请求时顺手删一周前的」。
- **入口**：CC 网页「设置 → 连接」电脑那一行「···」→「取日志 ›」三档时长（`frontend/assistant/src/components/computer-logs.tsx`，
  两个产品同一个组件）；产品只对管理员声明 `connect.logs`（ERP `masters/cc_projects.connect`、Cowork `companies/provider.connect`）。
  Cowork 的接口放在 `folder_intake/logs_api.py`（电脑列表本来在那里；companion 不许依赖 folder_intake）。
- **我们自己**：`scripts/production/cc-logs.py <站点> list | start <电脑> [时长] | status <请求> | fetch <请求> <文件>`，在产品
  web 容器里以 Administrator 跑，权限与审计同网页。

## 新增文案（照官方简短直接写）

| 位置 | 中文 | 英 | 泰 | 日 |
|---|---|---|---|---|
| 菜单 | 取日志 | Get logs | ดึงบันทึก | ログを取得 |
| 子菜单 | 最近 {n} 小时 | Last {n} hours | {n} ชั่วโมงล่าสุด | 直近 {n} 時間 |
| 行内 | 正在取日志… | Getting logs… | กำลังดึงบันทึก… | ログを取得しています… |
| 按钮 | 下载日志 | Download logs | ดาวน์โหลดบันทึก | ログをダウンロード |
| 行内 | 未能取到日志 | Could not get logs | ดึงบันทึกไม่สำเร็จ | ログを取得できませんでした |
| CC 活动记录 | 已上传最近 {hours} 小时的日志。 | Uploaded the logs of the last {hours} hours. | อัปโหลดบันทึก {hours} ชั่วโมงล่าสุดแล้ว | 直近 {hours} 時間のログをアップロードしました。 |
| 表字段 | 指定电脑 | Target Device | เครื่องที่กำหนด | 指定パソコン |

电脑离线、要更新沿用现成的「已断开」「需要更新」。

## 部署注意

- 服务端随本批生产镜像（两张表结构变了：`Pearnly CC Request` 加字段、`Cowork Companion Request` 加选项，迁移自动）；
- CC 端随下一版正式版；**最低版本 `KIND_MIN_COMPANION["companion_logs"]` 要等于那一版的 VERSION**（现写 1.12.27）。
  旧版 CC 不声明这一种，网页点了回「需要更新」。

## 真机（交窗口 5 拼车）

真机记录 | erp.cc.action.computer-logs | 2026-12-04 | df4ee3673 | 测试机1 + testerp 网页（ERP 车 9b83dac55，CC 1.12.27 测试包 9382b686c） | 通过 | 管理员取最近 24 小时 → 约 25 秒变「下载日志」；CC activity.log 记「已上传最近 24 小时的日志。」；非管理员调 start 被拒（PermissionError）；CC 离线时不建请求、行内显示原有状态「连接中断」；cc-logs.py list/start/status/fetch 全通、Activity Log 有下载记录
真机记录 | cowork.cc.action.computer-logs | 2026-12-04 | df4ee3673 | 测试机1 + testcowork 网页（Cowork 车 04a480162，CC 1.12.27 测试包 9382b686c） | 通过 | Cowork 管理员取最近 24 小时 → 约 25 秒变「下载日志」，zip 可下载

### 真机复测说明（窗口5 接手，2026-12-04）

- 清单 #4 写的「已断开」是笔误：电脑离线时那一行显示的是原有状态「连接中断」，不建请求，行为符合设计。
- #3 员工页面看不到入口这一点没测到；服务端拒绝已测。前端是否显示由产品声明 `connect.logs` 决定，只对管理员声明（离线测 `test_erp_cc_companies` / `test_cowork_companies` 覆盖）。
- 脱敏没被真机触发：测试机1 的日志里本来就没有密钥类内容。规则由 `companion/tests/test_log_bundle.py` 覆盖。
- 已知限制，按设计：请求只能由发起人本人下载（`_own`）。我们自己用 `cc-logs.py` 时要自己 `start` 一份，不能直接取客户网页上发起的那份。
- 测试包分支 `pearnly/cc-remote-logs-pkg`（只改 VERSION）测完已删。正式发版时由发版那一步把 VERSION 改成 1.12.27。
