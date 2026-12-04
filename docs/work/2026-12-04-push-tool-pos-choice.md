# CC 对话推送工具：没开收银如实说、重推按记住的选择（12-04）

来源：跨年退货真机（窗口5 接手 3）在对话内撞出的两条，主会话定进本批。分支 `pearnly/push-tool-pos-choice`，基线 origin/main d9422a2b1。

## 改动（`express/cc_tools.py`）
- a）收银日汇总 / 退货单所在公司没开收银时，`api._document` 经 `guard` 收银入口那一关抛「该公司未启用收银」，
  推送工具原来一律当「没找到」（CC 说成没找到 / 明细不完整）。现在 `_row` 判出这种情形回 `POS_OFF`：
  `erp_push_documents` 回 failed + 现有词条那句 + `reason_code: pos_disabled`；`erp_resolve_push_result` 同一句。没有新文案。
- b）停在「要人选」、没交写账件（准备时停下）的单，对话里重推原来按单据上存的那份旧问题直接回 needs_choice，
  不认卡片上已答、记进公司的选择；对话外 `push.send` 同一张直接写成。现在 `_route` 不再拦，交 `push.send`（同对话外一条路）
  按此刻记住的选择重新准备，还没答的照旧停下、结论仍 needs_choice。MR.ERP 那支的同类拦截一并去掉（交 `mrerp_push.send`，
  准备时按记住的选择出要问的项）。电脑转人工拦下要选的（有写账件）照旧按 `api._view` 未答项判。
- 同类排查：Cowork `cowork_push_documents` 每次按当前选择现算 `_choices_view`，不读旧问题，无此问题；ERP 待处理列表 /
  单据详情只读展示单上原因，推一次即更新，不拦写入。

## code-review medium（12-04）
- MR.ERP 停在要人选、还没答：交 send 会先标成排队中、后台才再停下，对话里成了「录入中」→ 先只读按记住的选择准备一次
  （`mrerp_push.prepare`），仍要选照实回 needs_choice，答齐才交。
- 单号写错 / 别家的收银单在收银没开时也报「未启用收银」→ 先核单据在、是本人可见公司，才判收银开关。
- Express 重新准备后仍停下的不算发出（不记推送来源），直接给结论；引导式取单一并排除 `POS_OFF`。

## 验证
- 单测：`tests/test_erp_cc_chat_push.py` 补三条（答过的退货科目重推照常交 / 没答仍要选 / MR.ERP 同样交重新准备；电脑拦下的没答不交；
  没开收银如实说、开着真没找到照旧），旧两条按新口径改断言；涉及 cc_tools 的测试文件全部过。
- 检查：check-architecture、check-copy（新增 0）、check-unbounded-queries 过。
- 连带回归（check-impact）：`erp.cc.chat-push`（offline，单测覆盖）、`erp.cc.troubleshooting`（manual，真机交窗口5 接手 3）。

## 真机步骤（交 local_6a11d959）
1. testerp 挂本分支；一家没开收银的公司，在 CC 对话里推它的一张收银日汇总 → CC 说该公司未启用收银，不说没找到。
2. 开收银；让一张收银退货日汇总停在要选退货科目，对话里卡片答过，再在对话里推 → 直接排队并写进 Express（读回 SR）。
3. 另一张停在要选、不答直接推 → 仍出要选的卡片。

## 真机结果（12-04，窗口5 接手 3）
被测 f0412f727（testerp 挂实时源码；测试机1 CC 为照写集成测试包 74b5efffc；测试公司 CO-231397 / 70EXP\TEST，临时开收银，测完还原为 0）。
- ① 通过：收银关闭后对话推退货日汇总 PDS-2026-232786 → `erp_push_documents` 回 failed、reason「该公司未启用收银」、reason_code `pos_disabled`；不存在的 PDS-2026-999999 仍说没找到。
- ③ 通过：开回收银，没答直接推 → 出要选的卡（免税商品计税方式）。
- ② 通过：卡上答 split 后再推 → 按记住的选择重新准备，停在下一批未答（退货科目、往来对象）；答完再推 → 直接排队写成 SR691204-001。读回 ARTRN RECTYP 5、SONUM HS691204-001、CUSCOD เงินสด、99、FLGVAT 0；STCRD PN00055、LOCCOD 01、数量 1、RDOCNUM「HS691204-001  1」、RETSTK Y。
- 旁记（不在本分支范围）：选择卡选项标题显示原码 split / whole，中文说明在下一行。
