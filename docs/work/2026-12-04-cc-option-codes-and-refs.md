# CC 卡片：只给编码的选项显示文字、按单问的题带单号（12-04）

来由：12-04 拼车真机，Cowork 代录交票开头冒出一张「资料」卡（引导卡样式），题目「明细 · 对方」，选项显示内部原码 `amount_only` / `skip`。

## 定因

- 为什么出：问的不是刚交的票，是这家本月待处理里的旧单（明细合计与票面不一致的那张）。代录开工前把这家这个月所有等着录的单一起做写账前置判定、一张卡问完（11-04 开始前卡片口径），按设计该出。看起来「无关」是因为题目只写对方名、不写是哪张单。
- 原码：服务端写账前置判定（`express_rules.push.choices`、Cowork `precheck_source`）对几类固定选项只给编码不给名字；前端统一兜底（`operator-words.CODED_BY_KIND`）里没有这几类；引导卡转提问卡（`guide-card.askQuestionsOf`）取选项文字时也没把题型传进去。

## 改法

- 前端兜底按类补四类固定选项的文字（四语与服务端引导卡词条 `guide.option.<类>.<码>` 一字不差，新增 8 条）：明细 只记金额 / 不入账、是否入账 入账 / 不入账、服务费税基 权责发生制 / 收付实现制、资料分组 采购 / 费用 / 销售。选项与已定项（`codeText`）同一份；不分类的编码不套（可能是真主档编码）。
- 引导卡转提问卡带题型取文字，答案按同一份文字对回编码（`guideAnswersOf` 两处）。
- 按单问的题带单号（主会话 12-04 定）：共用判定 `write_precheck.merge` 给每一项带 `refs`（所涉单号），`contracts.shown_label` 拼成「单号 · 说明」，最多三张、再多写「…」；引导卡题目参数（LINE 识别后提问、代录开始卡、CC 引导卡都走它）、网页待处理提问卡与旧版开始卡（前端 `itemQuestion`）同一写法。只拼现有字段，新增文案 0；`label` 本身不改（答案照它记）。代录中途那张前面已有单据标题，不重复。

## 测试

- 单测：`tests/test_write_precheck_guide.py`（merge 带单号、题目参数）、`tests/test_cc_ask.py`（待处理题、开始卡补单号、中途卡不重复）、`tests/test_cc_guide_card.py`（按类文字、答案对回编码）、`tests/test_cc_operator.py`。
- 共用件 write-precheck 连带回归（`check-impact` 10 个入口）：开始卡与 LINE 提问真机见下；其余入口由流程与离线测试覆盖。

## 真机

真机记录 | cc.operator.start-card | 2026-12-04 | f4db1645c | testcowork 网页 CC | 通过 | 拼车第 5 任，对话 op_bplnv6dibp，มานะชัยบริการ 2026-12：题「明细」下一行「W5C6-1203-03 · 对方」，选项「只记金额 / 不入账」是文字；选「只记金额」提交 → 已定行「明细：只记金额」，再预检这张变 ready（答案对回 amount_only）；控制台无报错
真机记录 | erp.line.postback.precheck | 2026-12-04 | f4db1645c | 三星 ERP-TEST | 通过 | 发 W11Q-1204-M1：物料题后前置题「科目」，下一行「W11Q-1204-M1 · 对方」；打 51 搜出科目、选一个 → 照常出复核卡
真机记录 | cowork.line.postback.precheck | 2026-12-04 | f4db1645c | 三星 Cowork-test | 没测到：办公室服务器停电，三张票判定都没有要问的题（直接出卡） | 等办公室服务器恢复后补测一张会出题的票

- 没测到：ERP 代录开始卡「付款方式」（停电下凑不出同家多张付款未定的单）。
- `cowork.line.postback.precheck` 是闸门硬要求（只能真机的入口），补测通过前不进 main。
