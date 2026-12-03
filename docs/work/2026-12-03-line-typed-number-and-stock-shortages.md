# LINE 列着序号时打数字选中 + 库存不足带物料与仓明细 + 排队卡分批放（主线总表第 14 条 #8、#4，已知缺陷「排队超 5 张多 1 次 push」，窗口 6）

评估：`docs/work/2026-12-03-small-fixes-14-评估.md`（主会话 12-03 审定）。分支 `pearnly/small-line-pick-number`。

## #8 打数字按序号选

- 现象（12-03 线上真机，`handoff-1203/部署后线上验证-结果.md` ①）：ERP LINE 选公司时打「5」不是选第 5 项，被当关键字搜、回另一份「找到 9 个」；点快捷按钮正常。11-24 验收也记过同样现象（选供应商）。
- 根因：`line_flow.search` 只认整串编码与名称关键字，不认序号。同类：收款各步（`line_collection.text`）、识别后物料 / 仓库找到的结果（`line_items.search`）、Cowork 选账套（`line/flow.search`）、Cowork 按行追问找到的存货与选仓（`line/items`、`line/ask.text`）。
- 修法：共用层 `pearnly_core.line_ui.labels.typed_number`（1..N；全角、泰文数字、末尾带「.」也认；只认一两位数，13 位税号、长编码照旧按编码找）。各处在「这一步列着序号」时先认序号，等于点那个按钮，走按钮同一条路径与校验。DMS 候选认领不在本次（DMS 只修实际问题，未见报告）。
- 测试：`tests/test_line_choice_labels.py`（`TypedNumber`：纯函数 + 各入口都接了的源码检查）、`test_line_intake.Flow.test_a_typed_number_picks_that_numbered_choice`、`test_erp_collection_line.Steps.test_a_typed_number_picks_that_numbered_choice`、`test_cowork_line_ask.test_a_typed_number_picks_the_numbered_item_or_warehouse`。

## #4 库存不足明细

- 现象（12-02 真机补测、12-03 线上验证 ②）：LINE / CC / 待处理只说「Express 库存不足」，单据页弹窗才在前端解析出明细；前端按 `\S+` 解析，品名带空格的新物料被截成最后一段（线上显示「1202C」，实为「ของใหม่ขายทดสอบ 1202C」）。Cowork 各处都没有明细。
- 修法：共用层 `express_rules.push.common.shortages_in_text` 一处解析（按「, 」分段，品名整段保留）；ERP `pending.reason_label` / `stock_shortages` 与单据页弹窗（服务端给 `reason_text`，前端已优先用它）同一份；Cowork `export_facts.reason_text`（LINE、CC、待处理、结果表格共用）与网页 `p.intake_push_reason` 同样逐件列出。
- 文案：Cowork 新增 `intake.error.stockShort`，四语照搬 ERP 已有的 `express.reason.stockShort`（同一句）。
- 测试：`test_erp_express_direct`（reason_label 逐件、品名带空格）、`test_cowork_reason_language.test_stock_shortages_list_each_item_and_warehouse`。

## 排队卡分批放（已知缺陷，主会话 12-03 定做法）

- 现象（11-30 副本真机）：答题期间排了 ≥ 6 张，答完一次放出超过 5 张卡，只有答题那次的回复令牌，多出 1 次收费推送。
- 修法：`line_questions._drive` 放到第 4 条就停，第 5 条是「还有 N 张」+【继续】（沿用 `a=erp_item`，`v=more`，不加新入口），点了用那次的回复令牌放下一批；放完后旧的【继续】回「此选项已失效」。
- 文案：新增 `erp.line.queue.more`「还有 {0} 张」（四语）；按钮沿用已有「继续」。
- 测试：`test_line_intake.LineItems.test_more_queued_cards_than_one_reply_holds_are_released_in_batches`。

## 拼车 E9 后补（12-03）

- 现象：一次发 5 张，第一张的新物料题在问时，后面 4 张每张回「排队中」+ 整段重发那道题，同一道题连出 5 遍；答完后同一批里同一件物料仍会再问。
- 修法：① 排队回复只回「排队中」，在问那道题的按钮挂在这一句上（按钮照样认那一题），不再整段重发；② 同一批里答过的物料按「同对方同品名」记在会话 ``batch_items``（同已有的 ``batch_warehouse``），排着的票轮到时照答案定下、不再问（`line_items.adopt`）——「问一次记住」。
- 测试：`test_the_same_item_answered_once_in_a_batch_is_not_asked_again`，排队相关三条改成新形状。
- 02（LI-231194）没接着出：见下一节。

## 拼车 E9：第 2 张丢单（LI-231194，12-03 晚）

- 现场（窗口 5 截图 erp/93–110 与只读查询）：答完 05 出 05、04 卡 → 03 的题；03 点「取消」→「已取消」+ 01 卡，之后再没有消息，也没有「还有 N 张」。LI-231194 一直是 ready、本人、物料已定，没有任何后续写入——轮到它时根本不在排队列表里（不是放卡逻辑把它跳过）。会话 19:18 被后来的录入覆盖，19:10 时的排队列表读不到；Error Log 19:05–19:25 没有出题失败与保存前比对。
- 判断（推断，现场没留下直接证据）：几张同时识别完排队、或答题事件与排队同时进行时，读会话与写回之间有人排进来，写回把整份会话盖掉，那张从排队列表里消失。串行锁与加锁读本该挡住，但锁到点（60 秒）、读视图等情况下仍可能交叠，写回本身没有兜底。
- 修法：写回会话前再读一次，并上读之后别人新排进来的票（本次读时没见过、本次也没处理过的），此刻没在问的接着开始（`line_questions._keep`：`begin`、答题后 `after_items` / `_after`、【继续】`more` 四处写回都走它）。Cowork 同类写法 `line/ask.arrive` / `step` / `text` 一样处理（`ask._merged`）。只并排队列表，不改其余键。
- 测试（修前红、修后绿）：`test_line_intake.LineItems.test_a_document_queued_while_another_is_being_queued_is_not_lost`、`…test_a_document_queued_while_an_answer_is_handled_comes_out_after_it`；`tests/test_cowork_line_ask.py` 同名两条。

## 真机

库存不足逐件明细 ERP 已真机通过；Cowork 打序号选存货与连发 5 张中途取消已通过（见下行）。没测到：Cowork 多仓打序号选仓（测试账套单仓）、Cowork 库存不足、排队分批（4 张 +【继续】）。

真机记录 | erp.line.postback.erp_item | 2026-12-03 | c61f4b91c | 三星 SM-A146P + ERP-TEST 官方号（testerp 测试环境） | 通过 | 拼车 ERP 车 E9（窗口 5，20:14）：选公司打「5」、选供应商打「1」直接选中；一次发 5 张（LI-231206…231210）逐张「排队中」，「全部只记账」后依次出复核卡，没有一张停在待出卡；测完 5 张都取消，回读全部 cancelled、没建单。截图 ~/pearnly-devtools/train-1203/erp/141–168
真机记录 | erp.line.postback.precheck | 2026-12-03 | c61f4b91c | 三星 SM-A146P + ERP-TEST 官方号（testerp 测试环境） | 通过 | 同上一轮 E9：排队中挂着的题按钮照样能点，答完逐张出卡
真机记录 | erp.line.postback.erp_save | 2026-12-03 | cd88cb7d1 | 三星 SM-A146P + ERP-TEST 官方号（testerp 测试环境） | 通过 | 拼车 ERP 车（窗口 5，21:27），NLT / NLTTEST：LINE 销售票 11035×5000、11042×3000 保存，约 30 秒后回「失败 · Express 库存不足」，逐件列「11035 · 仓 01：需要 5000，现有 0」「11042 · 仓 01：需要 3000，现有 0」，带「编辑」按钮，没写进账套。截图 ~/pearnly-devtools/train-1203/erp/230–241
真机记录 | cowork.line.postback.precheck | 2026-12-03 | 6b4bbf893 | 三星 SM-A146P + Cowork-test 官方号 | 通过 | 拼车 Cowork 车 6b4bbf893（含本分支 f154ba884，窗口 5 接手）：连发 5 张出 5 张卡，取消其中一张回「已取消」、其余照常；物料题打 PN000 列 12 项加末行，打「2」选中 PN00002；多仓打序号没测到（单仓账套）

## 合入前审查（code-review medium，12-03 23:xx，变基到合入链头 ed3360aec 后）
- 修 1：批内「问一次记住」的答案（会话 `batch_items`）原来一直留着，几天后同对方同物料的票会照旧答案定下、不再问。现在新一批开始（没有排着、也没在问）时清掉；测试补在 `test_the_same_item_answered_once_in_a_batch_is_not_asked_again`（去掉修复会红）。
- 不改、记已知问题：
  - 同批答「新建」被后几张沿用，可能各建一件同名物料：与用户逐张答「新建」落地方式相同，复用答案没有变坏。
  - 库存不足原文按「, 」分段，品名带「, 」或「@」时那一条解析不出或错位（服务端与 Cowork 网页同一解析）。
  - 列着序号时打一两位数当序号，短编码（如仓库「02」）不能再靠打编码选中，会选成第 2 项。
  - 选仓打的序号指向已不可用的仓时，落回按「2」搜索，没回「选项已过期」。
- 变基：与已合入 main 的 ledger-book 在 `express/api.py` `_view` 的 reason_text 冲突，按约定合并（没账套用 ledger-book 的说法，库存不足逐件）。

## 已知问题 #8「排队超 5 张多 1 次收费 push」（主会话 12-04 派，归这条分支）
- 原因：11-19 起出卡前先问题、排着的票答完一次放出；超过 5 张时 `reply_or_push` 用回复令牌发前 5 条，剩下的走收费推送（11-30 副本真机：答题期间排了 ≥ 6 张）。
- 修法即本分支的「排队卡分批放」：一次回复只放 4 张卡加「还有 N 张」+【继续】，点了用那次的新回复令牌放下一批，不推送。
- 钉死：`test_more_queued_cards_than_one_reply_holds_are_released_in_batches` 记下每次发送，断言都带回复令牌、每次不超过 5 条、`line.push` 不被调用（临时把每批改成 8 张，这条立刻因收费推送失败）。
- 真机：排队分批（4 张 +【继续】）还没测到，交窗口 5 接手。
