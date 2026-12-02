# 需求影响评估：Express 答题弹窗选项多的题按服务端分页搜索、「新建」置顶（12-02）

## 0. 需求原文与理解
- 12-02 晚真机（三星 Chrome，测试机副本 testerp，e2eerp）：ERP 单据 ··· → Express 弹窗答「物料」，下拉 887 项，「สร้างใหม่（新建）」排最后；手机下拉只显示前 99 项，
  不打泰文筛不出它。截图 `~/pearnly-devtools/handoff-1202/train/shots/2A5-options.png`。今晚 LINE 文案「失败 · 待选择 · 物料 …」+「编辑」正把人引到这个弹窗。
- 理解：网页上要人定的 Express 选择题，选项多时（物料、对方、科目、部门）要能直接选到「新建」、打编码 / 名称搜到任意一项；手机电脑一样。
- 不在范围：CC 引导卡、LINE 题（已是服务端分页，口径不动）；CC 首页菜单。

## 1. 现有同类与复用
- 写账前置判定（`pearnly_core/write_precheck`，CC 卡片 / LINE）：超过 `contracts.SMALL_LIST`（20）的项只给 `search`，走 `api.search` → `express.precheck.search_rows`，新建在第一。
- 网页两处（`transactions.js` `needed_fields`）：单据页 Express 弹窗（`express.api._view` → `answer`）、提交前弹窗（`api.preflight`）——整张下发、浏览器里筛。
- 结论：扩展现有。弹窗的范围仍是 `api._options` 算出的那一份（与 `answer` / `preflight` 核值同一份），只把它留在服务端按页取；不另造一份范围。

## 2. Frappe 原生能力
- `ControlAutocomplete` 自带 `get_query`（输入时到服务端取、`set_data`），上限 `df.max_items || 99`、浏览器筛法 `FILTER_CONTAINS(label+value)`。
- 结论：用原生 Autocomplete + get_query；服务端已筛好，把这个控件的浏览器筛法设为全通过（否则把「新建」筛掉）。

## 3. 按类通用
- 一类：网页上所有 Express 选择题（`needed_fields` 两个入口：单据页弹窗、提交前弹窗），各 kind（item / party / account / receipt / refund / department）只要选项 > 20 都走同一条；
  固定小列表（现 / 赊、VAT…）照旧 Select。动作项目前只有「新建」（`choice_rules.NEW`），登记在 `CHOICE_ACTIONS`。

## 4. 上下游数据
- 只改展示与取数方式，答的值照旧由 `answer` / `preflight` 按这一项能选的值核；不改写账规则、不改 Express 映射、CC 桌面版载荷不变。
- 服务端内部调 `preflight` 的（LINE 卡片 `integrations/intake.save_card`、库存引导 `stock_guide`）照旧拿整张（`paged_options` 默认关）。

## 5. 隔离与权限
- 整张选项存在服务端缓存，键 = 本人 + 一次性令牌，2 小时过期；`choice_options` 只按本人的键取，换人取回空（流程 verify 断言）。
- 取弹窗本身的权限不变（`document_express` 看单据权、`preflight` 开单权）。

## 6. 各入口与手机
- 单据页（采购 / 销售 / 出入库 / 收银日汇总 / 盘点的 Express 弹窗）与提交前弹窗；手机电脑同一个官方控件。check-impact：erp-transactions 24 个入口（auto 由流程覆盖，manual 9 项与本改动无关：仓库格、扫码、期初…）。

## 7. 共用件
- `erp-transactions`（transactions.js）。不改 `write_precheck` 共用层、不改 `search_rows`（D 窗口 line_ask / B1 不冲突）。

## 8. 成本
- 无新增费用。缓存每个弹窗一份（≈ 几十 KB），2 小时过期。

## 9. 作废 / 删除
- 不涉及（只读取数）。

## 10. 文案
- 无新文案；「新建」沿用现成词条 `New`（服务端 `_()` 按界面语言）。

## 11. 验收
- 流程 `erp.express.choice-search`（电脑 / 手机）：150 个库存品的账套、停在物料题的采购单——弹窗下发不到 20 条、首屏第一项「新建」（中文界面）、选项来自 `choice_options`、
  按编码 / 名称搜到第 130 项且「新建」仍在最前；verify 直接量 `paged` / `choice_options`（提交前弹窗同一套、令牌只认本人）。旧代码 3 条不过。
- 真机：三星 Chrome / LINE、iPhone：单据 ··· → Express 物料题点开第一项「新建」；打编码、名称搜到靠后的物料；选了能保存。

## 12. 待问用户
- 无（主会话 12-02 定按标准做法施工）。
