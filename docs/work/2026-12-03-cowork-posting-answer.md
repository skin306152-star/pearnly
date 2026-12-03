# Cowork 引导里「入账方式」答了不认（11-30 已知问题）

分支 `pearnly/cowork-posting-answer`，基线 `5409d7603`（origin/main）。来源：共享笔记「已知问题与结论」11-30 一节（单据往来 P3 窗口发现）。

## 现象

CC 引导直写 / 代录里，账套还没报记账画像（新接的账套、合成实验账套，`inventory_usage == "unknown"`）、票上带明细的进项，
判定卡问「入账方式」（覆盖表 G-A4，预选「记费用」）。点了「记费用」后再判，这一项仍是 `source=rule、state=proposed`，
引导卡不算可写，票进「已跳过」。

## 根因

答案经 `goods_posting.choose` 记进工作空间 `document_policy`（键 `goods_posting|<公司身份>`），但读它的只有推送服务
`service._goods_posting`，而它只在 `goods_posting.blocked` 为真（永续 / 混合库存账套会交人）时才读、`goods_posting.resolve`
也只在 `blocked` 时才认这家选的值。画像未知的账套映射器不拦，`blocked` 为假，答案永远读不到：

- 判定：`kind` 一直为空，`precheck_source._goods_item` 的 A4 分支每次都回一条规则预选；
- 写入：同样读不到。答「走库存」也会照画像按非库存写（实测映射器：`posting_kind=None` → `non_stock_item`，`stock` → `stock_item`），
  即答了也白答，且卡上看不出来。

## 修法（判定与写入同一处）

- `push/express/goods_posting.py`：新增纯函数 `unreported`（画像未知、没声明入账类型、非销项、带明细行，G-A4 的判据收成一份）；
  `resolve` 加 `guided` 参数：CC 对话里这类单这家选过的同样照用（来源 `company_choice`）。不给 `guided`（网页、LINE、定时、自动推、
  离线回放）时与原来完全一样。
- `push/application/service.py` `_goods_posting`：CC 对话里（`assistant_guided.active()`，同文件 `_decisions` 已有的引导口径）
  `blocked` 或 `unreported` 时读这家记的答案，交给 `resolve(guided=…)`。判定（`_choices`）与写入（`prepare`）都经 `_posting_decision`
  走这里：答过后 `kind` 有值，判定卡不再出这一题；写入按答的入账类型写。
- `assistant/precheck_source.py` `_goods_item`：A4 条件改用 `goods_posting.unreported`（与服务同一判据，不再各写一份），去掉不再用的
  `posting_profile` 导入。界面文案未改。

## 同类排查（判定里其它种类的题）

逐类核对 `precheck_source.remember` 的记法与 `document` 的读法：写账规则的类（对方、物料、科目、收款科目、部门、现 / 赊、抵不抵、
服务税、仓库、明细）记进账套记忆、`_decisions` 经 `choice_store.remembered` 读回；录不录（`_document_block` 读 `document_policy`）、
方向（`regroup`）、现用账套（`_book_item` 读记住的）、存货科目组（`_planned` 里 `_apply_stock_group`）、代录子菜单 / 中途框
（`choice_store` 读回）、MR.ERP 菜单与默认值（`push_setup` 读回）都是「记在哪就从哪读」。只有入账方式在画像未知这一档记了不读，本次一并只修它。

## 验证

- 新增测试（先红后绿）：
  - `tests/test_cowork_goods_posting.py` `UnreportedBookInTheConversation`：判据、对话里照答案、其余入口照旧、答「走库存」写出库存行、
    `test_the_push_service_reads_the_answer_only_in_the_conversation`（真加载推送服务：改前回 `(None, "")`，改后 `("stock", "company_choice")`）。
  - `tests/test_cowork_write_precheck.py` `test_guided_unknown_book_answered_is_not_asked_again`（推送服务给出公司选择后判定不再出这一题；
    判定源测试改用真的 `goods_posting.unreported`）。
  - `tests/test_cowork_push_fixed.py` 的 `resolve` 替身接受新参数。
- 受影响测试文件全过：write_precheck、goods_posting、push_fixed、da_tiers、da_automation、da_replay、push_direction、assistant_tools、companies。
- `python3 scripts/check-architecture.py`：PASS。本地闸门、候选离线检查结果见提交说明 / 交付回复。

## 未验证

- 没在实验栈 Cowork CC 里实际点一遍（引导直写 / 代录：带明细的票答「记费用」/「走库存」→ 再判已定 → 写入 → Express 读回行类型）。
- 笔记里「答的那一题键 77b49… 与再判出的这一项键 980f… 不同」离线没能复现：两次判定的 subject 都是同一账套目录行算出的公司身份。
  修后答过的那一题在再判里直接不出现，键是否一致不再影响能否写入；若实测仍见到键不同，再查页面答题时用的卡片是否来自另一次判定。
- `goods_posting.choose` 按票上存的账套认公司，判定在对话里按本对话账套算；同一公司不同账套税号一致时身份相同，没有税号、按名称认身份的
  旧账套在改投场景可能记到另一身份下（原有行为，未改）。

## 拼车实测（12-03 晚，窗口 5，Cowork 车 fa866533c，testcowork，测试机1 70EXP\TEST）

- CC 直写 มานะชัยบริการ / 70EXP·9 传 orig ชุดที่2.pdf（3 张油票）→ 采购 → 物料题推荐「新建」排第一、未预选 → 复核 3 张不再进「已跳过」→ 写入
  HP691202-002 / HP691203-002 / HP691203-003，读回 APTRN 与 STCRD（PN00067 数量 25 / 30 / 40）都有：**通过**（本分支要修的「答了仍判没点、进已跳过」）。
- 没测到：这本账套已报过记账画像，「走库存 / 记费用」那道题没出；「没报画像的账套」那一格要另找一本测试账套再补。
- 同轮疑点「STCRD TRNVAL 是含税额」不是本分支问题：现购 HP 价含税，原生明细 TRNVAL 记含税、成本 XTRNVAL 记税前（2026-10-26 stock-refund-sr 记录，
  S 盘 286 本取证），待读回 XTRNVAL 确认，结论在共享笔记「窗口6-交接-1203.md」第八节。
- 变基：从 5409d7603 变基到 0556bdc54（合入链尾 cowork-ledger-labels），无冲突。
