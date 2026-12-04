# CC 回复里不写对用户这句话的分析（2026-12-04，窗口4）

分支 `pearnly/cc-no-reasoning-in-reply`，基线 `origin/main` c4be1d670。

## 现象与定性

真机（testerp，测试机1 CC 桌面版 1.12.26 的 CC 窗口，会话 `sesn_01JCtYVp2dpKsakrWfUcAQW1`，12-04 15:56）：回复先出一段英文
「Hmm, the user asks in Thai to answer "1+1 เท่ากับเท่าไหร่" in one sentence. That's just a plain answer, no tools needed.」，下一行才是答案。

用同一把密钥读这段会话的原始事件：这一轮只有一条 `agent.message`，英文那段与答案同在它的正文里；没有 `agent.thinking` 事件。
所以不是界面把思考块当正文显示，是模型（claude-haiku-5-5，effort low）把对消息的分析写进了正文。
界面这边本来就只把 `agent.thinking` 画成「思考中」一格（reducer 不把思考文字写进正文），这次补测试守住。

另：用户那句在事件里已是乱码（UTF-8 中文被按泰文代码页解出：「E12 ็ฌฌ1ๆญฅ…」），服务端据此判成 Thai。乱码出在测试机上
粘贴这一环（真机窗口的输入方式），不在本仓；交真机窗口另核。

## 改动

- `pearnly_core/assistant/definition.py`：共用说明加一条——任何回复（调不调工具）都原样给人看，不写对这句话的分析
  （问的是什么、什么语言、要不要工具），只写给人看的话，其余照各条规矩（code-review：不写「只给答案」，免得把改设置前的「现在 → 改后」等该说的也省掉）。原来那条只管工具调用前后的文字。
- `tests/test_assistant.py`：断言这条在说明里。
- `tests/test_assistant_ui.py`：思考事件（实时预览、带文字的增量、整段重放）只是「思考中」一格，正文只来自 agent.message。

## 验证

- 离线：test_assistant、test_assistant_ui 新用例（故意改错断言会失败，确认真跑）；本机闸门。
- 真模型（Messages API 近似，haiku-5-5，同一说明 + 同一乱码消息 + 同一 <language> 系统消息）：旧说明开思考 12 次、关思考 15 次，
  正文里都没出现分析；新说明同样 0 / 27。这次现象是偶发，改前改后在小样本里比不出差别，只能说新规矩不坏现有回答。
  Managed Agents 远端智能体随代码版本自动更新说明（`engine`），部署后生效。

## 共用件连带回归：assistant 13 个入口

只改共用说明里加的一句，工具表、派发、页面都没动。

| 入口 | 结果 | 依据 / 原因 |
|---|---|---|
| erp.cc.chat-push | 通过（离线） | 本机闸门 |
| erp.cc.stocktake | 通过（离线） | 本机闸门 |
| erp.cc.collection | 通过（离线） | 本机闸门 |
| cc.operator.start-card | 通过（离线） | 本机闸门 |
| erp.page.collections | 通过（自动） | 分支 Development / Flows |
| control.assistant、shared.assistant、cowork.assistant、cc.assistant、cc.operator.thread、erp.cc.companies、cowork.cc-chat.push、cowork.cc.troubleshooting | 没测到 | 只影响模型回复的措辞；真模型 27 次采样回答形式不变；部署后随下一轮真机看一句普通问答 |
