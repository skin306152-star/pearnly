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
| 页面 | 复核卡「拒绝」带 `reject`；结束的卡写「已拒绝 N」带「撤回」：点了那几张回到待录，这段对话没有别的开着的卡时这张卡重新打开、回到出题 / 复核（状态存在运行记录上，刷新保持；已有别的卡开着就不抢，卡照旧结束）。Cowork 单据页提示区（同推送「撤回」那一排）对已拒绝的票显示「已拒绝」+「撤回」（`history.api.restore_rejected`，同一个标记函数 `history.rejection.mark`） | `guide-review.tsx`、`guide-run-card.tsx`（`GuideClosed`）、`lib/guide-run.ts`、`i18n.ts` |

文案：Cowork 单据页复用已有词条「已拒绝」（共用层 `Rejected`）、「撤回」（`cowork.push.withdraw`）；CC 页面词表（`i18n.ts`）里原来没有这两个词，按同样的字新增「已拒绝 N」（Rejected N / ปฏิเสธแล้ว N / 却下済み N）、「撤回」（Withdraw / ถอนรายการ / 取り下げ），check-copy 新增无拦截。
- 主会话 12-03 晚定：ERP 撤回入口按 A（结束的卡上撤回，两产品一套）；撤回后卡片状态跟着变（回到可答）、刷新保持；Cowork 单据页现有按钮区也能撤回；不开新页面、不加菜单。

## 待定 / 限制

- ERP 收单记录网页上没有列表或单据页（DocType 注明「内部记录，网页端不显示」），所以 ERP 只在结束的卡上撤回（主会话已定 A）。
- Cowork 单据页上撤回后，对话里那张结束的卡仍显示「已拒绝 N」；再点它的「撤回」不会重复改（标记已清），卡照常重新打开。
- 识别还没完成时点拒绝：还没识别出的票不标（之后照常进待录）。
- 已知问题（code-review 记下、不改）：① 卡 A 拒绝某份文件后又在卡 B 交同一份（新建一条照常识别），再回卡 A 撤回，ERP 同一份文件会有两条待录；
  ② Cowork 的排除只在「等着录入」类列表上，按单号点名推送（`push_documents`）不看拒绝标记——拒绝是「这次不入账」，用户点名要推照推。

## 检查

- code-review medium（c6d6a839e..c172c1ddb）4 条：修 2（产品标记出错时「拒绝」整次 500、卡关不掉 → 标不上只记日志照常结束卡，加单测；
  Cowork 标记改动修改时间、单据在按修改时间排的列表里跳到最前 → 不改修改时间）；2 条记已知问题（见上）。
- 单测：核心 54、ERP 引导 13、Cowork 引导 10、收单查重、受影响的 Cowork 列表 / 待处理 / 自动推测试（替身认勾选字段默认 0）。
- 流程（本机实验栈 pearnly-cc3-lab，生产镜像 eeaa9170、源码本分支 6817b28c6 那版、新数据 / 桌面）：`erp.cc.guide.reject`、`cowork.cc.guide.reject`、
  同改动面的 `cowork.cc.guide.held-reask`、`erp.cc.guide.documents-edit` 4/4 通过（218 秒）；实验栈用完已 down -v。
- 闸门（a8592ef0d）：300 / 302 过，2 处失败已修（4222a966e：撤回按钮改主 / 次两档里的次按钮；逐张加锁读行标注有界），两步重跑通过。
- 候选离线（`cand-local.sh offline`，镜像 eeaa9170，a8592ef0d）：LANE EXIT 0。
- 撤回重开 + Cowork 单据页撤回（8c06f2914）之后复跑：实验栈 4 条流程 4/4 通过（撤回后卡回到复核、刷新后仍在复核、单据页撤回接口清掉标记）；闸门 302 / 303，
  唯一失败是两条新流程没登记进 CC 覆盖表，已登记并重写矩阵（15d4ab503、de51fe915），该步重跑通过；候选离线 LANE EXIT 0。
