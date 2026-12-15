# CC 桌面版：密钥被拒后成员「永久停用」不自愈 —— 定因与评估（12-15）

分支 `pearnly/cc-key-disabled-9fbcb3`，基线 origin/main `f4b654fea`。只评估，未改代码。现象见 `docs/work/2026-12-14-device-routing-fix.md` 末节（851fcb40c）。

## 1. 现在的规则（原样）

- 计数：`companion/src/companion/device_link.py:286-328` `Rejections`。同一把密钥**第一次 401 起满 60 秒（`AFTER`）、其间没成功过、再来一次 401**
  → 标 `device_state = "rejected"`（`STALE_KEY`，:50），回调 `on_result` → 托盘 `gui_tray.py:903` `_on_device_result` → `settle`（:268）存盘、重启各线程。
  同一把密钥只报一次（`_reported`，**成功也不清**）。
- 谁在记 401：取任务 `multi_profile_worker.py:207-229`（401 退避 3s×2ⁿ，上限 600s）、心跳 `worker.py:1016-1020`（MR.ERP 成员）与 `:1236-1243`（Express 成员）、
  文件夹同步 `folder_worker.py:242-249`、按需请求 `request_worker.py:139-146`。
- 停用后：`config.py:203-205` `member_active` 为假 → `multi_profile_worker.py:263-270` `_skip` 每轮跳过（不心跳、不领单、不认电脑 `device_link.py:200`、
  不按需请求）。**之后不再探**，对服务端零请求。
- 解除：只有配对换上**新**密钥（`pairing.py:150` `_device_state_after`）。新密钥来自对话页：打开 CC 对话页时 `needsKey`（`frontend/assistant/src/lib/desktop.ts:566`）
  见任何非空 `device_state` 就带 `rekey` 登记 → 服务端发新钥 → 配对清标记。后台无人打开窗口就永远停着。
- 当初理由（e93d33077，1.12.1，记录 `docs/work/2026-10-24-erp-stock-express-plan.md` 九.2）：10-25 主会话登记「成员拿着服务端不认的旧密钥**永远 401、不会自己恢复**，
  对话页登记只回 exists 不换新」。修法目的是**打标记好让对话页自动换新钥**；「停下这个成员」是顺带写的（「停下心跳与写账」），不是为防打爆服务端
  （401 本身已有 600s 退避）。60 秒门槛是为避开部署重启、反代偶发的一次 401。→ **「永久停、不再探」不是有意设计，是漏了「服务端又认了」这条路。**
- 服务端 401 有意**不说原因**：`pearnly_core/cc_desktop/devices.py:100-119` `authenticate`（「不说为什么」）、Cowork `companion/credentials.py:587-610`；
  两边 `http_auth.after_request` 还把 3xx 跳登录一律改成 401（core `http_auth.py:247`、Cowork `:363`）。明确说原因的只有认电脑 `device_api.hello`
  回的 `superseded` / `claimed_elsewhere`（仅 Cowork 通道）。

## 2. 真实客户会走到「永久停用」的情况

| 情况 | 会触发？ | 之后服务端会再认这把钥？ | 应当 |
|---|---|---|---|
| 部署 / 重启期间 | 一般不会：部署期是 502/503（不计 401）。若超 60 秒持续 3xx→401（身份服务异常跳登录）会 | 会 | 自愈 |
| 签发人被停用后又启用（`issuer_valid` / Cowork `access.require_connection`） | 会 | 会 | 自愈 |
| 签发人从连接可用名单移除又加回、角色收回又给 | 会 | 会 | 自愈 |
| 订阅 / 产品功能到期后续费（core `products.allowed`） | 会 | 会 | 自愈 |
| 站点迁移（同库换服务器 / 域名不变） | 不会（摘要随库走） | — | — |
| 生产库从备份恢复（备份后发的钥丢了） | 会 | 不会 | 停 + 对话页换钥（现状即可） |
| 电脑在「电脑」列表被移除（retired） | 会 | 不会 | 停 + 现有「电脑已移除 / 连接」 |
| 这台电脑 rekey 换了钥（旧钥吊销） | 不会：同一次配对就换上新钥 | — | — |
| 同一配对码抄到两台（`claimed_elsewhere`） | 认电脑明确回 | 钥本身仍有效 | **停，绝不能探回来** |
| 旧槽位被这台自己的钥顶掉（`superseded`） | 认电脑明确回 | 不会 | 停 |
| 另一台电脑登记 | 不影响这台（每台各自一把） | — | — |
| 电脑时间不对 | 不会（令牌是摘要比对，无时间成分；TLS 失败是连不上不是 401） | — | — |
| 我们来回切测试环境（12-14 本例） | 会 | 切回后会 | 自愈 |

触发后用户看到：CC 设置该站点成员「需处理」+「未连接」+「重试」（`desktop_settings.py:45`、`settings.tsx:752`）；托盘状态离线，原因
「连接已失效，请在设置中重新连接」（`off_auth`）；网页「电脑」列表这台离线、派活不给它。恢复要人打开 CC 对话页（自动 rekey）或点「重试」。

## 3. 方案

- 只改 CC 桌面版客户端，**服务端不改**（401 继续不说原因，不新增可探测的信息）。判定统一放 `device_link`：
  - `superseded` / `claimed_elsewhere`（服务端明确说）：照旧真停，不探（`claimed_elsewhere` 的钥服务端仍认，探了会误恢复）。
  - `rejected`（连续 401 满 60 秒）：照旧打标记、停领单停写账、对话页照旧自动 rekey；**新增低频再探**：用这个成员平时的心跳请求（同一函数、同一报文，
    不领单、不认电脑），间隔 5 分钟起翻倍、封顶 60 分钟，一直探（停用的成员每天最多约 30 次请求）；**401 以外的成功回复**即清标记
    （`set_device_state("")` 走 `_on_device_result` 同一条存盘与重启线程的路）、`Rejections` 把这把钥从 `_reported` 移掉、`ANNOUNCER.forget`，
    下一轮恢复正常。连不上 / 5xx 不算认，照间隔再探。
  - 理由：5 分钟够躲开一次部署；封顶 60 分钟让「切回 / 续费 / 重新启用」最多一小时内自愈；挂在现有取任务循环的那一拍上判到没到点，不加线程、不加定时器，
    空闲 CPU 不变；CC 重启后标记还在、探的计时从头开始（启动后 5 分钟第一次）。
- 文案：不新增、不改。恢复后状态自然回「在线」；没恢复时仍是现有「未连接 / 重试」「连接已失效，请在设置中重新连接」。
- 与 `pearnly/cc-site-switch` 对齐：那边「服务端说钥匙失效才自动改连」读的就是 `device_state`（`staleElsewhere`，任何非空都算）。本方案不改
  `device_state` 的取值与打标时机，只多了「服务端又认就清掉」，两边仍是同一套判定：**标着 = 失效（可改连 / 可 rekey），清掉 = 能用**。
  若那边页面先自动改连走，旧站点成员被换掉，本方案的再探随之消失，不冲突。文件不交叠：那边改 `frontend/`、Cowork `credentials.py`；
  本方案改 `companion/src/companion/{device_link,multi_profile_worker,worker?,folder_worker,gui_tray}.py` 与 companion 测试。先后无依赖，都随 1.12.28。
  建议本分支在 cc-site-switch 之后合（那边已过闸，少一次变基）。

## 4. 同类

- 通道只有两种：`exp_`（Cowork）与 `pcc_`（共用通道，ERP 用；DMS 未声明，`products.py:22` 一律拒）。401 处理、`Rejections`、`device_state` 两种通道是**同一段代码**；
  四个记 401 的入口（取任务、心跳、文件夹同步、按需请求）都进同一个 `REJECTIONS`，再探与清标记也放这一处，四个入口不各写。
- 多成员 / 多站点同机：`Rejections` 与再探按**密钥**记，`device_state` 按成员存，互不影响（同机 Cowork + ERP 两个成员，一个停另一个照常）。
  要核：文件夹专用（MR.ERP 只读文件夹）成员是否也经 `multi_profile_worker` 的心跳那一拍；不经的话在 `folder_worker` 同一处调同一个再探函数。

## 5. 验证（机器耗时）

- 单测（companion，约 0.5h 写 + 1 分钟跑）：先拒后认 → 清标记、恢复领单；一直拒 → 间隔 5/10/20/40/60/60 分钟；`claimed_elsewhere` / `superseded` 不探；
  连不上不算认；两个成员一停一好互不影响；`_reported` 恢复后可再次计数；重启后标记仍在并照样探。契约测试 `tests/test_companion_contract.py` 不应变动，照跑。
- 本机模拟（约 0.5h）：假服务端（本地 HTTP）先回 401 再回 200，跑真 `MultiProfileWorker` + 缩短的时间常数，看日志标记 → 再探 → 清除 → 领单。
- 闸门：`gate.sh` 全闸门 + Companion 检查（约 40 分钟机器）；服务端不动，不跑候选离线。code-review medium。
- 真机（测试机 1，要排期，约 40 分钟）：装 1.12.28 测试版 → 连 testerp → 用 `testenv.sh` 切实验栈造 401（或在测试站把签发人临时停用）满 1 分钟 → 看设置「需处理」→
  恢复（切回 / 重新启用）→ 最多 60 分钟内（测试版可配短常数则 5 分钟）自己回「在线」、能领单。另测：电脑被「电脑」列表移除后一直停着、不恢复。

## 待主会话定

1. 再探间隔 5 分钟起、封顶 60 分钟、一直探：是否同意。
2. 是否接受「`rejected` 仍会被 cc-site-switch 当失效自动改连」（短时 401 满 60 秒、恰好有人在另一个站点的页面上时会被改连走；与那边已定口径一致）。

## 主会话批复（12-15）

评估认可：① 间隔 5 分钟起翻倍、最长 60 分钟、一直探；`superseded` / `claimed_elsewhere` 不探；② 接受 `rejected` 仍被 cc-site-switch
当失效（对话页有人在场时自动换钥 / 改连，与无人值守的再探互补），两条路同时发生不能打架、不能换出两把钥。补充：恢复后攒下的活怎么续上、
不重复写；显示用现有状态；合入顺序 cc-site-switch 先、本分支后；真机步骤表写好等排期。

## 施工（本分支）

- `companion/src/companion/device_link.py`：`Rejections` 加再探——`REVIVE_FIRST = 300`、`REVIVE_MAX = 3600`（间隔与理由写在定义处）、
  `probe_due(cfg)`（只对标着 `rejected`、没暂停的成员；第一次见到只排上）；`ok(cfg)` 见到标着 `rejected` 的成员即清标记、把这把钥移出
  `_reported`（以后又一直 401 照样再标）、`ANNOUNCER.forget`、回调 `on_result(cfg, REVIVED)`。`settle(..., REVIVED, token)`：成员仍标着
  `rejected` 且手里仍是这把钥才清（回 `revived`）；对话页已换新钥 / 标记已清 / 是服务端明确说的状态 → 不动（回 `kept`）。
- `multi_profile_worker.py`：停用成员被跳过时 `_probe` 到点就跑它平时的心跳（`_periodic_runner`，同一函数、同一报文；Express 成员走整份心跳、
  MR.ERP / 文件夹成员走 `_operator_heartbeat`），不领单、不认电脑。不加线程、不加定时器。
- `gui_tray.py`：`device_result` 信号多带这把钥（只给 `settle` 比对，不记日志）；`kept` 时不重启线程。`main.py`（无界面）同样传钥。
- 两条自愈路：
  - 对话页先换钥：配对换上新钥、标记已清 → 再探晚到 `settle` 比对钥不同 → `kept`，手里只有新钥（服务端 rekey 本就吊销旧钥）。
  - 再探先恢复：存盘标记清掉、托盘重启线程、对话页重取状态，`needsKey` 为假，不再带 rekey，不会多领一把。
- 恢复后的活（核实）：停用期间不领单、不领按需请求，服务端的单与请求原样排在队里；恢复后从下一轮照常 `lease` / `next_request`，
  领单与回执的幂等在服务端（同一单只发给一台、回执按单号）。CC 本机没有「待补发」的写单队列；没走完的直写由每次线程启动时
  `startup_recovery` 按撤销日志撤回（原有机制，恢复时托盘重启线程会走一遍）。用例：`test_a_rejected_member_is_probed_with_its_own_heartbeat_and_picks_its_queue_up_once_revived`。

## 显示现状（不改字）

- 停用期间：CC 设置里这个站点的成员「需处理」+「未连接」+「重试」；托盘状态离线，先前取任务 401 时原因是「连接已失效，请在设置中重新连接」
  （`off_auth`）；网页「电脑」列表这台离线。恢复后：自然回「在线」，原因清空，网页这台在下一次心跳后在线。
- 会不会让人误以为必须重新登录：「请在设置中重新连接」在会自愈的情况下确实多了一步，但点「重试」在两种情况下都能好（会自愈的照样换钥成功），
  而 401 本身分不出会不会自愈。**建议不改字**。没有截图：Windows 只有测试机，今天未排，真机轮次时截「停用中」「恢复后」两张补进本节。

## 同类核对

| 同类 | 结果 |
|---|---|
| Cowork（`exp_`）/ ERP（`pcc_`）两种通道 | 同一段代码：记 401、标记、再探、恢复都在 `device_link.Rejections`，一起改 |
| 取任务 / 心跳 / 文件夹同步 / 按需请求四个记 401 的入口 | 都记到同一个全局 `REJECTIONS`；再探在取任务循环（进写账线的成员，跑自己的心跳）与按需请求线程（所有成员，含不进写账线的只读文件夹成员，跑一轮按需请求）两处发，排期按密钥共用一份，合起来每个间隔只探一次；恢复由任一入口的成功触发 |
| 有界面（托盘）/ 无界面（`main.py` 多成员循环） | 两处回调都传钥、都走 `settle` |
| `superseded` / `claimed_elsewhere` | 有意不同：服务端明确说的，不探（后者的钥服务端仍认，探了会误恢复） |
| DMS | 没有 CC 机器通道（`products.py:22` 一律拒），不涉及 |
| 同机多成员 / 多站点 | 按钥记、按成员存，一停一好互不影响（用例 `test_a_rejected_member_does_not_slow_or_stop_the_other_member_on_the_same_computer`） |

## 验证

- 单测：companion 全部 3150 过、62 跳过（cc-venv，220 秒）。新增 `test_device_link.py` 6 条、`test_multi_profile_worker.py` 2 条，`test_multi_profile_integration.py` 1 条补恢复与 `kept`。
- 本机模拟（`~/pearnly-devtools/cc-key-1215/sim_reject_then_accept.py`，日志 `sim.log`）：假服务端先全回 401、12 秒后认；真 `MultiProfileWorker` + `QueueClient` +
  `_run_periodic` + 全局 `REJECTIONS`，时间常数缩成 2 / 3 / 6 秒。结果：3.5 秒标 `rejected`、停领单；7.1 秒再探心跳 401；13.1 秒再探心跳 200 → `revived`；
  13.6 秒起照常领单，排着的 J1 只领一次、只做一次。
- 代码审查（medium，926acf071）：3 条全修（398e7af31）——①重要：只读文件夹成员不进取任务线程（`config.polls_queue`），原来永远探不到 →
  按需请求线程也按同一份排期再探（用例 `test_a_rejected_read_only_member_is_probed_here_and_revived_when_the_server_takes_its_key_again`）；
  ②小：无界面 / 云端不重启线程，恢复后清掉停用前的取任务 401 退避；③原有：`device_link` 文件头「从不停用」过时，已改。
- 全闸门、契约测试：见下方闸门记录。

## 真机步骤（测试机 1，等主会话排期，约 40 分钟）

| 步 | 做法 | 看什么 |
|---|---|---|
| 0 | 装本分支打的 1.12.28 测试版；连 testerp（ERP，`pcc_`）；记下设置页与网页「电脑」列表现状 | 在线 |
| 1 | testerp 上把这台电脑的签发人临时停用（或 `testenv.sh` 切实验栈且不同步这台的密钥摘要），等 ≥ 2 分钟 | 日志「连续 401，标出来」；设置「需处理 / 未连接 / 重试」；网页离线；截图 |
| 2 | 不开对话页，恢复签发人（或切回） | 最晚 5 / 10 / 20 / 40 / 60 分钟的某一次再探后日志「再探成功，恢复」，设置回「在线」，网页在线；截图 |
| 3 | 恢复后在 testerp 推一张测试单（只写测试账套） | 照常写入，只写一次 |
| 4 | 再造 401（同步骤 1），这次打开 CC 对话页 | 对话页自动换钥，成员恢复；随后的再探不再改动、钥只有一把（日志 `kept` 或不再探） |
| 5 | 在「电脑」列表移除这台 | 一直停着、不恢复；设置「电脑已移除 / 连接」 |
| 6 | 收尾 | 签发人 / 域名还原、回读 |

## 1.12.28 要带的改动（本分支）

- CC 桌面版：被服务端连续拒绝（401）而停用的成员，按 5 分钟起翻倍、最长 60 分钟再探，服务端又认就自己恢复；服务端明确说被顶替 / 被另一台认领的不变。
- 合入顺序：`pearnly/cc-site-switch` 先，本分支后（文件不交叠）。版本号不在本分支改。

## 闸门记录

| 提交 | 检查 | 结果 | 日志 |
|---|---|---|---|
| 398e7af31 | 全闸门 `gate.sh` | 325 步全过（含 `tests/test_companion_contract.py`），exit 0 | `~/pearnly-devtools/cc-key-1215/gate-398e7af31.log` |
| 398e7af31 | companion 全部单测 | 3151 过、62 跳过 | `companion-398e7af31.log` |
| 398e7af31 | 本机模拟先拒后认 | 3.6 秒标 rejected、13.1 秒 revived、J1 只做一次 | `sim-398e7af31.log` |
| — | 候选离线 | 不跑：服务端没动 | — |
| — | 真机 | **没测到——上线前必须补**：主会话 12-15 定并入 CC 1.12.28 发版检查（装测试版那轮在测试机 1 做上面 6 步，停用 / 恢复显示截图同轮补进「显示现状」） | — |

## 合入安排（主会话 12-15 回复）

小表认可；显示不改字同意。与 cc-site-switch 文件不交叠，不等它；排在自动推送整改之后，主会话通知「轮到你」时：变基到当时的 origin/main →
重跑全闸门与 Companion 检查 → 等 CI → 合入占位读回 → 快进 main → 推送 → 回读 → 清理。真机见上「闸门记录」。
