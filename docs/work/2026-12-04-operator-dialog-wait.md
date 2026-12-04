# 代录：Express 无响应与锁框统一等待（12-04 706 定因与修法）

分支 `pearnly/operator-capslock`（基线 `6e43b98e0`，本地已变基、未推送）。只改 CC 桌面版 `companion/`，不动服务端、不动文案、
不新增原因码。CC 桌面版版本号不在本分支改。

## 定因（摘要）

12-04 21:36 测试机（后台做法）录 HP 现购，另一台电脑持着 APMAS 第 706 行：

1. 供应商回车后 Express 弹锁重试框，并且**无响应**（锁重试循环里不处理消息，截图 c6_lc7 右侧残影）。读字全靠
   `SendMessageTimeoutW(WM_GETTEXT, SMTO_ABORTIFHUNG, 200ms)`，全部回空：回执 `unknown dialog: ` 冒号后是空的。
2. 配方只按文字认锁框；读不到字只重读 5 秒，然后当认不出的框交 AI，`LOCK_WAIT_S=120` 根本没开始计。
3. 交 AI 第一件事是截图，后台做法 `PrintWindow` 没有时限、要等 Express 画完，卡到锁放开（约 4 分钟），AI 看到的是已经
   变了的画面，判 need_human。
4. 取任务、心跳、录单在同一条线程上串行；录单期间旁路线程每秒无条件替它报活，看门狗看不见卡死。
5. 等锁秒数只在内存里，批次文件不存，50 秒那次从批次文件看不出有没有正常等。
6. 顺带：后台打字不看发送结果，无响应时静默丢字、读回空串被当成「读不到」放过；回车是投递的，排队、锁放开后补发；
   存单前锁超时放弃时再等一轮 120 秒，原因被改写成 `left_open`。

完整定因、时间线、B1–B3 原表见侧边记录 `代录弹框-动作点核对与706定因-1204.md`（证据 `~/pearnly-devtools/w9-706-logs/`）。

## 修法（本批全部按类修）

| # | 主会话定的 | 做法 | 位置 |
|---|---|---|---|
| 1 | 认框不靠发消息读字 | `windows()` 每个窗口另带 `hung`（`IsHungAppWindow`）、`owner`、`rel`（相对 Express 主窗口）、`kids`（前 24 个子控件类名与相对位置）、`read`（msg / itext / none）；窗口无响应时**一个读字消息都不发**，子控件的字用 `InternalGetWindowText`；发消息读到空串的也补上它；整轮读字 1.5 秒总预算（超了标 `partial`）；「读满 40 条非空才停」改成「读过 40 个子控件就停」。`main_window` / `fit` / `settle` 改用只枚举、不读字的轻量清单；`toolbar` 一次只枚举一遍。配方 `record_lock` 加 `shape`（无标题栏、属于主窗口、1–3 个 Button、2–4 个 Edit、共 4–16 个子控件、大小范围），`Recipe.match_shape` 在一个字都读不到时按结构认锁框。标题（`GetWindowText`，不发消息）带 Message# 号的框照文字认 | `win32_desk.py`、`recipe.py`、`recipes/express-1.0.1.94.json`、`engine._lock_box` |
| 2 | 无响应统一进「等待」 | `_wait_locks` 合并成 `_wait_blocked`：锁框（字或结构）、Express 无响应（`responsive`：`IsHungAppWindow` 或空消息 1 秒不回）两种从**首次发现**起按时钟（`Engine.clock`，默认 monotonic）共用 `LOCK_WAIT_S`；中途恢复照常往下；满了认得出锁框 `Blocked("record_locked")`，认不出 `ExpressHung`（原因 `unknown_screen`）。不并入 network_wait，没有新原因码、新文案。有响应、只是读不出字的框仍只重读 `BLANK_DIALOG_S`。等过的秒数写进这张记录的 `issues`（`{kind: lock_wait, seconds, how: recovered/timeout, hung, box: lock/unknown/none, stage}`），批次落盘（`batch.py` 合进 `DocState.issues`，不进回执、不进界面） | `engine._wait_blocked / _wait_record`、`batch.py` |
| 3 | 每个动作有超时、动作之间查模态框 | desk 层：发键 / 命令 / 按钮 / 菜单 / 关单据窗口 / 点明细前先问一声（`_gate`，空消息 1 秒），不回就不发（`desk.Hung`，结果带 `hung`）；读字 / 读工具栏的消息超时记 `_read_failed`，回复带 `hung`。引擎层（`_desk_act`）：某个动作因无响应没发出去 → 等，恢复后从那个动作接着做（打字从整批头上重来：先全选再打）；只读的一批读时无响应 → 等，恢复后整批重读；动过手的一批做完时无响应 → 等、刷新窗口清单，不重做。`_wait_for`、单位框等待改按时钟计。开单据窗口后（发菜单前后窗口对比，看到新框就不再等满 60 秒）、新建后当场查一次弹框（`_dialogs_after`）；基准窗口只记 Express 本身的窗口，开窗那一刻已经弹着的框不再被藏起来。一次 desk 动作超过 10 秒写一行日志 | `win32_desk.do/_gate/act`、`bg_desk`、`engine._desk_act/ensure_form/run_fixed` |
| 4 | 截图与交 AI 前先判无响应 | 后台做法截图先问 `responsive`，无响应不截（`Hung`，引擎去等）；`PrintWindow` 放在线程里做，8 秒没回就放弃这一张（线程自己画完后收拾 GDI 对象），上一条还卡着时不再另开。`checkpoint` 和 `_recover`（交 AI 前）先问一声 Express，无响应先等。`ExpressHung` 进 `helper.RAISE_THROUGH`，AI 接手途中撞上直接往外抛 | `bg_desk.screenshot`、`engine.checkpoint/_recover`、`helper.py` |
| 5 | 打字不再静默丢字 | 后台 `type_any` / 全选看每一条 `_send` 的结果，没送到就停下抛 `Hung`；`_press` 在 `IsHungAppWindow` 时不投递。无响应时读回为空不会被当「读不到」放过：读的那一批带 `hung`，等恢复后重读再核对 | `bg_desk.type_any/_select_all/_press` |
| 6 | 存单前锁超时不再等第二轮、原因不改写 | 等满后 `_gave_up`：放弃时 Express 还挡着就直接 held（不点、不再等 120 秒）；`_leave` 不再把原因改写成 `left_open`，也不再去读还挡着的 Express | `engine.abandon/_leave/_still_blocked` |
| 7 | 看门狗看得见卡死 | **选「旁路报活只在引擎真有进展时报」**：`watchdog.Progress`（全进程一份 `OPERATOR`），desk 每次 `act`、引擎每次动作与等待一拍、等人每一轮都 `mark()`；AI 一轮请求前 `mark(hold_s=TIMEOUT_S+30)`；`_beating` 的旁路线程只在 `fresh()`（60 秒内有进展）时 `tick()`。理由：改动最小（一个小类 + 几处 mark，不动取任务线程与成员串行的结构）；单开心跳线程要改 `multi_profile_worker` 的串行设计，还会让真卡死时心跳照常、更看不见 | `watchdog.py`、`gui_tray_workers._beating`、`presence.py`、`operator_ai.py` |
| 8 | 单测 | 见下 | — |
| 9 | 诊断日志（主会话补充） | 进入等待写一行 `operator wait start`：批次、单、步骤、是否无响应（及原因：IsHungAppWindow / WM_NULL 毫秒）、是否认成锁框、首次发现时刻，每个新框的类名、标题、窗口矩形、相对主窗口位置、子控件类名（前 12 个）、`IsHungAppWindow`、字从哪来、字是否为空；结束写 `operator wait end`：恢复 / 满时限、等了几秒、最近一次截图用时。转人工截图写 `operator evidence shot` 用时。都在真实 win32 路径上（字段来自 `WindowsDesk.windows()`），不含账套业务数据 | `engine._wait_note/_wait_record/evidence_shot` |

另：开 Express（session）时主窗口无响应、读不了状态栏，不再报 `company_mismatch`，接着等，等满总时限照旧报 `unknown_screen`。
空闲检查（`open_unknown` / `unsaved_open` / `answer_held`）不在无响应时等 120 秒：当还开着、不放手、不点。

## B1 动作点同类核对

记号：已覆盖（本批之前就有）/ 本批补（已做）/ 不适用。「无响应」列指 Express 不处理消息时的结果。

| # | 动作 | 动作有时限 | 动作后查模态框 | Express 无响应时 |
|---|---|---|---|---|
| S1 | 启动 Express、等主框架 | 已覆盖（60 秒按时钟） | 已覆盖（stage） | 本批补：不误报公司不对，接着等 |
| S2 | 自动登录 | 已覆盖 | 已覆盖 | 本批补：读窗口清单不发消息，登录窗按标题认（不发消息）；登录本身不加闸（不改登录流程） |
| S3 | 选公司 | 已覆盖 | 已覆盖 | 本批补：公司列表按钮字用不发消息的字补；认不出照旧等满报 unknown_screen |
| S4 | 工作日期框「ตกลง」 | 已覆盖 | 已覆盖 | 本批补：按钮前把关（无响应不发） |
| E1 | 关旧单据窗口 | 已覆盖（6 轮） | 已覆盖（1312 按标题认） | 本批补：关窗前把关、无响应等 |
| E2 | 菜单开单据窗口 | 本批补（按时钟） | 本批补（看到新框就停下当场查） | 本批补 |
| E3 | 记基准窗口 | 不适用 | 本批补（开窗时已弹着的框不再藏起来） | 本批补 |
| E4 | 「新建」 | 本批补（按时钟） | 本批补（新建后当场查） | 本批补：工具栏读字超时不再当成「灰掉」，等恢复再读 |
| E5 | 表头回车走格 | 已覆盖 | 已覆盖 | 本批补：回车前把关；读焦点超时等恢复再读 |
| E6 | 表头填值 | 本批补（发字超时即停） | 已覆盖 | 本批补：不丢字、整格重来、读回为空不放过（**本次 706 就在这一步**） |
| E7 | 点进明细格 | 已覆盖（投递） | 已覆盖 | 本批补：点之前把关 |
| E8 | 移到品码栏 | 已覆盖 | 已覆盖 | 本批补（同 E5） |
| E9 | 明细逐格 | 本批补（同 E6） | 已覆盖 | 本批补（同 E6） |
| E10 | 单位框「ตกลง」 | 本批补（按时钟） | 已覆盖（按标题「หน่วยนับ」，不发消息也认得） | 本批补：读超时等恢复再判，不再当成「没弹」 |
| E11 | 保存前读合计 | 本批补（读字超时即标） | 不适用（只读） | 本批补：读超时等恢复再读，不截图 |
| E12 | 「保存」 | 本批补（按时钟） | 已覆盖 | 本批补：锁框读不出字按结构认、等满按锁交人 |
| E13 | 读回账套（DBF） | 遗留（文件读不经 Express，SMB 卡住没有上限） | 不适用 | 不适用 |
| E14 | 存档证据截图 | 本批补（8 秒） | 不适用 | 本批补：无响应不截 |
| E15 | 放弃（等锁 → 关框 → 取消 → 作废） | 已覆盖 | 已覆盖 | 本批补：等满停下的不再等第二轮、原因不改写 |
| E16 | 转人工截图 | 本批补（8 秒） | 不适用 | 本批补：无响应不截 |
| E17 | AI 接手 | 本批补（截图 8 秒；HTTP 已有超时） | 已覆盖 | 本批补：交 AI 前先等；接手途中撞上无响应超时直接往外抛 |
| E18 | 空闲时留着等人的单、答框、关 Express 前收尾 | 本批补 | 已覆盖 | 本批补：不在无响应时等，当还开着、不放手、不点 |

## B2 弹框（配方 14 条 + 写死的）在 Express 无响应时

| 弹框 | 现在怎么认 | 无响应时 |
|---|---|---|
| unit 单位框 | 标题 / 文字 | 已覆盖（标题含「หน่วยนับ」，标题不发消息） |
| picker 查找框 | 文字 | 本批补：标签用不发消息的字（`InternalGetWindowText`）；读不到的照「无响应」等，恢复后再认 |
| 1029 / 4108 / 4079 / 4107 / 605 | 文字（Message# 号在标题里） | 已覆盖（标题不发消息）；正文本批补用不发消息的字 |
| 进项 / 销项服务税口径 | 文字 | 本批补（同 picker） |
| 负库存 4224/4091、期间外 Msg 70、授权 -330 | 文字（号在标题里） | 已覆盖（标题）；-330 在开窗 / 新建后当场认（本批补） |
| **record_lock 锁重试** | 文字 + **结构（本批补）** | 本批补：字读不到按结构认，按锁等满交人 `record_locked` |
| network -70 | 文字 / 窗口全没了 | 已覆盖（窗口全没了）；正文本批补用不发消息的字 |
| 1312 无明细取消确认 | 标题 | 已覆盖 |
| 作废确认 ยกเลิกเอกสาร | 文字 | 本批补（不发消息的字）；无响应时按钮前把关、等 |
| 登录 / 公司列表 / 工作日期 | 标题 / 按钮字 | 登录已覆盖；其余本批补（不发消息的字） |
| 配方外业务选择框 | 按钮字 | 本批补（按钮字用不发消息的字补） |
| 配方外未知框 | — | 本批补：无响应先等，满了 `unknown_screen` 交人，不截卡住的图、不交 AI |

## B3 动作 × 弹框矩阵（无响应 / 读不出字时）

原表斜线后几乎全是「交 AI（截图卡住）」。本批之后统一为：**先等**（锁框或无响应，从首次发现按时钟共 120 秒）→ 恢复就照斜线前
的处理继续 → 满了交人（认得出锁框 `record_locked`，认不出 `unknown_screen`），不截图卡住、不交 AI、不改写原因。逐格：

| 动作 \ 弹框 | 锁重试 | 查找框 | 提醒类 | 负库存 | 期间外 | -330 | 服务税口径 | 网络 -70 | 未知 / 业务选择 |
|---|---|---|---|---|---|---|---|---|---|
| E2 开单据窗口 | 本批补 | 不适用 | 不适用 | 不适用 | 不适用 | 本批补（当场 X） | 不适用 | 已覆盖（C） | 本批补（先等再交） |
| E4 新建 | 本批补 | 不适用 | 不适用 | 不适用 | 不适用 | 本批补（当场 X） | 不适用 | 已覆盖 | 本批补 |
| E5-E6 表头 | 本批补（706） | 本批补 | 本批补 | 不适用 | 本批补 | 本批补 | 不适用 | 已覆盖 | 本批补 |
| E7-E9 明细 | 本批补 | 本批补 | 本批补 | 本批补 | 不适用 | 不适用 | 不适用 | 已覆盖 | 本批补 |
| E10 单位框 | 本批补（读超时等） | 不适用 | 不适用 | 不适用 | 不适用 | 不适用 | 不适用 | 不适用 | 本批补 |
| E11 读合计 | 本批补（不截图） | 不适用 | 不适用 | 不适用 | 不适用 | 不适用 | 不适用 | 不适用 | 本批补 |
| E12 保存 | 本批补 | 不适用 | 本批补 | 本批补 | 本批补 | 不适用 | 本批补 | 已覆盖 | 本批补 |
| E15 放弃 | 本批补（不等第二轮） | 已覆盖 | 已覆盖 | 不适用 | 不适用 | 不适用 | 已覆盖 | 已覆盖 | 已覆盖（held） |
| E17 AI 动手后 | 本批补（往外抛） | 已覆盖 | 不适用 | 已覆盖 | 已覆盖 | 已覆盖 | 不适用 | 不适用 | 已覆盖 |

## 单测

- `tests/_fake_express.py`：假时钟（`clock()` 随假等待前进）；`responsive` 动作；无响应时回复带 `hung`、发键被拒（`Hung`）、
  读格子回空、截图记 `shots_while_hung`；注入 `hung_lock_at:party`（读不到字、只有结构的锁框）、`hung_no_box:party`、
  `hung_on_type:<值>`（打一半无响应）、`box_on_open` / `box_after_new`（-330）。
- `tests/test_operator_engine.py`：无响应锁框等过去存成（不叫 AI、不截图、issues 记 recovered 秒数）；存单前锁一直不放只等一轮、
  `record_locked` 不改写、框没被点；无响应无新框恢复继续 / 一直不恢复 `unknown_screen`；打字丢字整格重来；`_wait_for` 按时钟；
  开窗 / 新建后的 -330 当场拦、不叫 AI；有响应但读不出字的框仍只短暂重读；等锁秒数落进批次文件。
- `tests/test_operator_bg_hung.py`（假 user32）：无响应时读窗口清单一个读字消息都不发、用不发消息的字与结构；读字超时回复带
  `hung`；无响应不投递回车；发字没送到即停；无响应不截图；`PrintWindow` 不回时放弃、不叠开；按结构认锁框。
- `tests/test_operator_parts.py`：开 Express 时无响应不报公司不对。
- `tests/test_watchdog.py`：进展时标；旁路在没有进展时不再替代录报活。
- `tests/test_operator_clean_exit.py`：动作分发改名 `_do`，守卫的允许清单同步。

## 验证状态

- 实现：本分支，见提交。
- 本地测试：`cd companion && pytest tests` 全过；`scripts/check-architecture.py`、`tests/test_companion_contract.py` 通过。
- 未做：实机（测试机）复测、C0 实机抓锁框结构。`record_lock.shape` 的数值是按 12-04 截图推的，复测时按 CC 日志
  `operator wait start` 里的 `kids` / `rect` 校正。部署与合入由主会话按流程做。

## 遗留

- **C0 实机抓取**：锁框的真实类名、子控件构成、`IsHungAppWindow` 与 `PrintWindow` 耗时还没在实机上记过；结构签名先按截图推。
  结构对不上时仍会等满 120 秒，只是原因报 `unknown_screen` 而不是 `record_locked`。
- **E13 读账套没有时限**：读 DBF 不经 Express，SMB 卡住时没有上限（看门狗现在看得见）。不在本批范围。
- **取任务线程串行**：一张代录单在等（最长 120 秒 + 收尾）时，同一台电脑别的成员的心跳照旧要等它（现有设计，主会话 C4 选了小改）。
- `InternalGetWindowText` 对编辑格只能拿到建窗口时的字：锁框里的文件名 / 行号在无响应时读不到，只有标签。
- 前台做法（非后台）截图走屏幕 DC，不受 Express 卡住影响，没有加线程限时。

## code-review（medium，12-04）结论与处理

分支已由主会话变基到 origin/main 并推送为 `f400560ba`（新单测里的真实服务器名 / 电脑名被公开扫描拦，已改成占位
`\\server\ACCOUNT\TEST`、`USER`；以后测试数据一律用占位值）。审查各条处理如下（都在本分支后续提交里）：

| # | 问题 | 处理 |
|---|---|---|
| 1 | 批次暂停循环、断线等待只 sleep 不刷新进展时标，约 150 秒被判卡死重启取任务线程 | 已修：`Runner` 的 sleep 包一层，每次等之前按这一下的时长 `mark(hold_s=秒数+30)`、等完再 `mark()`，暂停、断线、等开始时刻都覆盖。单测 `test_watchdog.py` |
| 2 | MR.ERP 代录不刷新进展时标，被 `_beating` 包住，一张超约 150 秒没调 AI 就会被重启 | 已修（首选做法）：`ProcessDesk.call` / `LocalDesk.call` 每次调用前按 `timeout+40` 预留、回来再刷新；MR.ERP 等人循环每轮刷新。CC 窗口取实时画面 / 「查看」（带 `wait`）不刷新，不替卡住的录单报活。单测 `test_watchdog.py` |
| 3 | `_gave_up` 收尾时不清零：锁超时后收尾 / 关 Express 时 Express 忙几秒，读超时被误读成「不在编辑中」，可能截半截单或漏作废 | 已修：拆成 `_no_wait`（不再等）与 `_keep_reason`（原因不改写）。`abandon` 确认 Express 不再挡着（问一声有响应、没有锁框）就清 `_no_wait`，`settle_open` 开头也清；`_leave` 仍按 `_keep_reason` 跳过 `unsaved_open`。单测：锁超时停下、锁放开后收尾时 Express 又忙几秒，照等照重读、取消干净，原因仍 `record_locked` |
| 4 | 没有全选的打字批（AI 打字、下拉框表头 `[type, wait]`）打到一半整批重来会重复半截（AB+ABC→ABABC）；`{KEY n}` 中途无响应会多按 | 已修：desk 的 `Hung` 带 `partial`（打字已落下几个字）和 `rest`（一串键还没发的部分）；引擎恢复后：打字半截先补一次全选（后台做法的全选是发消息，下拉框也安全）再从这个动作重打，补的全选结果不回给调用方；一串键只补 `rest`（`{ENTER 6}` 发了 2 下只补 `{ENTER 4}`）。后台 `key_combo` 的重复改成一次 `{NAME n}`。单测：引擎与 desk 两层 |
| 5 | 只在「一个字都读不到」时按结构认锁框，但无响应时 `InternalGetWindowText` 读得到按钮字 ยกเลิกการทำงาน，于是认不出、满 120 秒报 `unknown_screen` | 已修：按结构认只看「Express 无响应」（等待里问到的结果，或这个窗口 `IsHungAppWindow`），不看有没有字；Express 有响应时一律不按结构认（不把同样形状的查找框误认成锁框）。假 Express 的锁框改成只读到按钮字，原有的锁超时用例照样报 `record_locked`；另有单测核「有响应不按结构认」 |
| 6 | `answer_held` 回 `busy` 时答案丢 | 已做（简单）：批次把答案留在本机，下一次「留着等人」检查（`still_held`）再点，点前照样核框没变、按钮还在；点上了就清掉。单测 `test_operator_batch.py` |
| 7 | 读字总预算用完会跳过状态栏且不标 partial，开 Express 时可能报 `company_mismatch` | 已修：状态栏不受读字总预算限制（总是读），无响应读不了时标 `partial`；session 遇主窗口 `hung` 或 `partial` 不下「开着别的公司」的结论、接着等。单测 `test_operator_bg_hung.py` |
| 8 | 开单据窗口时一闪而过的临时框会被提前当弹框查 | 不修，列入遗留：复测时对照 `operator wait start` / 窗口清单核实是否真有这种临时框 |
| 9 | 120 秒按每次等待分别计时，`_desk_act`「等到恢复后重试」无总上限 | 已修：每张单各次等待累计（`_waited_total`），上限 `WAIT_TOTAL_ROUNDS`（3）× `LOCK_WAIT_S`；前几次用掉的不再给，满了照同样规则交人（锁框 `record_locked`，否则 `unknown_screen`）。读超时假象另有连续 3 次照原样回的保护。单测 |

审查后的遗留补充：
- 第 8 条：开单据窗口时的临时框（复测核对窗口清单）。
- `settle_open` 清了「不再等」后，关 Express 前若 Express 仍挡着，会在这张单剩下的总等待额度内再等（最多到总上限），比不等多花时间，换的是不留半截单。

## 真机 706 复测（12-05，253fbbc11）与第二轮修复

证据：`~/pearnly-devtools/capslock-706-253fbbc11/logs/`（`c7-companion.log`、`c7-window.log`、`c7-batch-a/b.json`、
`c7-winlist-purchase.txt`、`c7-winlist-sales.txt`）。

- a 锁 50 秒：通过（`operator wait start` lock_box=True cls=#32770 rect=[420,687,884,957] kids=Button+11 Static hung=False →
  recovered 38.4s → 存成；lock_wait 进了批次 issues）。
- b 锁 7 分钟：第一轮正确（00:12:22 → 00:14:23 timeout 121.4s → human / record_locked），之后同一张又等了两轮：
  00:15:37 留着等人检查放手 → 00:15:39 第二次 wait start → 00:17:41 timeout → `operator close … left for a person` →
  00:17:47 又放手 → 00:17:49 第三次 wait start → 00:18:46 看门狗「poll loop 卡死 194s → 自愈重启」→ 00:19:08 锁放开 recovered。
- d 看门狗：第一轮（录单中）没重启；第三轮（空闲检查里）被重启。

### 定因（行号是修复前 253fbbc11）

1. **放手条件只看「认不出的框」**：`engine.py:867` `open_unknown` 只回 `_match(w) is None` 的框；锁框配方认得（`record_lock`），
   所以锁还在时 `batch.py:537` 的「留着等人」检查判「没有认不出的框」→ `batch.py:556` 放手。
2. **放手后关 Express 的收尾又去等锁**：批次已收尾（finished），放手后 `batch.py:560` `_close` → `_leave_clean` →
   `engine.settle_open` → `engine.py:1386` 把「不再等」清掉 → `abandon` → `_wait_blocked` 再等锁 120 秒（00:15:39 那一轮，
   `stage=header` 是这张上次留下的阶段，不是重新录单）。等满 → 收尾收不干净 → `_leave_clean` 记回 held（00:17:41
   `operator close`）→ 下一次检查又放手（00:17:47）→ 第三轮。引擎 / 批次没有重新录这张（`run_one` 对 WAITING 的单直接返回），
   是「交人后的收尾」在重复等锁。
3. **空闲时的代录工作没有旁路报活**：「留着等人」检查与收尾在取任务线程的空闲分支里跑（`multi_profile_worker.py:357`
   `operator_idle`、`:339` `operator_controls`），不在 `PollWorker._beating` 里；收尾等锁期间取任务循环不打时标，
   00:15:37 起两轮等待累计约 194 秒，看门狗判卡死重启。

### 修法

| # | 做法 | 位置 |
|---|---|---|
| 1 | 「留着等人」检查把锁框（字认得出，或 Express 无响应时按结构认出）当成还挡着；Express 无响应本来就当还开着。锁框在就一直留着：不放手、不关 Express、不收尾、不再等。锁放开后才放手，关 Express 前的收尾按 `abandon` 原规则（确认不挡着才清「不再等」）把编辑中的单取消干净；这张保持 human / record_locked 等人，用户点重试或服务端重派才再录 | `engine.open_unknown` |
| 1 | `settle_open` 不再清「不再等」：Express 还挡着就原样留给人，已经不挡着由 `abandon` 清 | `engine.settle_open` |
| 2 | 空闲时的代录工作（`operator_controls`、`operator_idle`）经 `MultiProfileWorker(operator_beat=…)` 包一层；托盘里是 `PollWorker._operator_beat`（代录宿主起过才包 `_beating`，没代录过的电脑不多开线程） | `multi_profile_worker.py`、`gui_tray_workers.py` |
| 附 | 配方锁框结构按真机实抓改：Button 1–3 个、Static 6 个以上、子控件共 7–24 个、没有 Edit（原来按截图推的「2–4 个 Edit」不对，Express 无响应时会认不出、报成 unknown_screen） | `recipes/express-1.0.1.94.json` |

单测：`test_operator_batch.py`（锁一直在：交人后检查三次都留着、只有一次 wait start、不关 Express；锁放开后放手、收尾取消干净、
不自己重录）；`test_operator_engine.py`（锁还在时收尾不再等一轮；锁放开后收尾时 Express 忙几秒照等、取消干净）；
`test_multi_profile_worker.py`（空闲的代录工作经 `operator_beat`）；结构用例改成实抓的样子。

### 已知（本批不修）：开单据窗口时一闪而过的框

复测窗口清单（`c7-winlist-purchase.txt`、`c7-winlist-sales.txt`）：采购、销售开单据窗口时都闪过带标题的 `#32770`（约 0.24 秒）、
`Message#. 4079`（约 0.23 秒），主窗口还短暂无响应 10.1 秒；这些都没有被误认、没有交人（引擎的等待与重读把它们等过去了）。
审查第 8 条（开窗时临时框被提前当弹框查）本批不修，以后真机出现误认再处理。
