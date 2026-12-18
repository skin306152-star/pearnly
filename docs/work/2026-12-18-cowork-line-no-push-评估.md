# 需求影响评估：Cowork LINE 一次超过 5 条不再推送（「还有 N 张」+【继续】）

分支 `pearnly/cowork-line-no-push-1218`，基线 origin/main `c5e79c63f`。

## 0. 需求原文与理解

- 原话（用户 12-18）：「line那边做新的东西时注意要求按不产生额度做，就是尽量做成触发式，这样line会不算额度，如果做成主动式，就会触发额度计算」。
  只读定因查出 Cowork LINE 有三种情形会主动推送；用户定第一种进这批，另两种下一批先评估。
- 理解：Cowork `line/ask.py` 一次要回的消息超过 5 条时（一个 PDF 识别出 6 张以上票、出 6 张以上卡；「仅识别」一次出 6 张以上卡），
  第 6 条起走 push 计费。改成同 ERP：一次回复放到上限前停，末尾「还有 N 张」+【继续】，用户点【继续】用那次的回复令牌接着出，全程 reply。
- 不在范围：令牌过期 / 已用后退成 push、科目表读完叫醒一律 push、ERP 收款取凭证图超时退成 push（第 14 节只写下一批底稿，不改）；
  识别出错 / 解绑时 `intake._messages` 兜底直接 `cards.previews` 的路径（异常兜底，保持「卡不能丢」，超 5 张仍走共用层拆分，见 §3）。

## 1. 现有同类与复用：三份「超 5 条」的关系

| 位置 | 做什么 | 性质 |
|---|---|---|
| Cowork `line/ask.py:123-128` `send` | 前 5 条 reply_or_push，其余每 5 条 `line.push` | 产品里拆推（要去掉的那份） |
| ERP `integrations/line_out.py:85-99` `reply_or_push` / `push` | 重带题后超过 5 条的，余下每 5 条 `line.push` | 产品里拆推（与上面同一段代码的另一份） |
| 共用 `pearnly_core/line.py:340-362` `flush` | webhook 的 `line.batch` 攒着的消息每 5 条一次请求，第一次用令牌、其余 push | 传输层拆分（LINE 单次最多 5 个消息对象的硬限制） |
| ERP `line_questions.py:311-340` `BATCH` / `_more` / `more` + `line_items.answer` 的 `v=more` | 排着的卡放到第 4 条就停，第 5 条「还有 N 张」+【继续】 | **翻页**（不推送的做法，只 ERP 有） |

前三份是同一件事（超 5 条拆成几次请求、第二次起 push）写了三遍；第四份是避免它的翻页。DMS 没有超 5 条的拆分，也没有「一次出一批卡」的场景（扫证、订车每次一张卡），不接翻页。

结论：
1. **翻页提到共用层**：新建 `pearnly_core/line_ui/more.py`（文件头写明「多产品共用」，同 `line_ui` 其余几件）：
   `full(messages, unit)` 判这次还能不能再起一张（给「还有 N 张」留一条）、`message(count, data)` 出「还有 N 张」+【继续】那条。
   ERP `line_questions._drive / _more` 改调它（行为不变：ERP 每张 1 条，`unit=1` 即原来的「第 4 条就停」）；Cowork 调同一份。
   【继续】点回来的接法（postback 前缀、会话里排队的票）各产品自己的，只是 3 行分派，不抽。
2. **拆推只留一份**：把「超 5 条分几次请求」收进共用 `line.py`（`reply_or_push` / `push` 不在 batch 里时也按 5 条分请求，与 `flush` 同一个内部函数），
   删掉 Cowork `ask.send` 和 ERP `line_out` 里各自那段循环。行为不变：仍是最后的兜底；正常路径因翻页已不会超过 5 条。
   这样仓库里「超 5 条」只在传输层一处，产品不再各写一份。

## 2. Frappe 原生能力

不涉及：LINE Messaging API 的消息与快捷回复，与 Frappe Desk 无关。会话用现有 `line_session`（30 分钟）。

## 3. 按类通用

- 同类 = 「LINE 一次回复要出多张卡」：ERP 识别后出卡（已有翻页，改为调共用件）、Cowork 推往 ERP 出卡（本次接）、Cowork「仅识别」出卡（本次接：
  也走同一个排队，排进 `tickets` 队列标 `plain`，不问题直接出卡，跟推往 ERP 的票一样一页一页出）。
- 不覆盖：Cowork `intake._messages` 的异常 / 已解绑兜底（`cards.previews` 直接出，判定都出错了不再动会话；超 5 张由共用层拆分兜底推送，属罕见故障路径）；
  ERP `line_out.reply` 的已满 5 条不重带题（原样）。DMS 无同类。

## 4. 上下游数据

- 只改 LINE 发消息的分页，不改票、卡、推送 Express / MR.ERP 的任何数据。卡上「保存 / 编辑 / 取消」不变。
- Express / CC 桌面版：不涉及（不碰载荷）。
- 共用件：`pearnly_core/line.py`（三产品发送出口）与新 `line_ui/more.py`，DMS 经 `line.py` 也受影响（只是非 batch 路径超 5 条时分请求，DMS 目前不会超 5 条）。

## 5. 隔离与权限

- 排队的票存在本人 LINE 会话（键 `tickets`，与现在相同），【继续】只放这个人会话里的票；会话 30 分钟过期后点【继续】回「此选项已失效」（同 ERP `more`）。
- 【继续】走现有 `_usable`（绑定、开了 LINE、有录入权限）后才处理，同其它出卡前按钮。

## 6. 入口：LINE 各路径怎么走（每条消息走 reply 的表）

| 场景 | 现在 | 改后 |
|---|---|---|
| 识别完（`intake.announce`，后台，上传时的令牌） 6+ 张无题票 | 前 5 条 reply，第 6 条起 push | 第 1 页 ≤5 条（卡 + 「还有 N 张」【继续】）全用这个令牌 reply；后面等用户点 |
| 点【继续】（webhook，`line.batch`） | 无此按钮 | 下一页 ≤5 条，用这次点击的令牌 reply；还有就再带【继续】 |
| 答完题放出排队的卡（`ask.step` / `ask.text`） | 超 5 条部分 push（webhook 里由 `flush` push） | 同上翻页，全 reply |
| 「仅识别」一次 6+ 张 | `cards.previews` 一次全出，第 6 张起 push | 进队列翻页，全 reply |
| 科目表读完叫醒（`read_done`） | 无令牌，整批 push | **不改**（第二种情形，§14）；只是那批也最多 5 条（带【继续】），点了之后都是 reply |

与「识别后先问题、问完才出卡」的配合（LINE 快捷回复只挂最后一条）：
- 排队的票逐张开始，遇到有题的那张就停在题上（现状），**这一页最后一条就是那道题、不加【继续】**；后面的票照旧排着，答完这张后接着出（那次答题的回复里继续翻页）。
- 只有「当前没有在问的题、队列里还有票、这页放不下」时才加【继续】，它是最后一条。
- 有题在等答时点了旧的【继续】：回「此选项已失效」并重带当前这道题（按钮在最后一条），不出卡。
- 每页给下一张预留：Cowork 一张票最多出 2 条（写不进又没得选时先一句原因 + 卡），所以起一张前要求「已有条数 + 2 + 1（留给【继续】）≤ 5」，保证整页不超 5 条。
  一页通常 3 张卡（+【继续】= 4 条）；ERP 每张 1 条，保持原来一页 4 张。
- 连点：【继续】数据带剩余张数 `n`（`a=cowork_item&v=more&n=N`，同 ERP），每页不同，共用层「3 秒内同一数据不回」不会误伤下一页；同一页连点两下第二下被丢、不重复出卡。
  另外第一下处理时已把这页的票从队列取走，即使第二下进来也只会出下一页或回已失效，不会重复出同一张。

## 7. 共用件与连带回归

- 改到：`pearnly_core/line.py`（发送）、新增 `pearnly_core/line_ui/more.py`、ERP `line_questions.py` / `line_out.py`、Cowork `line/ask.py` / `line/intake.py` / `line/items.py`（is_step 已认 `a=cowork_item`，不用改）。
- 合入前跑 `check-impact.py` 出影响清单，逐入口实测记结果；`more.py` 新调用方补进 `scripts/impact/shared-parts.toml`。
- 改了 `pearnly_core` → 候选离线检查（`cand-local.sh`）。

## 8. 存储与成本

- 降成本：6 张以上的批次不再产生 push 计费。会话多存排队票名（每张几十字节，30 分钟过期）。无新增外部调用、无固定月费。

## 9. 删除、作废、追溯

不涉及：不改票与卡的作废 / 删除；会话过期排着的票不出卡，票照常在网页列表里（现有口径）。

## 10. 文案与官方 UI

- 「还有 {0} 张」：ERP 现有词条 `erp.line.queue.more`（四语齐）。共用件 `line_ui/more.py` 渲染它，按 ADR-009「谁渲染落谁的术语表」，
  这一行从 ERP 术语表**搬到** `pearnly_core` 术语表（键改为 `line.queue.more`，四语原文一字不改）；ERP 不再自己留一份。
- 「继续」：现有 `Continue`（继续 / ดำเนินการต่อ / 続ける），共用层术语表补同一行（原文不改）。
- 不改已有文案，不新增文案。按钮标签 ≤20 字（LINE 限制）。

## 11. 测试与验收

离线（`tests/` 与 ERP 现有 `test_line_intake`）：
- Cowork：7 张无题票识别完 → 所有发送都经 reply、**没有任何 push 调用**；第 1 页 ≤5 条、末条是【继续】且 `n=剩余`；点【继续】接着出、直到出完，最后一页不带【继续】。
- Cowork：第 2 张有题 → 这页最后一条是题的按钮、没有【继续】；答完后接着翻页出剩下的。
- Cowork：有题在等答时点旧【继续】→ 已失效 + 重带题；会话过期点【继续】→ 已失效、不出卡。
- Cowork：「仅识别」7 张 → 同样翻页、无 push。
- 一张票出 2 条（hold + 卡）时整页仍 ≤5。
- ERP 原有翻页用例照过（改调共用件后行为不变）；共用层：非 batch 的 `reply_or_push` 超 5 条分请求（第一次 reply，其余 push），与原 `ask.send` / `line_out` 一致。
- 流程一条（本机实验栈，Cowork LINE 模拟 webhook：发 7 张票的识别结果 → 翻页到出完，读回 LINE 镜像只有 reply）。
- 真机：三星发一个 6 张以上的 PDF，写成步骤文件给主会话排。

## 12. 要问主会话 / 用户的点

| # | 问题 | 我的建议 | 不定的影响 |
| --- | --- | --- | --- |
| 1 | ERP 词条 `erp.line.queue.more` 搬到共用层术语表（键改 `line.queue.more`、原文不变）可否 | 搬（ADR-009：共用件渲染的文案落共用层；不搬就得 ERP、Cowork 各传自己的文案，等于两份） | 不搬则 Cowork 另加一行同文案词条 |
| 2 | 「拆推只留一份」收进 `line.py` 同时删 ERP `line_out` 的循环——动 ERP 发送出口，可否进这批 | 进（行为不变，只是代码搬到共用层一处） | 不进则仓库仍有 ERP、共用层两份 |
| 3 | Cowork 一页 3 张（为「原因 + 卡」两条预留），ERP 仍 4 张 | 接受（保证不超 5 条；ERP 每张固定 1 条不受影响） | 若要 Cowork 也 4 张，需起票前先试算，牵动判定副作用，不建议 |

## 13. 工作量与排期

1. 共用件 `line_ui/more.py` + `line.py` 拆分收一处，ERP 改调（约 40 分钟，含 ERP 用例）。
2. Cowork `ask.py` 翻页 + 【继续】接法 + 「仅识别」进队列 + 离线用例（约 1.5 小时）。
3. 术语表搬行、check-copy / 架构 / 产品地图 / 影响清单（约 30 分钟）。
4. 全闸门 + 候选离线（机器约 40 分钟）+ 流程一条（实验栈约 30 分钟）+ code-review。

## 14. 下一批底稿：另两种情形（这次不改）

### 14.1 回复令牌已过期 / 已被用掉 → 退成 push

- 发生条件：
  - 识别慢于令牌有效期（LINE 回复令牌约 1 分钟内有效；`intake.announce` 用上传那次的令牌，多页 PDF、排队识别常超时）；
  - (b) 情形：没走菜单直接发了几个文件、点菜单后 `flow._receive_held` 逐张受理，几张共用最后那次点击的同一个令牌，第二张起 `announce` 必定 push；
  - 同一个令牌在 webhook 里已经回过话（如受理时回了「已收到」），后台再用就被拒。
  - 共用层 `line.reply_or_push`（`line.py:457-490`）被拒 / 不确定都转 push。
- 改成触发式的可选做法：
  - A. **识别完不主动发，等用户下一次动作时补发**：识别完把要发的消息记成「欠条」（共用 `line_ui/receipt` 已有欠条机制，ERP 收款「等结果」就是），
    受理时回「识别中」+ 快捷按钮【查看结果】（Cowork 保存已有 `save.RESULT_ACTION` 同类），用户点了用那次令牌出卡。代价：用户多点一下。
  - B. 令牌还有效时才回，过期就只记欠条、不推；用户下次发任何消息 / 点菜单时在回复最前面补上（同 ERP 收款 `_told_first`）。代价：结果可能晚到，用户不点就看不到。
  - C. (b) 情形：留着的几张合成一批受理、只 announce 一次（一个令牌一次回复，配合翻页），不再每张各用一次同一个令牌。
- 要动哪里：Cowork `line/intake.py`（`_remember` / `announce` / `_say`）、`line/flow.py` `_receive_held`、共用 `line_ui/receipt.py`（欠条）、`line.py` `reply_or_push` 增加「不许推送」的选项。
- 对交互的影响：A/B 都把「识别完自动弹卡」变成「点一下才出卡」或「下次动作时补出」，是交互变化，要用户定；C 不改交互。

### 14.2 科目表读完被叫醒（`ask.read_done`）一律 push

- 发生条件：判定时这本账套的科目表 / 主档还在由 CC 桌面版读，`_park` 挂在读完事件上；读完由后台叫醒 `read_done`，此时没有任何回复令牌，整批 push（ERP 的 `line_questions.read_done` 同理）。
- 可选做法：
  - A. 读完不推，`_park` 时回的「正在读取…」那条带快捷按钮【继续】（数据带票名），用户点了再接着问 / 出卡（读完前点：回「仍在读取」+ 同一按钮）。
  - B. 读完只把票放回队列最前（现有 `_release`），等用户下一次在 LINE 里有动作时接着（现有 `READ_FALLBACK` 的路子扩成全部走这条）。
- 要动哪里：Cowork `line/ask.py` `_park` / `read_done`、ERP `line_questions.py` `_park` / `read_done`；共用 `line_ui/receipt.watch` 的 resume 改成只记状态不发。
- 对交互的影响：读完不再自动弹出下一题 / 卡，要用户点一下【继续】；读科目表一般十几秒到一分钟，A 的体验接近现状。

### 14.3 ERP 收款取凭证图超过令牌有效期 → 退成 push（同一类）

- 发生条件：`line_collection.py:955-975` 收到凭证图后下载原件、存凭证（外部动作）耗时，回复用的是这张图那次的令牌；超时或被拒就 `line_out.reply_or_push` 推送；
  `_send`（`line_collection.py:140-154`）在后台任务里攒到最后用令牌发，过期也推。
- 可选做法：同 14.1 的 A/B——先用令牌立刻回「已收到凭证」+【查看结果】（共用 `line_ui/receipt` 的等结果兜底已有这套），结果做完记欠条不推；
  或取图前先回一句再做（令牌只用一次，所以结果仍需欠条）。
- 要动哪里：ERP `integrations/line_collection.py`（`voucher` 那段、`_send`）、共用 `line_ui/receipt.py`。
- 对交互的影响：凭证结果要点【查看结果】才看到（与收款写入结果现有「录入中 → 查看结果」一致，用户 11-22 已认可那套）。

## 15. 主会话审定（12-18）与施工结果

- ① 词条搬共用层：`{0} more documents`（键 `line.queue.more`，四语原文不改）与 `Continue` 进 `pearnly_core` 术语表，ERP 旧键 `erp.line.queue.more` 连同翻译包行一起删，无孤儿；check-copy：新增 2 · 改动 0 · 删除 1 · 拦截 0。
- ② 拆推收进 `line.py` 一处（`_in_chunks`，`flush` 同口径），ERP `line_out`、Cowork `ask.send` 的循环删掉；定义处注明这处兜底仍是推送、后两种情形做完时一并去掉。
- ③ 不写死张数：共用 `line_ui.more.fill` 按每张这次真实出的条数装，给「还有 N 张」留一条，装到放不下为止；装不下的那一张的消息整张留到下一页最前面（ERP 会话 `intake_carry`、Cowork 会话 `tickets.carry`）。都只有 1 条的票一页 4 张（ERP 现状不变）。
  §6 表里「Cowork 一页 3 张」「每张按 2 条预留」作废，以本节为准。

## 16. 真机记录（12-18）

真机窗口 device-a2；testcowork / testerp 实验栈（测试机 1）`live` 到 d60a93ff5；三星 SM-A146P；样票 NP-6912-1801…1807（7 页 PDF）、NP-6912-1901…1912（12 页 PDF）。两站 `line.usage()` 在 live 后从空开始，全程结束 Cowork reply_ok 21、ERP reply_ok 10，push_ok 都没有出现。【继续】是快捷回复，LINE 客户端点一次即收起、新消息到达后旧的不再显示，所以「3 秒内连点【继续】」「题停着时点旧【继续】」「30 分钟后点旧【继续】」三步真机造不出，由单测覆盖。

真机记录 | cowork.line.postback.precheck | 2026-12-18 | d60a93ff5 | 三星 SM-A146P · Cowork-test | 通过 | 识别后导出 · 进项：7 页 → 4 张卡 +「还有 3 张」【继续】→ 继续出 1805–1807、无【继续】；12 页 → 4 + 还有 8 → 4 + 还有 4 → 4、无【继续】、每张只出一次。本地 Express · 69EXP NLT 测试套：7 页时 1801 停在新物料题（题在最后、按钮可点、无【继续】），答完记费用 → 科目 → 服务税口径 → 付款方式先出 1801 卡，1802 接着停在它自己的题上。连点 / 旧【继续】三步真机造不出（快捷回复点一次即收起）
真机记录 | cowork.line.postback.cowork_save | 2026-12-18 | d60a93ff5 | 三星 SM-A146P · Cowork-test | 没测到：本次只到出卡，没点「保存」（同时段办公室 Express 服务器断开，不写账） | —
真机记录 | cowork.line.postback.cowork_cancel | 2026-12-18 | d60a93ff5 | 三星 SM-A146P · Cowork-test | 没测到：本次没点卡上「取消」 | —
真机记录 | erp.line.postback.erp_item | 2026-12-18 | d60a93ff5 | 三星 SM-A146P · ERP-TEST | 通过 | 采购录入 · 上传识别 · NLT · 按票面识别 · 未付，发 12 页 PDF：1901 停在新物料题（全部只记账 / 全部新建并入库 / 逐项选择 / 取消，题在最后、无【继续】）；答「全部只记账」后接着出科目题
真机记录 | erp.line.postback.precheck | 2026-12-18 | d60a93ff5 | 三星 SM-A146P · ERP-TEST | 通过 | 同上一行：科目 → 服务税口径答完先出 1901 卡，1902 接着停在它自己的新物料题上（题在最后、无【继续】）。ERP 纯翻页（4 张 +「还有 N 张」）没走到：样票每张都有题
真机记录 | erp.line.postback.erp_save | 2026-12-18 | d60a93ff5 | 三星 SM-A146P · ERP-TEST | 没测到：本次只到出卡，没点「保存」 | —
真机记录 | erp.line.postback.erp_cancel | 2026-12-18 | d60a93ff5 | 三星 SM-A146P · ERP-TEST | 没测到：本次没点卡上「取消」 | —
真机记录 | erp.line.menu.manual | 2026-12-18 | d60a93ff5 | 三星 SM-A146P · ERP-TEST | 没测到：本次没走「使用手册」菜单 | —
真机记录 | dms.line.menu.manual | 2026-12-18 | d60a93ff5 | 三星 SM-A146P | 没测到：本次没起 DMS 实验栈 | —
真机记录 | dms.line.stock-report | 2026-12-18 | d60a93ff5 | 三星 SM-A146P | 没测到：本次没起 DMS 实验栈 | —
