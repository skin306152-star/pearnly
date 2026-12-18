# 需求影响评估：三条小修（12-18）

> 分支 `pearnly/small-fixes-1218`，基线 origin/main `c5e79c63f`。用户 12-18 同意三条进这一批部署。
> 三条互相独立；每条按模板各栏写结论，不涉及的写一句理由。

## 一、LINE 解绑后发普通消息回「绑定码无效」

- **原文 / 出处**：工作清单-1215 约 204 行，12-16 真机补测观察项「解绑后回『绑定码无效』而非未绑定」。
- **定因**：三个产品的 LINE 入口在「未绑定」时把**任何文字**都当绑定码去核（ERP `integrations/handlers.py` `_handle`；Cowork `line/handlers.py` `_handle`；DMS `line/handlers.py` `_handle_text`），核不过就回「码不对」。
- **改法**：共用层 `pearnly_core.line_binding` 加 `looks_like_code(text)`（6 位字母数字，与 `consume_bind_code` 原有的形状判据同一份，`consume_bind_code` 改为调用它）。三处入口：像码才核码（核不过照旧回「码不对」）；不像码回**已有**的「请先绑定」提示（ERP / Cowork `Bind this account first`，DMS `MSG_BIND_NEED`）。
- 同类复用：沿用已有提示，不新造句子；不改已有文案。Frappe 原生：不涉及（LINE webhook 处理）。
- 按类通用：三产品 LINE 文字入口全部覆盖；图片 / postback 未绑定本来就回「请先绑定」，不动。
- 上下游 / Express / CC：不涉及（只改未绑定用户的回复分支）。
- 隔离权限：不变；未绑定用户仍什么都做不了。核码的频率限制（按 LINE 用户每窗口次数）不变，普通文字本来就不进限流。
- 入口：只 LINE。回复都用事件带来的 replyToken（reply），不用 push。
- 共用件：`line_binding` 属 LINE 共用层；三产品调用方都在本提交里，离线测试逐产品断言。
- 成本 / 删除 / 文案：无新增调用；不涉及删除；文案闸门「新增 0 · 改动 0」。
- 测试：`tests/test_line_unbound_text.py`（候选镜像）：形状判据、非码不碰限流存储、三产品各「普通文字→请先绑定、不核码」「6 位→核码、码不对」。ERP `test_line_intake` 207 条、Cowork `test_cowork_line_intake` / `test_cowork_line_ask`、DMS `test-dms-line-runtime` 74 条回归通过。
- 真机：没测（要真 LINE 解绑再发消息，排队等主会话安排）。
- 提交：`9308be8d9`。

## 二、LINE 进来的票来源记成 manual

- **出处**：12-15 交接第八节「LINE source 记成 manual」。
- **定因**：Cowork 所有识别入口都走 `ocr/execution/service.submit()`，它没有来源参数，任务单（Cowork OCR Batch）也不记来源；识别完落票时 `ocr/execution/workflow.py:249` `_persist` 写死 `source="manual"`。`push/automation/sweep.py` 注释里已登记为已知问题。
- **字段**：`Cowork OCR History.source`（Select，只读、建后不可改，取值 `manual` / `cowork_line`，共用常量 `pearnly_core.express_rules.contracts.history.SOURCES`）。`cowork_line` 已在取值、常量与四语词条里，**不新增取值**。
- **谁在读**：
  | 读取处 | 用途 | 改后变化 |
  | --- | --- | --- |
  | `push/automation/sweep.py:86`、`assistant/pending_api.py:350` | 提议里的触发类型 LINE / 网页 | 记对成 LINE；两者都「只提议、要人点」（用户 12-15），判定结果不变 |
  | `push/native/completion.py:71` | 原来：来源为 cowork_line 的票推送成功后记一条 `Cowork Push Notification`（status=held） | 主会话定不让它产生：改为按 `NOTIFY_SOURCES`（空集）判，cowork_line 不再攒记录。这条记录全库没有发送方（只存、随票删，ERP 没有同类），整段是否删掉另列 |
  | `history/api.py`、`history/storage.py project()` | 列表 / 详情接口带出字段 | 值变；前端没有按它显示或筛选 |
  | 扣费、权限、导出、统计 | — | 都不读 |
- **同类核对（现在各入口记成什么）**：
  | 入口 | 现在 | 改后 |
  | --- | --- | --- |
  | Cowork 网页上传 `ocr/api.py` | manual | manual |
  | Cowork LINE `line/intake.py` | manual ✗ | **cowork_line** |
  | CC 对话附件 `assistant/tools.py` | manual | manual（无专属取值） |
  | CC 引导 / 直写 / 代录交文件 `assistant/operator_source.py` | manual | manual（同上） |
  | 文件夹定时任务 `folder_intake/pump.py` | manual | manual（定时任务的票由任务自己判，不靠 source） |
  | POS 导入 `pos_import/service.py` | manual | manual |
  | ERP LINE（Purchase Document / ERP Line Intake） | line | 不变（本来就对） |
  | DMS | 无此字段 | — |
  CC / 文件夹若要各自取值，要加新取值（json、共用常量、四语词条），不在本条范围，列为待定。
- **改法**：任务单加字段 `source`（Select `manual` / `cowork_line`，默认 manual，只读、建后不可改，进 store 的不可改清单）；`submit(..., source="manual")` 新增参数并校验在 `SOURCES` 内；LINE 入口传 `cowork_line`；`_persist` 读任务单的来源（空值按 manual，兼容部署前已建的任务单）。不放进请求指纹（LINE 的 request_key 本来就以 `line:` 区分，放进去会让部署时在途任务的重试指纹对不上）。不用「request_key 以 line: 开头」去猜。
- Frappe 原生：任务单加字段走 DocType json + 原生 migrate，不手工改库。
- 存量：不回填（任务书口径）；旧 LINE 票 source 在不可改清单里，留 manual。
- 隔离权限 / 成本 / 文案：不变；无新增外部调用；字段只读、不上界面，不加文案。
- 共用件：`ocr/execution`（Cowork 识别执行，所有入口共用）——跑 `check-impact.py` 出清单，受影响入口离线回归。
- 测试：离线断言 LINE 提交的任务单记 cowork_line、落票得 cowork_line；网页 / CC / 文件夹不传仍得 manual；非法来源拒收；旧任务单无字段值落 manual。

## 三、同一账套两种路径被当成两本

- **主会话定：这批不改代码，维持 12-03 结论，只登记**（共享笔记「已知问题与结论.md」12-18 条，含生产只读查询语句，下一批合进一次 SSH）。
- 认定规则（`pearnly_core/express_rules/targets/identity.resolve`，方案 2.4）：① 目录文件号 uid → ② 网络路径 + 内容键 → ③ 本机以前够到过 → ⑤ 内容键相同、旧登记未报身份 → 待认定（≤7 天）→ ⑥ 新登记。
- 测试机 2 只读实测（12-18，测试账户会话一次性计划任务，跑完已注销）：P: = `\\<账套服务器>\ACCOUNT`；P:\69EXP、`\\<账套服务器>\ACCOUNT\69EXP`、`\\<账套服务器>\d$\ACCOUNT\69EXP` 卷序列号都是 <同一卷序列号>、文件号相同且非零。**SMB1 的 <账套服务器> 给得出文件号**，第 ① 档就能把两种写法认成一本。
- 定因（修正 12-15 说法）：拆成两本只在旧登记来自 1.7 前的 CC（没有文件号）时——新上报先待认定（不进目录，用户只看到旧那本，写入只派旧电脑，旧电脑离线则写入一直等着），旧电脑 7 天不报后新上报另登记一本。同一台电脑换写法不会留双份（每次上报整份替换自己的行）。用户可见的「同名两本」只在「报旧写法的电脑消失、设备没删」时出现，线上未见实例。
- 最小修法（未做）：Cowork `pool.listing` 与 ERP `books.for_company` 列出时藏起「报告电脑全部 7 天未报、且有同内容键在线账套」的那本，约 2–3h。
- 同类不一致（未做）：ERP / CC 通道 `cc_desktop/contracts.book_identity` 只有 uid → 路径，没有 Cowork 的「网络路径 + 内容键」一档；对齐要改 book_key 及其全部按键存的东西（选择记忆、写者锁、盯守、CC Book 行），约半天到一天。

## 待主会话定

| # | 问题 | 我的建议 | 不定的影响 |
| --- | --- | --- | --- |
| 1 | 第二条 CC / 文件夹是否各加自己的来源取值 | 这批不加，只修 LINE（目前没人按它区分网页与 CC） | 无 |
| 2 | 第二条存量 LINE 票是否回填 | 不回填（任务书口径；字段建后不可改，要 patch 直改库） | 旧票触发类型仍显示网页 |
