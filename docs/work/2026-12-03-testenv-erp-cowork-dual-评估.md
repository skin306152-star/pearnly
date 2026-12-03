# 评估：测试环境同时挂 ERP 和 Cowork（窗口 7，12-03）

基线 `5409d760`（origin/main），分支 `pearnly/testenv-dual`。来由：共享笔记「12-03 真机拼车验收做法」（用户 16:4x 批准）。

## 0. 要做的事
`scripts/testenv.sh lab-start erp` 与 `lab-start cowork` 可以先后各跑一次、两套栈同时在测试机1 上运行：
- 各挂各的被测源码；
- 起一个不停掉另一个；
- 域名切换、线上测试租户的调度暂停 / 恢复、`lab-stop` 都只管自己那个产品。

只改测试环境工具，不涉及产品代码。DMS 照旧。

## 1. 现在为什么只能跑一套（读代码）
两套本来就是独立栈：项目名 `pearnly-testenv-<产品>`，各有自己的 MariaDB、Redis、站点卷和网络；实时源码目录 `/opt/pearnly-testenv/live/<产品>` 也已按产品分开。挡住同时运行的只有这几处：
1. `run.sh up` 先跑 `stop_other_stacks`，把别的测试栈的容器全部删掉。
2. **端口冲突只有一个**：每套栈都带一个账本容器 `billing-web`，都绑宿主 `127.0.0.1:8184`。前端端口本来就分开（ERP 8182、Cowork 8181、DMS 8183）。
3. 远端部署目录共用：`sync()` 把被测源码的 `infrastructure/production`（里面有 compose.yml）解到同一个 `/opt/pearnly-testenv/deploy`。两条分支的 compose 不同时，后同步的会盖掉先同步的。
4. Windows 临时文件名共用（`pearnly-testenv-deploy.tgz`、`pearnly-testenv-live.tgz`），两个窗口同时同步会互相覆盖。
5. `lab-stop <产品>` 最后一定 `keepalive stop`。保活进程停了，WSL 一空闲就会关掉，正在跑的另一套栈也跟着停。
6. `testai.pearnly.com`（CC 智能体入口）走隧道到 8184，也就是某一套栈的账本容器。两套同时跑时要定由哪一套承接。

不用改的：
- 域名切换：`testenv-cloudflare.sh switch-lab/switch-prod <产品>` 已经只动那个产品的域名；
- `prod_scheduler`：已经按产品只动那一个测试租户；
- `testenv_pointer` 登记、`copies_scheduler`：都已按产品分开。

## 2. 改法
`run.sh`：
- `stop_other_stacks` 只停旧的、不带产品名的 `pearnly-testenv` 项目，别的产品的栈不再动。
- 账本宿主端口：8184 空闲就用 8184，被另一套测试栈占了就用 8185。另起一个叠加文件 `ports-<产品>.yml`，用 compose 的 `!override` 替换 `billing-web.ports`（测试机的 docker compose 是 5.5.1，支持这个写法）。
- compose 路径按产品：用 `deploy/src-<产品>/infrastructure/production/compose.yml`；没有这个目录就回落到原来的共用路径（兼容旧用法）。

`testenv.sh`：
- `sync()`：工具（本分支的 `infrastructure/testenv`）照旧解到共用的 `deploy/`；被测源码的 `infrastructure/production` 和 `keycloak` 改解到 `deploy/src-<产品>/`。
- 临时文件名带产品名。
- `lab_stop` 只有在测试机上已经没有别的 `pearnly-testenv-*` 栈在跑时，才停保活进程。
- 改说明文字和 `urls`（账本端口）。

两套同时跑时的内存（依据见第 3 节）：
- 测试机上 Cowork 的识别、长任务进程原来各开 4 个（09-29 为压测加的），两套同时跑时降回各 2 个；
- MariaDB 上限按栈设 1 GB；
- 都用环境变量控制，压测时可以再开回去。

testai：谁先起谁占 8184、谁就承接 testai，第二套用 8185，`lab-start` 时打印出来。testai 资源路径那条规则本来就指向 Cowork 的 8181，不变。

## 3. 测试机1 资源（12-03 16:5x 只读看了一次，当时没有栈在跑）
- WSL 上限 11 GB、6 核、交换 2 GB；整机物理内存 16 GB，当时 Windows 空闲约 7.1 GB（其余被 Windows 本身、Express、CC 桌面版占着）。
- 按 compose 的内存上限累加，两套合计约 20 GB，但上限不等于实际用量。按 Frappe 常见实际用量估：
  - ERP 一套约 3–3.5 GB：库约 0.5 GB、两个 Redis 约 0.1 GB、账本约 0.4 GB、网页约 0.5 GB、5 个后台进程约 1.5 GB；
  - Cowork 一套：按测试机现在的 4+4 个进程约 4 GB，降到 2+2 个约 3 GB；
  - **两套同时跑实际约 6–7 GB**，CPU 空闲时占用很少。
- 结论：内存够，但余量不大（整机空闲只有约 7 GB）。上机后用 `docker stats` 实测；两套同时空闲时 WSL 可用内存低于 1.5 GB，或开始用交换，就把 Cowork 的进程数再降，或者 ERP 那套不起识别进程。

## 4. 影响与风险
- 只改测试环境工具，不碰产品代码、生产部署和线上数据。
- 改坏的后果是测试环境起不来，可以 `down` 再 `up` 恢复，数据卷都保留。
- 只起一套时行为不变，账本仍用 8184。

## 5. 验收（要上机，先问主会话排队）
1. 在测试机1 上先 `lab-start erp`、再 `lab-start cowork`（各指向不同的源码），确认两套都 healthy、ERP 的容器没被删。
2. `where` 显示 testerp、testcowork 都在测试环境；两个域名外网都能登录；线上两个测试租户的调度都是暂停。
3. 两份源码各自生效：两个工作树里各放一个只在本地的标记，分别读回能看到。
4. `docker stats` 记下两套的实际内存。
5. `lab-stop cowork`：只有 cowork 切回线上、恢复调度、停栈；ERP 仍在跑、外网能访问、保活进程还在。最后 `lab-stop erp`。

## 6. 要主会话定
| # | 问题 | 建议 |
|---|---|---|
| 1 | 两套同时跑时，Cowork 识别 / 长任务进程从各 4 个降到各 2 个 | 同意，压测时再开回 4 个 |
| 2 | testai 由先起的那套承接 | 同意，lab-start 时打印出来 |
| 3 | 上机验收约 40 分钟，测试机1 什么时候能用 | 等通知 |

## 6a. 主会话审定（12-03）
1、2 同意。另加：同时跑时盯 Windows 剩余内存，低于 2G 不让第二套起来并讲清原因 → `testenv.sh` 的 `second_stack_guard`
（`up` 之前，已有别的测试栈在跑才查；下限 `PEARNLY_TESTENV_MIN_FREE_MB`，默认 2048）。

## 7. 工作量
改 run.sh、testenv.sh，加离线测试，约 1.5 小时；上机验收约 40 分钟。

## 8. 上机验收（12-03 晚，测试机1，工具 = 本分支）
- 起 ERP：Cowork 那套（窗口 5 的车）照跑；ERP 账本自动用 8185，ERP 按「第二套」收小（MariaDB 1G）；全部 healthy；testerp 切到测试环境、外网 200；线上 testerp 定时任务暂停；起之前内存闸核过（Windows 剩余 4.87G）。
  - 切域名卡在 Cloudflare 隧道查询接口连续 503（纯文本，解析记录接口照常）→ `testenv-cloudflare.sh` 优先用本机 `CF_TUNNEL_ID`（固定隧道编号）。
- `lab-stop cowork`：只停 Cowork 一套、testcowork 切回线上（直连 200）、恢复线上调度；ERP 12 个容器照跑、testerp 仍 200；打印「还在跑：pearnly-testenv-erp，保活进程留着」。
- 再 `lab-start cowork`（源码 = Cowork 车 2208042cc）：ERP 在跑时起来，账本拿回空出来的 8184（承接 testai），识别 / 长任务进程各 2 个、MariaDB 1G；全部 healthy；testerp、testcowork 外网都 200，testai 首页 200。
- 实测内存：两套同时空闲 WSL 已用约 3.2–3.5G（ERP 约 1.25G、Cowork 约 1.55G），Windows 剩余约 4.0–4.3G。
- 没测到：两套同时压测（只测了空闲）。
- **验收中发现（窗口 5 报）**：双栈后 testerp 识别弹「繁忙」。原因不在双栈：Claude 识别的 6 个变量按惯例手工追加在测试机 `/opt/pearnly-testenv/env`，
  `write_env` 每次起栈整份重写把它们冲掉，之后重建的容器都没有识别配置（`oracle_not_configured`）。当场补回并对两条车各 `live` 一次恢复；
  根治：`write_env` 保留测试机那份里本脚本不管的键（值不经本机打印），`tests/test_testenv_dual.py` 守住。要撤掉识别变量仍用 `ocr_env.sh remove`。
