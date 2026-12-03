# 引导卡「拒绝」= 这几张这次不入账（12-03）

- 评估（主会话已审定）：共享笔记 `引导卡拒绝即不入账-评估.md`。分支 `pearnly/guide-reject-not-entered`，基于 3c 主体 `pearnly/guided-first`（c6d6a839e）。
- 主会话定：Cowork 用单独的拒绝标记、不改 `is_not_invoice`；ERP 加 `rejected` 状态、不删源文件；撤回回到待录，不重识别、不扣费。
- 不碰 `express_operator`、`write_plan`（窗口 9 的 `left_out` 在那里）；窗口 9 的 `operator-remembered-payment` 只改 ERP `express/operator.py` 的 `_intake_precheck`，本分支没动该文件。

## 做了什么

| 层 | 内容 | 位置 |
| --- | --- | --- |
| 引擎 | 声明可选的一对 `reject` / `restore`（只给按单据的业务，要成对）；卡上点「拒绝」（`guide_cancel` 带 `reject=1`）时把这张卡此刻的票（混批只这张卡的）交产品 `reject`，记下真的标了的；被拒绝结束的卡 `view` 带 `rejected`；`guide_restore` 撤回（版本对不上回 changed，没有可撤回的回 refused）。业务胶囊上取消选择业务、交文件 / 识别中拒绝的，只结束卡 | `assistant/guide/declaration.py`、`documents.py`（`reject` / `rejected` / `restore`）、`run.py`（`cancel(reject)` / `restore`）、`assistant/api.py` |
| ERP | 收单记录新状态 `rejected`（DocType 选项加一项）：只改本人、这家公司、对话来的、还没提交的 ready 记录；撤回回 ready。待录（代录 `sources`、资料区 `uploads`）本来只取 ready，自然不列；同一份文件同请求键再交不复用 rejected 那条（同失败，照常识别、照常扣费） | `express/guide_documents.py`（`reject` / `restore`）、`integrations/intake.py`（`REJECTED`、查重）、`express/cc_guides.py` |
| Cowork | 单据加勾选字段 `guide_rejected`（隐藏、只读）：只标本人看得到、能改、还没推成 / 不在推的；撤回清掉。「等着录入」（`cowork_list_documents` waiting / not_pushed，代录 `sources` / 别月单 / 资料区 waiting 标记）、待处理（`companies.pending` 候选、待选账套组）、自动推（`push.automation.sweep`）都排除；单据页照样列出 | `assistant/guide_documents.py`（`reject` / `restore`）、`history/push_state.py`（`REJECTED_FIELD`）、`assistant/tools.py`、`operator_source.py`、`pending_api.py`、`companies/pending.py`、`push/automation/sweep.py`、`assistant/guides.py` |
| 页面 | 复核卡「拒绝」带 `reject`；结束的卡写「已拒绝 N」带「撤回」（点了那几张回到待录，卡写「已取消」） | `guide-review.tsx`、`guide-run-card.tsx`（`GuideClosed`）、`lib/guide-run.ts`、`i18n.ts` |

新增文案（四语，官方简短）：「已拒绝 N」（Rejected N / ปฏิเสธแล้ว N / 却下済み N）、「撤回」（Withdraw / ถอนรายการ / 取り下げ，同 ERP / Cowork 已有「撤回」词条）。

## 待定 / 限制

- ERP 收单记录网页上没有列表或单据页（DocType 注明「内部记录，网页端不显示」），评估里「单据页现有按钮区撤回」在 ERP 落不下：现做法是结束的卡上撤回（两产品同一套），已发主会话定（12-03 21:xx）。
- 识别还没完成时点拒绝：还没识别出的票不标（之后照常进待录）。

## 检查

（交付时补）
