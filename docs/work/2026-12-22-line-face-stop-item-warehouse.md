# LINE 录不了的单出卡就说、引导卡就地补仓库题、通知行跟页面语言（2026-12-22）

网页批二 A 组。基线 7298ca722。评估由主会话审过。

## 1. 票面推之前一定会停的，LINE 出卡就说

- 判据只有一处：`express_rules/push/face_stop.py`，把推送前原有的两条合起来——单据防呆（外币、贷项 / 借项、日期不合理）与写账前通用护栏
  （缺总额、金额不闭合、缺单号 / 日期）。**只把原有判据提前给出，没有新增拦截条件。**
- 谁在用：Express 推送准备；MR.ERP 分流（只用前一条，后一条仍在各模块预检，代录备稿也走分流、原来就没有第二条）；Cowork LINE 出题前与出卡前；
  Cowork 写账前置判定。
- LINE：判出来就不问题，直接出卡。卡底写原有的那句原因，没有「保存」，留「编辑」「取消」。「没有合格存货科目组」那句原来是卡前单独一条，
  一起挪到卡底，ERP 卡片同样。
- CC 引导卡、代录、待处理：只把借项 / 贷项 / 外币提到出题前列「写不了」。缺金额、缺单号、日期在复核卡上能当场补，不提前。
- 说的和看到的对得上：判成借项 / 贷项与显示的单据类型同一个函数（`push/doc_sanity.note_kind / shown_type`）。编辑页、LINE 卡、CC 对话里
  读到的都是判出来的那个；编辑页多了「借项通知单」这一项。
- 人改单据类型是一次明确的动作，另记 `document_type_manual`，压过识别与票面措辞，保存一次即解除。只改别的字段不算，真借项单仍然停。
  存的票种码不变（借项单仍存完整税票，管进项抵扣与税务草稿）。
- 新词条一条：Debit Note / 借项通知单 / ใบเพิ่มหนี้ / 追加請求伝票，用词照仓内现有「借项通知单需在 Express 中人工处理」那几句。

## 2. 引导卡点了物料，当场补出仓库题

- 写账规则没动。只看不写的那次判定里，把卡上点了还没交的物料临时当作这份账套记过的（`push/choices.assuming`，同 ERP），规则自己问出
  库存行的仓、记费用那行的科目、新建存货的科目组。出了判定就撤，不落库；推送准备、自动推不在这个范围里。
- 物料题标成源题（`drives`）。点过的物料题仍留在卡上。按暂答判成写不了或在等电脑时，照没点时的卡显示，人能改选。
- 多仓不预选、不推荐，单仓直接用。

## 3. 对话里的通知行跟那段对话页面的语言

- `assistant/notices.language`：挂在对话上的跟对话页面的语言，没记着的用账号语言。推送晚到的结论、Cowork 定时任务提醒与简报用它。
- 只点卡片、没发过话的对话，开引导卡时也记下页面语言。
- 没挂对话的（待处理早报）仍按账号语言，没有页面可跟。

## 检查

- 单测：test_cowork_express_doc_sanity（FaceStopTests）、test_cowork_write_precheck、test_cowork_line_ask、test_cowork_line_intake、
  test_cowork_da_tiers、test_assistant（PushFollowUpTests）、test_cowork_folder_reminders、ERP integrations.test_line_intake。
- 流程：`cowork.line.face-stop`、`cowork.cc.guide.item-warehouse`。
