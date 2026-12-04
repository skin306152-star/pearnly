# 输入框交票进了引导卡就不再交给模型（B2 两处，12-04）

- 评估（主会话已审定）：共享笔记 `B2-交票单路-评估.md`。分支 `pearnly/guide-files-single-path`，基于 main c50057b53。
- 来源：3c 真机 B2（窗口 5 接手 2，12-04）：直写不点业务交本公司开出的销售票，卡自动改投销售并写入成功，但
  ① 模型另外出了「这张单据是采购还是销售？」提问卡，改投后不收、挡住复核卡写入按钮；
  ② 点跳过后 CC 回「引导卡片没有接收文件……请告诉我是采购还是销售」，和卡上已写入矛盾。

## 根因

1. 双路：`sessions.send` 在 `guide.composer.plan` 把文件交给引导卡后，仍把这条用户消息交给模型，只附一句「别问」。
2. 跳过后那句：模型按采购调 `pearnly_guide` 带同几份，`composer.open_with_files` 只按同业务找已拿着这几份的卡。卡已改投成销售就找不到，
   于是开采购卡、**把销售卡作废**，再交被拒，回 `files_not_taken`。

## 改了什么

| 处 | 改法 |
| --- | --- |
| `assistant/sessions.py` `send` | `plan` 回了运行号（票已交卡，含没点业务的改投卡）：不交给模型。这条存本站（`local_messages.record`），回 `handed_to_guide`。文件照样交出、排识别；临时标题、最后活动时间照做。不加用户轮数，不标提醒 / 公司说明 / 接续前文为已带过（留到下次交模型）。下次交模型时，没带过的本站消息随系统消息带上一次（`<earlier_on_card>`），超出上限的更早几条一并记带过 |
| `assistant/local_messages.py` + 表 `Pearnly Assistant Local Message` | 只插入（带过后只改 `carried`）。存下当场推一条与引擎同形的 `user.message`（编号 `local-msg-…`，页面已按 `local-` 前缀认本站事件），接替乐观气泡。读事件（直写 / 代录、整段 / 增量 / 读不到引擎时的那一页）都并进来，刷新、换设备还在。删对话一起删。表随 migrate 原生建（DocType JSON + `on_doctype_update` 建索引），不用补丁 |
| 页面 `session-controller.ts` / `api.ts` | 发送回 `handed_to_guide` 时收起乐观的「在回复」（这条没开模型的一轮） |
| `guide/composer.py` `open_with_files` | 先在这段对话最近的引导运行里找已拿着这几份文件的卡，不分业务，开着的、办完的都算，取消 / 失效的不算。找到回 `{status: on_card, run, business, state}`，配说明 `FILES_ON_CARD`（按卡说，别重交、别问业务、别说没接收）。不开新卡、不作废 |
| `guide/run.py` `reroute` | 卡按票面改投后，这段对话里挂着的全是提问卡（`ask_user`）时作废它们（先 `user.interrupt` 再 `cancel_waiting`，`sessions.drop_waiting_cards`）；挂着「允许」卡（用户另让 CC 办着别的事）时不动。保险：交卡不再交模型后，这条路本来不会有新提问卡 |

各交文件入口：输入框「+」、拖到输入框、拖到页面、粘贴、手机拍照 / 相册、上传失败重试、草稿恢复都走 `sessions.send`，一处改全覆盖。引导卡自己的上传走 `guide_answer`，不经模型。LINE 不进 CC 对话。没有系统分享入口。

主会话定：附带打字的文字也不交模型（照常显示、存进历史，下次交模型时带上）。只交文件时侧栏临时标题是文件名，按 `titles` 现行规则，下一轮模型对话后再概括。

## 检查

- code-review medium（c50057b53..3c06a2837）3 条：修 2——改投时原来作废所有挂着的卡，现在只收提问卡；超量旧消息倒着补，现在一并记带过。另 1 条接受：提问卡挂着时只交票，作废后模型下次只从 `<earlier_on_card>` 得知用户交了票。
- 单测：
  - `test_assistant`：交卡不交模型、不加轮数、下句带上一次、busy 照旧交模型；本站消息存放、回放、带过、删除；只收提问卡。
  - `test_cc_guide_composer`：跨业务、已办完都回那张卡，不开、不作废；已取消的照常重开。
  - `test_cc_guide_documents`：改投收提问卡、没改投不动。
  - `test_cc_guide_run_card`：页面收起在回复。
- 流程（本机实验栈，生产镜像 eeaa9170，源码 3c06a2837）：8/8 通过。
  - 交票三条：`erp.cc.guide.purchase-composer` / `sales-composer`、`cowork.cc.guide.purchase-composer`，加了检查：只带票的消息不交模型，重新打开后用户这条还在，没有模型回复或提问。
  - 新流程 `erp.cc.guide.guessed-composer`：不点业务交票。
  - 同改动面：`cowork.cc.approval-cards`、`cowork.cc.ask`、`cc.chat`（新 / 旧数据）。
  - 实验栈没有识别，改投那一步由单测和真机守。
- 共用件 assistant（13 个入口）：`cc.assistant` 由真机 B2 复测守；`cc.operator.thread`、`erp.cc.chat-push`、`cowork.cc-chat.push` 由上面的流程和单测覆盖；其余入口不经交票这条路，记「没测到（不经改动路径）」。
- 闸门（61b6329dd）：306 / 308，两处已修（11cd4c887）后重跑通过：一处是给只置「带过」的批量写加 `overwrite-ok` 标注，另一处是把新表控制器登记进共用件 assistant。
- 候选离线（`cand-local.sh offline`，镜像 eeaa9170，61b6329dd）：LANE EXIT 0。
- 真机（窗口 5 接手 3，ERP 车，17599d6a5，详情见共享笔记「真机清单-cc3.md」末尾）：
  1. 网页 CC 直写不点业务交本公司销售票 CC3B2-1204-01：卡自动改投销售，全程没有 CC 回复、没有提问卡、不转圈，写入 HS0000087 并读回一致——通过。
  2. 刷新后用户气泡和卡都在——通过。
  3. 接着问「刚才那张多少钱」，答 321.00 并带出单号（模型从 `<earlier_on_card>` 得知交过票）——通过。
  4. 代录交票（选做）：没测到（本批没排代录车）。
- 变基到 main d9422a2b1：main 新加的「引导卡识别失败原因」（`reading_failed_note`）并进交模型那一支（交卡不交模型时不查）；单测同步合并。
