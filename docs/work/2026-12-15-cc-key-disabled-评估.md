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
