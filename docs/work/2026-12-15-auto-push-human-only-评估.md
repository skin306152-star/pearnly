# 需求影响评估：自动推送收口（网页 / LINE 永远人点，定时任务三处改对）

- 分支 `pearnly/auto-push-human-only-047a1d`，基线 `c1aa854dd`（= 开工时 origin/main）。
- 读的代码以这个基线为准；线上 af7519e1f 在这几处与基线一致（主会话 12-15 摸排，`~/pearnly-devtools/工作清单-1215.md` 末尾）。
- 本文只写事实和建议；要定的放第 12 节。主会话 12-15 已批复（第 14 节），文案 T1 / T4 待用户答复前不动。

## 0. 需求原文与理解

- 原话（用户 12-15，经主会话转述）：「照你建议改，网页和LINE永远要人点」。被同意的建议原文：网页上传和 LINE 改成永远只提议、必须人点才写，
  不管升没升档；文件夹定时任务保留自动写（那是人专门设好的），但把三处改对（第一个月期限、MR.ERP 定时任务、界面文字与行为一致）。
- 我的理解：
  1. 网页上传、LINE 进来的票：扫描照旧判类、冻结「待推送」提议，**任何档位都不再无人值守写账**；
  2. 定时任务（文件夹）Express A 类「新客户第一个月照推」要有真正的期限；
  3. MR.ERP 定时任务现在不判不分档、有啥推啥，要收口；
  4. 「本月」卡档位显示与实际行为一致。
- 不在范围：同税号多档（分支 `pearnly/party-file-choice-f6f9d2` 在做，本任务只说明衔接）；升降档阈值本身；识别；CC 对话 / 待处理里人点的推送（本来就不看档位，不动）。

## 1. 现状（读代码得到的事实，带文件:行）

| # | 事实 | 位置 |
|---|---|---|
| F1 | 网页 / LINE 自动推：每 5 分钟 cron 扫 `push.automation.sweep.run`，识别满 15 分钟、没人动、近 3 天的票，以上传人身份 `assess` 后 `action == push` 就 `application.submit` + `confirm` 真推 | `push/automation/sweep.py:82-151`，hooks `*/5` `hooks.py:596` |
| F2 | 判「推不推」的唯一一处是纯函数 `rules.action`：upload / line 在 L1 / L2 的 A 类（L2 的 B 类另要 `B_AT_L2`，现为 False）且回读不旧 → push | `push/automation/rules.py:77-103` |
| F3 | 定时任务 A 类在 L0 走「基线」：`baseline == "new"` 照推；`"ok"`（最近一完整期 A 被改 ≤1%、无核不上）且回读不旧也推 | `rules.py:88-93`，`companies/automation_rules.py:129-145` |
| F4 | 「新客户」= 公司档位行从没升降过、也没有合格回读的期；**没建公司主档的账套** `tier_for_push` 回 None → 推送侧一律 `baseline=new`，**永远照推** | `companies/automation.py` `tier_for_push`，`push/automation/service.py:35-48` |
| F5 | MR.ERP：`assess` 对非 Express 回 `{"assessed": False}`，定时任务 `_push_to` 只在 `adapter == "express"` 时判；MR.ERP 定时任务「没有要选的就推」，不分 A/B/C、不过第 2 条核对（重复分流、图片单、日期可疑、`account_match`） | `push/application/assess.py:62-78`，`folder_intake/push.py:221-226`；设计第 19 条「已知缺口」 |
| F6 | LINE 的票：LINE 入口 `line/intake.py:92` 交识别，落票统一在 `ocr/execution/workflow.py:244` 写 `source="manual"`；全仓没有任何地方写 `source="cowork_line"`。所以 `sweep.py:90` 与 `assistant/pending_api.py:348` 的 `row.source == "cowork_line"` 永不成立，**LINE 票的 trigger 一直记成 `upload`**；`push/native/completion.py:53` 的 LINE 成功通知分支也永不进 | 同左 |
| F7 | 领单重核：冻结了 `automation` 的推送记录领单时比指纹，变了就作废转提议；只比档位 / 规则 / 记忆，不看 trigger | `push/native/service.py:651-725` |
| F8 | 待处理「按记住的账套接着判」`_continue_one` 只重判、记提议，不推 | `assistant/pending_api.py:330-370` |
| F9 | 「本月」卡：`co.ledger.automation`「自动推送」+ 档位名 L0「只提议」/ L1「按规则」/ L2「整月」；L0 的定时任务实际会推（F3/F4），显示与行为不符 | `frontend/assistant/src/components/month-ledger.tsx:120-122, 215-218`，`i18n.ts:794-796 / 880-882 / 965-967 / 1045-1047` |
| F10 | CC 模型提示里写死了「L0 propose only, L1 by rules, L2 whole month」 | `assistant/company_tools.py:43-46` |
| F11 | 线上（主会话只读，12-15）：三个 Cowork 站没有档位行（全 L0）、历史自动推 0 条、撤回 0；真实租户 erpcowork 没有文件夹任务 | `prod-ro-1215/auto.out` |

## 2. 方案（四件）

### 第 1 件：网页 / LINE 永远只提议

- **改在判定的唯一一处** `rules.action`：trigger 为 upload / line 时，A、B 一律 `(propose, "human_only")`，C 照旧 stop。不看档位、不看回读。
  这样 `assess` 的所有调用方（扫描、待处理接着判）自动一致，不在各调用点分别加判断。
- **去掉扫描里真推的代码** `sweep._push` 及 `one()` 里 push 分支：扫描只剩「判类 + 记提议 / 记要选的项」。即使以后有人把 `action` 改回去，扫描也没有写账的路。
  文件头、cron 注释同步改成「只判、只提议」。
- **领单兜底**：`push/native/service.py` 领单重核加一条——冻结的 `automation.trigger` 是 upload / line 的推送记录一律作废转提议（复用 `_withdraw_automation`，原因 `human_only`）。
  线上这种记录是 0 条（F11），这条只防部署瞬间在途、或别的环境（testcowork）残留。
- **旁路核对**（逐条）：
  - 扫描 `sweep.one` → 改后只记提议 ✔；
  - 待处理接着判 `_continue_one` → 本来就不推 ✔（F8）；
  - 领单重核 `_automation_stale` → 只会把自动推撤成提议，不会新推 ✔，再加上面的兜底；
  - 撤回 `withdraw_automation` / `withdrawn` → 只清状态 ✔；
  - 提议冻结 `rules.proposal` / 人推时 `compare` → 人点才走，不变 ✔；
  - 网页 / LINE 「保存」「提交」、CC 推送 → 人发起，不经 `action` ✔。
- **LINE 的 source / trigger（F6）**：改后 upload 与 line 行为完全相同，push 判定上不再有影响；但 trigger 记错会让提议、档位统计、CC 解释里写成「网页上传」。
  建议**顺带修正**：识别落票时按原件幂等键前缀 `line:` 认出 LINE（`ocr/execution/workflow.py` 传 `source`，`prepare_history_batch` 已接受 `cowork_line`，契约 `express_rules/contracts/history.py:23` 已列入），
  这样 `sweep` / `pending_api` 的判断与 `completion.py:53` 的 LINE 成功通知都按原设计生效。
  **风险**：`completion.py:53` 那段（LINE 成功后发 `held` 通知事件）从没在线上跑过，修正后会开始建通知记录——需在评估批复时定：**一起修**（我建议，但要连带核实那条通知链路，约多 1 小时）还是**本批只在扫描里按原件键认 LINE、不改 source**（不触发通知链路，影响最小）。见第 12 节 Q3。

### 第 2 件：定时任务「第一个月」的期限

现实现「直到第一次合格回读之前一直照推」，没建主档的账套永远照推（F3/F4）。三个口径：

| 方案 | 怎么算 | 好处 | 问题 |
|---|---|---|---|
| **A 任务建立日起 1 个日历月**（建议） | 这条定时任务 `creation` 起到下个月同一天（曼谷日期，测试租户用 `clock` 模拟日），期内 A 类照推，期后按档位 | 人设好规则那天就是「开始用」，可查、不用新字段；不受单据日期倒填影响；**没建主档的账套也有期限**；与「人专门设好」的授权同源 | 删了任务重建会重新起算一个月（无法防，删任务连进度一起删）；同一家建第二条任务也各算各的 |
| B 第一张自动推的单起 1 个月 | 存第一张自动推的时间 | 任务闲置不耗期限 | 要新存储；拿「推」定「可不可以推」自引用；闲置半年的任务开推时仍算新客户 |
| C 按会计期间（单据所属第一个期间） | 以第一张票的单据日期定首期 | 与月结口径一致 | 单据日期可倒填、补录旧期间的票会一直落在「首期」里照推；没主档无处汇总 |

- 建议 A。期后（以及期内已降过档 / 核不上的公司）**完全服从档位**：L0 → 提议；L1 → A 推；L2 → A 推、B 看 `B_AT_L2`。
- 同时**去掉「基线 ok」那条路**（F3 后半：L0 上有证据就推）：它让 L0 的定时任务在第一个月之后也推，正是界面「只提议」对不上的来源；
  证据达标本来就会把公司升到 L1（同一阈值，只多了 ≥20 张的下限），升了再推。`automation_rules.baseline` 只保留「降过档 / 核不上 → 期内也不推」的判断。
- 期内照推仍过现有的全部闸：C 类停、第 2 条核对、测试站点路径守卫、写的电脑要够新、领单重核、核不上立刻降 L0。
- 实现：`folder_intake.push._judge` 把任务建立日传给 `application.assess(..., task_since=)`，`rules.action` 收一个布尔 `first_month`；push 域不导入 folder_intake（依赖方向不变）。
  `pending_api._continue_one` 对定时任务的票同样带上（它已导入 `folder_push.source_rules`）。跟随公司当年账套的任务按任务本身的建立日。

### 第 3 件：MR.ERP 定时任务

- **现在没接的原因（缺的证据）**：①没有 MR.ERP 版的判类（`classify` 吃的是 Express 载荷与 Express 主档 / 历史，MR.ERP 载荷形状不同）；
  ②没有月度合格回读（Express 有 `readback` 读整月改动；MR.ERP 只有每张写完后的金额核对 `mrerp.push.readback.amount_check`），档位无法升降；
  ③第 2 条核对（重复分流 `assess._prior`、`account_match`、图片单 / 日期可疑）都只接了 Express；④没有「写的电脑够新才自动推」的版本门槛与领单重核。
- 两个收口方案：

| 方案 | 行为 | 评价 |
|---|---|---|
| **M1 同一套期限、无档位 = 永远 L0**（建议） | 任务建立 1 个月内照旧「没有要选的就推」；期后一律只提议，人在待处理点推 | 与 Express 同一句话可说清：「定时任务第一个月自动写，之后看档位；MR.ERP 没有档位所以之后都要人点」；界面 / CC 说法统一。期内仍比 Express 松（不过第 2 条核对），这是现有缺口的收窄而非补齐 |
| M2 MR.ERP 定时任务一律只提议 | 从第一天起就要人点 | 最保守；但 MR.ERP 定时任务等于只剩「自动识别」，与「定时任务保留自动写」的口径不一致 |
| （补齐）同一套判定 | 做 ①–④ | 要做 MR.ERP 判类 + 月度回读，约 2–3 天机器耗时，不在本批 |

- M1 的「提议」：MR.ERP 没有 Express 那种逐项值，票上记 `auto_class=B`、`auto_tier=L0`、原因 `mrerp,tier`，冻结一份只有日期 / 单号 / 对方税号 / 三项金额的提议（`rules.proposal` 对非 Express 载荷本来就只填这几项），
  这样待处理照现有「待推送」列出，人点推送照现有 MR.ERP 推送路。任务页显示同 Express 的「待推送」（`contracts.AUTOMATION_PROPOSAL`）。

### 第 4 件：界面与行为一致

改完后各档位的**实际行为**：

| 档位 | 网页 / LINE | 定时任务 Express | 定时任务 MR.ERP |
|---|---|---|---|
| L0 | 提议，人点 | 任务头 1 个月 A 照推（没降过档时）；之后提议 | 头 1 个月照推；之后提议（M1） |
| L1 | 提议，人点 | A 照推，B 提议 | 无档位 |
| L2 | 提议，人点 | A 照推，B 看 `B_AT_L2`（现为提议） | 无档位 |

现文案的问题：卡片标题「自动推送」+「只提议」对 L0 来说对网页 / LINE 正确、对定时任务第一个月不对；L1「按规则」、L2「整月」读起来像所有入口都会自动写。
**以下是现文案清单与建议改法，等用户看过同意前不动**（改法里的新词按官方简短口径，最终以用户定的为准）：

| # | 位置 | 键 | 现文案 中 / en / th / ja | 建议改法 中 / en / th / ja |
|---|---|---|---|---|
| T1 | CC「本月」卡这一行的标题（`month-ledger.tsx:217`） | `co.ledger.automation` | 自动推送 / Auto push / ส่งอัตโนมัติ / 自動送信 | 定时任务自动推送 / Scheduled task auto push / ส่งอัตโนมัติจากงานตามกำหนดเวลา / 定期タスクの自動送信（「定时任务」四语沿用现有 `cowork.folder.title`） |
| T2 | 同一行右侧档位名（`automationSummary`） | `co.ledger.tier.L0` | 只提议 / Propose only / เสนอเท่านั้น / 提案のみ | 不变（改 T1 后语义正确）；期内另显 T4 |
| T3 | 同上 | `co.ledger.tier.L1` / `L2` | 按规则 / By rules / ตามกฎ / ルールどおり；整月 / Whole month / ทั้งเดือน / 月全体 | 不变（标题限定到定时任务后语义正确） |
| T4 | 同上，新增（不是改已有）：L0 且这家有任务在头一个月内 | `co.ledger.tier.first_month`（新） | — | 首月照推 / First month: pushed / เดือนแรก: ส่งอัตโนมัติ / 初月は送信（新增文案，按规则可不问；放在这里一起给用户看） |
| T5 | CC 模型提示（不是界面文案，模型读的英文说明，`company_tools.py:43`） | — | "L0 propose only, L1 by rules, L2 whole month" | 补一句「只管定时任务；网页上传和 LINE 永远等人点；定时任务头一个月 A 类照推」 |

- 另一种做法（不改 T1）：维持「自动推送」，把 T2 改成「只提议（定时任务首月除外）」——文案变长、不合「只写必需的字」，不建议。
- T4 需要「本月」卡知道这家有没有任务在首月内：`companies/ledger._automation` 多回一个布尔（读这家的任务建立日，一次查询）。若用户觉得 T4 多余，可不加（L0 期内显示「只提议」会有一个月对不上，需用户接受）。

### 另核：公司规则定对方档 → A 类（12-14 Big C 同一根因）

- `push/express/automation.py:630-643`：对方档来源是公司规则（`company_rule` ∈ `RULE_SOURCES`）直接给 A，不看同税号有几个档。规则指错时，A 类在会自动推的路上就会写错。
- 第 1–3 件改完后：网页 / LINE 不再自动写，这条路上**风险消失**（只会出提议，人点前能看到对方档）；**定时任务仍有**——任务头一个月（L0）或公司到了 L1 后，
  同税号多档 + 公司规则指错 = A 类直接写错。
- 与 `pearnly/party-file-choice-f6f9d2` 的衔接：那条分支让对方档的所有来源都经 `choices._decide_party`，同税号几个档时**公司规则、账套记忆一律不用**，
  只认这张票自己的答案（并删旧规则 / 旧记忆、迁移撤回未写的推送记录）。合入后，同税号多档的票在 `choices_view` 就停在「要人选对方档」→ 判成 C → 定时任务也停下，
  这条风险在定时任务上同样关闭；同税号只有一个档时规则只能指向那一个，不会指错。
- 所以：**本任务不改对方档判定**；两条分支合入先后无依赖（文件不交叠，见第 7 节）。若本任务先上而那条后上，中间这段时间定时任务上的风险与现在相同（线上真实租户没有定时任务，F11）。

## 3. 按类通用

- 这一类是「无人值守写账」：网页上传扫描、LINE（同一扫描）、文件夹定时任务（Express / MR.ERP）。全部经 `rules.action` 一处判定（MR.ERP 定时任务改为也经同一处的期限判断）。
- 人发起的写账（复核页、待处理、CC 对话、CC 引导卡、LINE 卡上的「保存」）不在此类，不动。
- ERP 产品没有这套自动推送（只在 Cowork），不涉及。

## 4. 上下游数据

- Express / MR.ERP：只减少无人值守写账，不改载荷、不改写法；CC 桌面版载荷版本不变。
- 档位升降（`companies.automation` 的回读评估）保留：用途变成**只决定定时任务第一个月之后能不能自动推 A 类**；人推的提议仍计入 A / B 样本，所以网页 / LINE 的使用照样能把公司升到 L1（L1 后定时任务 A 类自动推）。
  降档只看自动推被改（现在只剩定时任务的），口径不变。
- 回放脚本 `scripts/da-replay.py:1943-1974` 用 `rules.action` / `baseline` 计分，要随改：upload 不再计自动推，定时任务按任务首月。

## 5. 隔离与权限

- 不涉及新权限；判定都在服务端。扫描仍以上传人身份判，任务仍以任务负责人身份推。

## 6. 入口

- 网页上传、LINE：改为只提议（第 1 件）。
- 文件夹定时任务（CC 桌面版读文件夹）：第 2、3 件。
- CC 对话 / 待处理 / 引导卡：人发起，不变；CC 对「为什么没自动推」按原因码解释，新增码 `human_only`、`first_month_over`（期后）、`mrerp`。
- 手机：「本月」卡同一组件，随第 4 件。

## 7. 共用件与连带回归

- `check-impact.py` 输出（改动文件：rules / sweep / assess / folder_intake.push / automation_rules / native.service / pending_api / i18n.ts）：
  影响 `cowork.express.push`（auto）、`cowork.cc.channel`、`cowork.cc-chat.push`、`cowork.cc.mrerp-setup`、`cowork.execution`、`shared.team.members`（manual）。
  人工项里与本改动真正相关的是：文件夹录入一轮（Express + MR.ERP）、网页上传一张等 15 分钟看只出提议、待处理点推送写进 Express。
- 与在途分支的文件交叠（`git diff origin/main...<分支>` 实测）：
  - 第二车 `pearnly/car2-finish-1215-584713`：交叠 `push/native/service.py`（它改 25 行，不在领单重核那段）→ 后合者变基，冲突小；
  - 同税号多档 `pearnly/party-file-choice-f6f9d2`：交叠 `push/native/service.py`（它新增 `withdraw_several`）、`frontend/assistant/src/i18n.ts`（它改 16 行，不在 `co.ledger` 段）、`tests/test_cowork_da_automation.py`（2 行）→ 同上；
  - 识别 `pearnly/ocr-car3-1215-2f16e8`：交叠 `push/native/service.py`（5 行）。若第 1 件顺带修 LINE source，还会碰 `ocr/execution/workflow.py`——识别分支也改了这个文件（+9 −4），施工时先看是否同一段，同段就等识别分支合入后再做。
  - 建议本分支排在第二车之后合，施工前先变基到当时的 origin/main。

## 8. 存储与成本

- 不新增字段、不新增定时任务（扫描沿用现有 `*/5`）、无外部调用，零成本。T4 若做，「本月」卡多一次读任务建立日的查询（有上限，按公司）。

## 9. 存量数据

- 线上：无档位行、自动推 0 条（F11），**无需迁移补丁**。已判过的票（`auto_checked_at` 已记）与已冻结的提议保持原样，人点推送照常；扫描不回头重判。
- 在途的「无人值守、trigger = upload / line」推送记录：线上 0 条；testcowork 可能有，领单兜底会把它们撤成提议。
- 现存的 Express 定时任务：建立已超过一个月的，部署后立刻转为按档位（L0 → 只提议）。线上真实租户没有任务；testcowork 的测试任务会受影响（测试时需新建任务才能看到首月照推）。
- 档位行、升降历史、月度统计都保留（第 2 件说明了用途）。

## 10. 文案与官方 UI

- 见第 4 件清单 T1–T5。改已有文案（T1；T2/T3 不改）需用户同意后登记 `scripts/i18n/copy-approved.tsv`；新增 T4 走 `check-copy.py`。
- 不改组件，沿用「本月」卡现有行。

## 11. 测试与验收

单元（`tests/test_cowork_da_tiers.py`、`test_cowork_da_automation.py`、`test_cowork_folder_intake.py`、`test_cowork_folder_tasks_mrerp.py` 等）：

1. `rules.action`：upload / line × L0 / L1 / L2 × A / B × 回读新旧 → 全部 propose（`human_only`），C → stop；
2. 扫描 `sweep.one`：L1、L2 公司的网页票与 LINE 票 → 记提议、`application.submit` 一次都没被调用；
3. 领单：冻结 trigger = upload / line 的记录 → 作废转提议，不写；
4. 定时任务 Express：任务建立当月 A → 推；建立满 1 个月后 L0 的 A → 提议（`first_month_over`）；期内降过档 / 核不上 → 提议；期后 L1 的 A → 推；B 照旧；
5. 没建主档的账套：期内推、期后提议（原来永远推）；
6. MR.ERP 定时任务：期内没有要选的 → 推；期后 → 记提议、不推，待处理列「待推送」，人点推送写成；
7. LINE 票（若 Q3 选修 source）：落票 `source = cowork_line`，扫描与待处理按 `line` 判；
8. 「本月」卡：L0 / 首月 / L1 显示对应文案（前端单测 + 截图）；
9. 回放脚本：按新口径跑一遍不报错、数字变化可解释。

闸门：`check-architecture.py`、全闸门 `gate.sh`、候选离线 `cand-local.sh`、受影响 Flows、`code-review`（medium）。
不需要测试机 / 三星：行为改的是服务端判定，单元 + 本机实验栈可覆盖；若主会话要真机看「本月」卡，再排测试机。

## 12. 要主会话 / 用户定的点

| # | 问题 | 我的建议 | 不定的影响 |
|---|---|---|---|
| Q1 | 「第一个月」怎么算 | **A 任务建立日起 1 个日历月**；期后完全服从档位，并去掉「基线 ok」那条 L0 照推的路 | 不能施工第 2 件 |
| Q2 | MR.ERP 定时任务 | **M1** 同一套期限，期后只提议 | 不能施工第 3 件 |
| Q3 | LINE 票 source 记成 manual | **修**（落票按 `line:` 键记 `cowork_line`），连带核实 LINE 成功通知那段从没跑过的代码；或只在扫描里按原件键认 LINE、不动 source | 选修 source 多约 1 小时并多一条要核的链路 |
| Q4 | 文案 T1 改「定时任务自动推送」、新增 T4「首月照推」 | 改 T1；T4 加 | 不改则 L0 期内与 L1 / L2 的说法仍会让人以为网页 / LINE 会自动写 |
| Q5 | 合入顺序 | 排在第二车之后，施工前变基 | — |

## 13. 工作量（机器耗时）

| 步骤 | 内容 | 耗时 |
|---|---|---|
| 1 | `rules.action` + 扫描去推 + 领单兜底 + 单测（第 1 件） | 1 h |
| 2 | 任务首月期限、去基线 ok、MR.ERP 期后提议、`pending_api` 同步、回放脚本（第 2、3 件） | 1.5 h |
| 3 | LINE source（Q3 选修时） | 1 h |
| 4 | 「本月」卡 T1/T4、CC 提示 T5（用户同意文案后） | 0.5 h |
| 5 | 架构检查、全闸门、候选离线、Flows、code-review、合入小表 | 约 2 h（大半是机器跑） |

合计约 5–6 小时；文案部分等用户回复，可与 1–3 并行。

## 14. 主会话批复（12-15）与施工结果

- Q1 定 A：任务建立日（`Cowork Folder Intake Rule.creation`）起 1 个日历月（`rules.first_month`，下个月没有这一天取月底；曼谷日期，测试租户按 `clock.today` 模拟日）；期满完全按档位，去掉「基线 ok」照推。
- Q2 定 M1：MR.ERP 定时任务同一套期限，期满只提议（`folder_intake.push._mrerp_window`：票上记 B / L0 / `mrerp,first_month_over`，冻结日期 / 单号 / 对方税号 / 合计的提议，去向抄到票上，待处理列「待推送」）。
- Q3：**不改** `workflow.py` 的 source（改了会让 `completion.py` 那段从没跑过的 LINE 成功通知开始建消息，属另一类行为变化）；网页与 LINE 同是只提议，扫描不必区分。已记进共享「已知问题与结论.md」，另列后续项。
- Q4：T1 / T4 由主会话拿给用户看，**答复前文案不动**；T5（模型提示）已改，并核对「there is no tool or setting to change it」仍成立：档位只在回读处理完（`on_readback`）与写入核不上（`on_mismatch`）两条钩子路径上写，`Cowork Company Automation` 原生读写由 `companies.access.deny / deny_query` 全拒，没有改档位的接口或工具。
- Q5：排在第二车之后合，合入前变基。

### 上线当天哪些存量任务会从「照推」变成「只提议」（名单口径）

部署后第一次跑定时任务起，按下面口径（只读，部署当天 `D` 为曼谷日期）查出的任务，其 Express A 类在 L0 公司（及所有 MR.ERP）从照推变成只提议：

```sql
SELECT r.name, r.title, r.workspace, r.connection, c.adapter, r.company, r.account_set_key, r.creation
FROM `tabCowork Folder Intake Rule` r JOIN `tabCowork ERP Connection` c ON c.name = r.connection
WHERE r.enabled = 1 AND r.creation < DATE_SUB(%(D)s, INTERVAL 1 MONTH)
ORDER BY r.creation LIMIT 500;
```

- Express 任务：其中公司档位是 L1 / L2 的（`Cowork Company Automation.tier`，线上目前没有行）A 类照旧推；其余（L0、没建主档）改只提议。
- MR.ERP 任务：名单里的全部改只提议。
- 建立不到一个月的任务，到各自「建立日 + 1 个月」那天起改只提议。
- 线上真实租户目前没有任务；测试站 9 条启用的（主会话 12-15 数）按此口径部署前再查一次。

### 改动（按判定共用一处）

| 文件 | 改了什么 |
|---|---|
| `push/automation/rules.py` | `action`：upload / line 一律 `(propose, human_only)`；定时任务 L0 的 A 类只在 `first_month` 且基线 new / ok 时推，期满 `first_month_over`；新增 `plus_month` / `first_month` |
| `push/application/assess.py`、`service.assess` | 多收 `task_since`，按今天（`clock.today`）算 `first_month` 交给 `rules.action` |
| `push/automation/sweep.py` | 删掉 `_push` / `push_key` / `has_writer`：只判、记提议；万一判出 push 也只当提议（`human_only`） |
| `push/native/service.py` | 领单：冻结 trigger 是 upload / line 的自动推一律撤成提议（`_automation_human_only`，先于指纹重核） |
| `folder_intake/push.py` | `_judge` 传任务建立日；MR.ERP 走 `_mrerp_window`；`task_started` 给待处理用；`source_rules` 多取 `creation` |
| `assistant/pending_api.py` | 接着判定时任务的票带 `task_since` |
| `companies/automation_rules.py` | 基线只在头一个月里用（文档） |
| `assistant/company_tools.py` | T5 模型提示 |
| `scripts/da-replay.py` | 回放按新口径（任务首月按这家第一张单的录入日） |
| `hooks.py` | cron 注释 |

剩余风险：测试租户用模拟日子（`pearnly_da_today`）时，头一个月按任务的真实建立日与模拟的今天比——压缩时间试点要在模拟日子设好之后新建任务、且模拟日子落在建立日起一个月内，才看得到首月照推（只影响测试站试点）。领单兜底只在首次领单时核，部署前已在写、之后重发给原电脑的那一条照写完（中途撤回写到一半的不安全；线上 0 条）。
没建公司主档的账套写入核不上时降不了档（没有档位行），头一个月里仍照推到期满——比原先「永远照推」收窄到一个月。
领单撤回网页 / LINE 自动推时推送记录原因沿用 `push.automation_changed`（「写入前规则已变，自动推送已撤回」），票上原因码记 `human_only`；线上这种在途记录 0 条，不另加词条。

## 15. 合入前真实环境点验步骤（测试机 1，testcowork，约 40 分钟；主会话通知轮到时做）

前提：测试机 1 由主会话交接；testcowork 切到测试环境挂本分支（变基后的头），前端带新构建；所有写账只落 `C:\PearnlyExpress\` 下 70EXP\TEST 测试账套。
定时任务在测试环境默认暂停，下面一律手动触发（bench execute），不等真实时间。各步把截图 / 回读输出存 `~/pearnly-devtools/auto-push-1215/testpc/`。

| # | 步骤 | 命令 / 做法 | 期望 | 读回 |
|---|---|---|---|---|
| 0 | 挂分支 | 本机 `frontend/assistant` `npm run build`；`PEARNLY_TESTENV_SRC=<工作树> PEARNLY_TESTENV_LOCAL_SPA=1 bash scripts/testenv.sh live cowork`（栈没起先由主会话 `lab-start cowork`） | 源码与前端是新版 | 外部取 testcowork 的 `/assets/pearnly_core/assistant/index.html` 引用的 js 文件名 = 本机构建产物名；`bench execute` 读 `rules.HUMAN_ONLY` 存在 |
| 1 | 查现成任务 | 只读：`Cowork Folder Intake Rule` 启用的、`creation`、`connection` adapter、`account_set_key`、`company` | 找一条建立满一个月的 Express 任务（期望测试站 9 条里有） | 记名单 |
| 2 | 「本月」卡显示 | CC 网页（e2ecowork）打开该公司「本月」卡 | 标题「定时任务自动推送」；L0 且无首月任务时「只提议」 | 截图 |
| 3 | 满一个月的任务 → 只提议 | 在 1 的任务（推往 70EXP\TEST）文件夹放一张 A 类电子 PDF（测试机 CC 读入，或任务「立即运行」）；识别完 `bench execute pearnly_cowork.folder_intake.schedule.tick` | 票停在「待推送」（`automation:proposal`，原因码含 `first_month_over`），**没有推送记录** | `Cowork OCR History` 的 `auto_class / auto_reasons / auto_proposal / last_push_record`；`Cowork Push Record` 该票 0 条；Express 70EXP\TEST 无新单 |
| 4 | 头一个月内的任务 → 照推 | 同一账套新建一条任务（今天建立 = 首月内），放同类 A 类 PDF，同样 tick | 照推、写进 70EXP\TEST | 推送记录 success、CC 读回单号；「本月」卡此时显示「首月照推」（截图）。测完停用 / 删除这条测试任务并回读 |
| 5 | 网页上传、公司临时 L1 → 只提议 | 测试副本里 `bench execute` 调 `companies.automation._set(<公司>, "L1", "readback")` 并提交（读回档位行 L1）；网页上传一张 A 类电子 PDF 推往 70EXP\TEST，不点推送；识别完 `bench execute pearnly_cowork.push.automation.sweep.run --kwargs '{"now": "<上传时刻+16 分钟>"}'` | 判 A、`auto_reasons` 含 `human_only`、冻结提议、**不推**；待处理 / 「本月」卡列「待推送」 | 票上判定字段；推送记录 0 条；Express 无新单 |
| 6 | 收尾 | 删 5 建的 `Cowork Company Automation` 行（`frappe.db.delete` 按 company）并提交；删 4 的测试任务；`da-clock status` 确认没设模拟日子 | 档位行 0 条 | 回读查询输出存档 |

- 做不了的项记「没测到（原因）」，列入「上线前必须补」。LINE 入口与网页走同一扫描、同一判定（LINE 票 source 记 manual，见第 14 节），本轮不单独测 LINE；若主会话要求，补一张 LINE 测试官方号的票，期望同第 5 步。
- 不碰真实客户账套（S 盘）与真实 LINE 绑定；测完由主会话决定 `lab-stop`。

### 15.1 点验结果（2026-12-15 15:1x–15:2x，测试机 1 WSL 测试栈，testcowork）

被测：本分支 d699e1f33（源码挂载）+ 本机构建的 CC 前端（`LOCAL_SPA=1`），底座生产镜像 b27e0159（= 发布标记 release-20261212-1649）；没带 REFRESH，沿用上一个窗口导入的副本。没碰测试机 1 桌面、键鼠与 CC 进程。

| # | 结果 | 证据 |
|---|---|---|
| 0 | 通过 | 外部取 testcowork `/assistant` 引用 `index.CmNyOF0Z.js` = 本机构建产物；测试栈里 `rules.HUMAN_ONLY` 存在 |
| 1 | 通过 | 副本启用的定时任务 9 条，全部 10-13 建立（满一个月）、推往三份演示账套，没有推往 70EXP\TEST 的；另有 1 条停用的测试任务 |
| 2 | 通过（L0）/ 首月改用服务端读回 | 网页「本月」卡标题「定时任务自动推送」、L0 显示「只提议」（截图 `~/pearnly-devtools/auto-push-1215/testpc/step2-本月卡-L0只提议.jpg`）。「首月照推」：副本里没有覆盖当月账套的首月任务，改为在测试栈直接调 `ledger._automation` 读回——今天建立且启用 → `first_month: true`；10-13 建立或停用 → `false`（两家公司各一遍）。页面上「首月照推」字样没截到图（单测与产物文案覆盖） |
| 3 | 通过 | 借副本里一张没推过的票（70EXP\TEST），任务建立日 10-01：`rules.action` 原始结论 `('propose', 'first_month_over')`，票上记 A / L0 / `first_month_over`、冻结提议（trigger task），推送记录 0 |
| 4 | 判定通过 / 实写没测到 | 同一张票，任务今天建立：`rules.action` → `('push', '')`；随后被测试站既有保护「自动推只写 `C:\PearnlyExpress\` 下账套」降成提议（`test_path`，不是本分支的改动）。改用 `C:\PearnlyExpress\` 下账套判定时，遇到导入后的「目录凭据无效」（测试环境设置，要在网页刷新重选），所以**真实写进 Express 没测到** |
| 5 | 通过 | 公司临时 L1（读回档位行 L1），网页上传扫描 `sweep.one` → `propose`，票上 A / L1 / `human_only`、冻结提议 trigger upload，推送记录 0 |
| 6 | 通过 | 临时档位行删除，读回 0 行；借用票的判定字段还原（读回空）；临时改过建立日的任务已还原（读回 10-13）；模拟日子未设；`lab-stop` 后 1.1.1.1 解析回生产、直连生产 ping 200、线上调度 resumed + enabled |

做法说明：副本里现成的票全判 C（`book_many` / `image` 等），走不到本分支改的分支，所以第 3–5 步在测试栈进程内只把**类别**固定为 A，其余（任务建立日、首月、档位、基线、判定记录、提议冻结、扫描、推送记录）全走真实代码与真实库；只调判定这一步，不往下推。

**上线前必须补**：定时任务首月 A 类真实写进 Express 并 CC 读回（第 4 步实写）——需要一张真 A 类票（电子 PDF、单一账套、对方有 Express 历史）推往 `C:\PearnlyExpress\` 下测试账套，且先在网页刷新重选目录凭据。
