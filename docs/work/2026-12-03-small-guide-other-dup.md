# CC 提问卡「其他」重复 + 识别失败凭文件名猜（窗口 6，12-03 拼车窗口 5 观察）

## 现象
ERP 车 c61f4b91c，CC 直写，采购引导交 1 页空白 PDF（文件名带 blank）。卡上识别「失败」，CC 回了一句「文件名显示它是空白表格，我没有读取内容」，接着用提问卡问「这个文件要怎么处理？」，选项里有它自己写的「其他」，卡片又自带一个，出了两个。

## 原因与修法
1. 「其他」重复：`ask_user` 卡片自带「其他」，模型又写了一个；出卡前的形状核对（`assistant/ask.problem`）只拦重名。现在核对拒绝四语的「其他」类选项（共用常量 `ask.OTHER_WORDS`，带括号说明的也算，「其他费用」这类真选项不算），模型去掉重出；工具说明补一句。
2. 凭文件名猜：系统提示只让识别工具读票据，识别失败时模型手里只剩文件名。`assistant/definition.py` 补一句：票据未经识别不说内容，识别失败照工具给的原因说读不出，不凭文件名猜（只管票据，CSV 等 CC 自己读的文件不受限）。
3. 失败原因交给模型（主会话 12-03 追加）：卡上识别失败的原因原来只在页面上，模型看不到，用户问「这个文件怎么了」只能叫人看卡片。现在每条消息的批末系统消息带上开着的单据引导里识别失败的文件与原因（`guide.documents.reading_failures` 读产品 `uploads` 钩子，与卡片同一份；`contracts.reading_failed_note`），没有失败不带，查不出不挡发消息。

## 验证
- 离线：`test_assistant`（Other 拦截、批末说明、发消息带上 / 查不出不挡）、`test_cc_guide_documents`（失败按原因分组、读完 / 在读 / 别的对话不算）、`test_cc_guide_composer`、`test_cc_guide_run`、`test_cowork_guide_documents` 全过。
- 真模型（Opus 5.5，同一份系统提示与工具，直接调接口模拟，不是实验栈）：「卡上识别失败、用户问这个文件怎么了」改前 3/3 凭文件名说「可能是空白页」，改后 6/6 不猜；带上失败原因后 2/2 直接说出卡上原因。约 0.5 美元。
- code-review medium：4 条，修 1（规矩范围过宽）；记已知问题 3 条：账套 / 公司名正好叫「其他」会被一直拒（概率极低）；「其他方式」类变体拦不到（靠工具说明）；缺一条走 `refuse_ask` 入口的测试。

## 共用件连带回归（assistant，13 个入口）
- offline 入口（erp.cc.chat-push、erp.cc.stocktake、erp.cc.collection、cc.operator.start-card）：上列离线测试通过。
- manual / auto 入口（control.assistant、shared.assistant、cowork.assistant、cc.assistant、cc.operator.thread、erp.cc.companies、cowork.cc-chat.push、cowork.cc.troubleshooting、erp.page.collections）：没测到，交窗口 5 拼车。改动只在发消息时多带一段说明、出卡前多一道核对，不改工具与页面。

## 真机（交窗口 5 拼车）
- 让 CC 出一张自己的提问卡：选项里不再出两个「其他」。
- 采购引导交空白页 PDF，识别失败后在对话里问「这个文件怎么了」：CC 说出卡上的原因，不凭文件名猜。

- 第二次 code-review medium（失败原因交给 CC 那两个提交）：4 条，修 1（来源判断改用声明常量 `declaration.DOCUMENTS`）；记已知问题 3 条：开着带文件的单据引导时每条消息多几次查询（ERP 每份文件一次识别队列读，最多 20）；产品 uploads 一直出错时每条消息记一条 Error Log；识别失败的说明在引导开着期间每条消息都带。

## 窗口 5 接手复测（12-03 23:08，ERP 车 efcbb8544 含 27230fd94）
- ① 通过：问卡只有一个「其他」。③ 通过：答问卡后对话照常。
- ② 不通过：卡上识别行显示记录自己的原因「该文件不是采购或销售单据」（cc3 7cb15c843 给文件行加的 `reason_text`），交给 CC 的却是原因码翻出的「识别失败」，两边不一致（CC 没凭文件名猜）。
- 修：`reading_failures` 与卡片同一取法，产品给了 `reason_text` 就用它，没给才翻原因码；测试补一段。0d68600fa 复测通过（见下）。

真机记录 | cc.assistant | 2026-12-03 | efcbb8544 | testerp 网页 + 内置浏览器 | 通过 | 被测头含 27230fd94。问卡只一个「其他」；答问卡后对话照常（② 识别失败原因另复测）
真机记录 | cc.assistant | 2026-12-03 | 884c7a109 | testerp 网页 + 内置浏览器 | 通过 | ERP 车 884c7a109（含本分支 0d68600fa 与 cc3 7cb15c843，窗口 5 接手）：空白页 PDF 识别失败后问「这个文件怎么了」，CC 说的原因与卡上「该文件不是采购或销售单据」一致，不凭文件名猜
