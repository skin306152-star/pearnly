# ERP 进项费用科目给推荐（对齐 Cowork）· 12-04

## 现象与根因
拼车第 6 任测 8b 时，ERP 代录写入计划前的题卡问 PE2569-000065 的「科目」只出「其他」。所有出题卡（引导卡、开始前卡、LINE 出题）都走同一处出题与推荐项显示（`assistant.guide.documents._show_recommended`、`write_precheck.line_ask`），渲染没漏；
ERP 服务端 `express.precheck._preselect` 对进项费用科目（kind account）没有预选规则，只认记住过的，没记住就空。Cowork 同一题用 `account_suggest` 给建议。

## 改法
- `account_suggest`（纯计算、无依赖）从 Cowork `push/express` 移到共用层 `pearnly_core/write_precheck/account_suggest.py`，Cowork 改从共用层导入，行为逐字不变（`tests/test_cowork_account_suggest.py` 原样通过）。
- ERP `_preselect`：进项 account 用它按这份账套科目表 + 票面品名 / 卖方名给建议，第一个作推荐（来源 suggested、依据「科目名称对得上」，沿用已有词条）。ERP 没有供应商 Express 科目历史，只按名称与大类，不新增读账本。销项收入科目不变。
- 显示：卡上标推荐、不预先勾选（同引导卡）。
- 与 Cowork 的差异（本分支不改 Cowork）：Cowork 网页复核 / 待处理页（`public/desk/targets.js`）把第一个建议设成默认值。

## 共用件连带回归（`python3 scripts/check-impact.py`：write-precheck 10 个入口）

| 入口 | 结果 |
|---|---|
| cowork.express.push、cowork.cc-chat.push、cowork.companies、cowork.page.intake、cowork.mrerp.push、cowork.line.precheck-questions | Cowork 只换导入路径，建议结果由原单测锁住；真机见下 |
| erp.cc.write、erp.line.precheck-questions、cc.operator.page、cc.operator.thread | 真机见下 |
| erp.cc.pos-day、erp.cc.companies | 没测到：收银日汇总、公司页不出进项费用科目题 |

## 真机
